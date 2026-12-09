"""모델이 차트 지표로 종목을 고르는 전략.

종목마다 일봉으로 만든 지표를 그날 종목들 사이의 순위로 바꾸고, 모델이 앞으로
horizon 거래일 수익률의 순위를 예측한다. 점수 상위 top_n개를 같은 비중으로 보유한다.

미래 참조를 막는 규칙:
- 지표는 그날 종가까지의 값만 쓴다.
- 모델은 retrain_every 거래일마다 다시 학습하며, 학습 자료는 정답(horizon일 뒤 수익률)이
  재학습 시점 이전에 확정된 날까지만 쓴다.
- 어떤 날의 점수는 그날 이전에 학습된 모델로만 낸다.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from open_invest.data.bars import Panel
from open_invest.strategy.allocation import TrendBasket, TrendBasketParams, rebalance_orders
from open_invest.types import Decision

# 개별주가 아닌 것. 선별 대상에서 뺀다.
ETFS = frozenset(
    "SPY QQQ IWM DIA XLK XLF XLE XLV XLI XLY XLP XLU XLB TLT IEF SHY GLD EFA EEM VNQ DBC LQD TIP".split()
)
FEATURES = (
    "ret5", "ret21", "ret63", "ret126", "ret252", "mom12_1",
    "ma50", "ma200", "high252", "vol20", "vol60", "rsi14", "volratio",
)
SAMPLE_EVERY = 5  # 학습 자료는 5거래일마다 하루씩만 쓴다(겹치는 정답을 줄이고 학습을 빠르게)

_SCORE_CACHE: dict[tuple, pd.DataFrame] = {}


def chart_features(panel: Panel, symbols: list[str]) -> dict[str, pd.DataFrame]:
    """종목별 차트 지표. 모두 그날 종가까지의 값이다."""
    c = panel.close[symbols].ffill()
    v = panel.volume[symbols]
    r = c.pct_change(fill_method=None)
    delta = c.diff()
    gain = delta.clip(lower=0).rolling(14, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).rolling(14, min_periods=14).mean()
    return {
        "ret5": c / c.shift(5) - 1,
        "ret21": c / c.shift(21) - 1,
        "ret63": c / c.shift(63) - 1,
        "ret126": c / c.shift(126) - 1,
        "ret252": c / c.shift(252) - 1,
        "mom12_1": c.shift(21) / c.shift(252) - 1,
        "ma50": c / c.rolling(50, min_periods=50).mean() - 1,
        "ma200": c / c.rolling(200, min_periods=200).mean() - 1,
        "high252": c / c.rolling(252, min_periods=252).max() - 1,
        "vol20": r.rolling(20, min_periods=20).std(),
        "vol60": r.rolling(60, min_periods=60).std(),
        "rsi14": gain / (gain + loss),
        "volratio": v.rolling(20, min_periods=20).mean() / v.rolling(60, min_periods=60).mean() - 1,
    }


def _rank(df: pd.DataFrame) -> pd.DataFrame:
    """그날 종목들 사이의 순위를 −0.5 ~ 0.5로 바꾼다."""
    return df.rank(axis=1, pct=True) - 0.5


def _fit(model: str, x: np.ndarray, y: np.ndarray):
    if model == "ridge":
        from sklearn.linear_model import Ridge

        return Ridge(alpha=10.0).fit(x, y)
    if model == "gbm":
        from sklearn.ensemble import HistGradientBoostingRegressor

        return HistGradientBoostingRegressor(
            max_depth=3, max_iter=150, learning_rate=0.05, min_samples_leaf=200,
            l2_regularization=1.0, early_stopping=False, random_state=0,
        ).fit(x, y)
    raise ValueError(f"알 수 없는 모델: {model}")


def model_scores(
    panel: Panel, symbols: list[str], model: str, horizon: int, retrain_every: int, min_train: int, seed: int = 0
) -> pd.DataFrame:
    """날짜 × 종목 예측 점수. 학습 전 구간과 지표가 없는 칸은 NaN.

    model이 "random"이면 지표가 있는 칸에 무작위 점수를 준다(선별 능력의 기준선).
    """
    key = (model, horizon, retrain_every, min_train, seed, tuple(symbols), panel.dates[0], len(panel.dates), panel.dates[-1])
    if key in _SCORE_CACHE:
        return _SCORE_CACHE[key]
    feats = {k: _rank(f) for k, f in chart_features(panel, symbols).items()}
    x_all = np.stack([feats[k].to_numpy() for k in FEATURES], axis=2)  # 날짜 × 종목 × 지표
    ok = ~np.isnan(x_all).any(axis=2)
    n_days = len(panel.dates)
    scores = np.full(ok.shape, np.nan)
    if model == "random":
        rng = np.random.default_rng(seed)
        scores = np.where(ok, rng.random(ok.shape), np.nan)
        scores[:min_train] = np.nan
    else:
        c = panel.close[symbols].ffill()
        y_all = _rank(c.shift(-horizon) / c - 1).to_numpy()  # t일 종가 → t+horizon일 종가
        for k in range(min_train, n_days, retrain_every):
            last = k - horizon - 1  # 이 날까지의 정답은 k일 이전에 확정된다
            days = np.arange(last % SAMPLE_EVERY, last + 1, SAMPLE_EVERY)
            m = ok[days] & ~np.isnan(y_all[days])
            if m.sum() < 2000:
                continue
            fitted = _fit(model, x_all[days][m], y_all[days][m])
            end = min(k + retrain_every, n_days)
            blk = ok[k:end]
            out = np.full(blk.shape, np.nan)
            if blk.any():
                out[blk] = fitted.predict(x_all[k:end][blk])
            scores[k:end] = out
    df = pd.DataFrame(scores, index=panel.dates, columns=symbols)
    _SCORE_CACHE[key] = df
    return df


@dataclass(frozen=True)
class MLSelectParams:
    model: str = "ridge"  # "ridge", "gbm", "random"
    top_n: int = 10
    rebalance_every: int = 21
    horizon: int = 21
    retrain_every: int = 252
    min_train: int = 756
    regime_symbol: str = "SPY"
    regime_ma: int = 200
    max_weight: float = 0.98
    slot_cap: float = 0.20
    band: float = 0.03
    stop_pct: float = 0.15
    seed: int = 0  # model이 "random"일 때만 쓴다
    # 핵심·위성: satellite_share가 1보다 작으면 나머지를 자산군 분산 추세(core)에 둔다
    satellite_share: float = 1.0
    core_symbols: tuple[str, ...] = ("SPY", "QQQ", "IWM", "IEF", "TLT", "GLD")
    core_ma: int = 200


class MLSelect:
    """모델 점수 상위 top_n개 개별주를 같은 비중으로 보유한다. 국면이 나쁘면 선별 몫은 현금."""

    def __init__(self, params: MLSelectParams | None = None):
        self.p = params or MLSelectParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        self._syms = [s for s in panel.symbols if s not in ETFS]
        self._close = panel.close.ffill()
        self._scores = model_scores(panel, self._syms, p.model, p.horizon, p.retrain_every, p.min_train, p.seed)
        rc = self._close[p.regime_symbol]
        self._regime_on = rc > rc.rolling(p.regime_ma, min_periods=p.regime_ma).mean()
        self._idx = {d: i for i, d in enumerate(panel.dates)}
        self._core = None
        if p.satellite_share < 1.0:
            self._core = TrendBasket(TrendBasketParams(symbols=p.core_symbols, ma=p.core_ma, max_weight=p.max_weight))
            self._core.prepare(panel)

    def targets(self, date: pd.Timestamp) -> dict[str, float]:
        p = self.p
        tg: dict[str, float] = {}
        if self._core is not None:
            tg = {s: w * (1.0 - p.satellite_share) for s, w in self._core.targets(date).items()}
        if bool(self._regime_on.loc[date]):
            sc = self._scores.loc[date].dropna().sort_values(ascending=False, kind="stable")
            picks = list(sc.index[: p.top_n])
            if picks:
                w = min(p.slot_cap, p.max_weight * p.satellite_share / len(picks))
                for s in picks:
                    tg[s] = tg.get(s, 0.0) + w
        return tg

    def on_close(self, date, positions, equity, guard) -> Decision:
        if self._idx[date] % self.p.rebalance_every != 0:
            return Decision()
        prices = self._close.loc[date]
        tg = self.targets(date)
        px = {s: float(prices[s]) for s in set(tg) | set(positions) if pd.notna(prices.get(s))}
        return Decision(rebalance_orders(tg, positions, px, equity, guard, self.p.band, "ml_select", self.p.stop_pct))
