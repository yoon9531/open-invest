"""강건성 점검: 결과가 가정 하나에 기대고 있지 않은지 확인한다.

- 비용 1·2·3배
- 진입 1일 지연
- 후보 고정 운용: 후보 하나를 처음부터 끝까지 썼을 때의 성과 분포(파라미터 고원)
- 연도별 수익 집중도
- 시점 뒤섞기: 전략의 비중 시계열을 무작위로 밀어, 시점 선택이 우연보다 나은지 확인
- Deflated Sharpe: 지금까지 시험한 후보 수를 반영한 샤프 지수의 신뢰도
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

from open_invest.backtest.engine import run_backtest
from open_invest.backtest.metrics import TRADING_DAYS, max_drawdown, summarize
from open_invest.data.bars import Panel

_N = NormalDist()
EULER = 0.5772156649015329


def ledger_trials(path: str | Path = "docs/research/trial-ledger.md") -> int:
    """시험 기록부 표의 '구간당 후보 수' 열을 모두 더한다."""
    total = 0
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 5 and re.fullmatch(r"\d+", cells[1]) and re.fullmatch(r"\d+", cells[4]):
            total += int(cells[4])
    return total


def deflated_sharpe(returns: pd.Series, n_trials: int, trial_sharpe_std: float) -> dict:
    """Bailey·López de Prado의 Deflated Sharpe Ratio.

    returns: 일간 수익률. n_trials: 누적 시험 후보 수.
    trial_sharpe_std: 후보들 사이의 (일 단위) 샤프 지수 표준편차.
    반환값 dsr은 "진짜 샤프 지수가 여러 번 시험해 얻을 수 있는 우연한 최고치보다 클 확률"이다.
    """
    r = returns.dropna()
    t = len(r)
    sd = float(r.std())
    if t < 30 or sd == 0:
        return {"dsr": 0.0, "sr0_annual": 0.0}
    sr = float(r.mean() / sd)
    skew = float(((r - r.mean()) ** 3).mean() / sd**3)
    kurt = float(((r - r.mean()) ** 4).mean() / sd**4)
    n = max(n_trials, 2)
    sr0 = trial_sharpe_std * (
        (1 - EULER) * _N.inv_cdf(1 - 1 / n) + EULER * _N.inv_cdf(1 - 1 / (n * math.e))
    )
    denom = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr * sr, 1e-12))
    z = (sr - sr0) * math.sqrt(t - 1) / denom
    return {"dsr": _N.cdf(z), "sr0_annual": sr0 * math.sqrt(TRADING_DAYS)}


def year_concentration(equity: pd.Series) -> dict:
    """연도별 로그 수익 중 가장 큰 해가 전체에서 차지하는 비율."""
    yearly = np.log(equity).groupby(equity.index.year).agg(lambda s: s.iloc[-1] - s.iloc[0])
    total = float(yearly.sum())
    share = float(yearly.max() / total) if total > 0 else float("inf")
    return {
        "best_year": int(yearly.idxmax()),
        "best_year_share": share,
        "negative_years": int((yearly < 0).sum()),
        "years": int(len(yearly)),
        "worst_year": int(yearly.idxmin()),
        "worst_year_return": float(math.exp(yearly.min()) - 1),
    }


def fixed_candidates(panel: Panel, spec, start, end) -> pd.DataFrame:
    """후보마다 처음부터 끝까지 그 후보만 썼을 때의 표본 외 구간 성과."""
    rows = []
    for params in spec.grid:
        r = run_backtest(panel, spec.build(params), costs=spec.costs, limits=spec.limits, start=start, end=end)
        s = summarize(r.equity)
        ret = r.equity.pct_change().dropna()
        rows.append({
            "params": params, "cagr": s["cagr"], "max_drawdown": s["max_drawdown"], "calmar": s["calmar"],
            "sharpe": s["sharpe"], "daily_sharpe": float(ret.mean() / ret.std()) if ret.std() > 0 else 0.0,
        })
    return pd.DataFrame(rows)


def timing_shuffle(panel: Panel, weights: pd.DataFrame, n: int = 200, seed: int = 7) -> dict:
    """전략의 비중 시계열을 시간축으로 무작위로 밀어(원형 이동) 같은 수익률에 적용한다.

    비중의 크기와 지속성은 그대로 두고 시점만 어긋나게 한다. 비용은 양쪽 모두 빼지 않는다.
    실제 시점의 칼마 지수가 뒤섞은 결과들 중 몇 번째인지를 돌려준다.
    """
    w = weights.reindex(columns=[c for c in weights.columns if c in panel.close.columns]).fillna(0.0)
    rets = panel.close[w.columns].ffill().pct_change().reindex(w.index).fillna(0.0)
    wv, rv = w.to_numpy()[:-1], rets.to_numpy()[1:]  # t일 종가 비중 × t+1일 수익률

    def stats(shift: int) -> tuple[float, float]:
        port = (np.roll(wv, shift, axis=0) * rv).sum(axis=1)
        eq = pd.Series(np.cumprod(1 + port))
        years = len(port) / TRADING_DAYS
        cagr = float(eq.iloc[-1] ** (1 / years) - 1)
        mdd = max_drawdown(eq)
        sharpe = float(port.mean() / port.std() * math.sqrt(TRADING_DAYS)) if port.std() > 0 else 0.0
        return (cagr / mdd if mdd > 0 else 0.0), sharpe

    actual_calmar, actual_sharpe = stats(0)
    rng = np.random.default_rng(seed)
    lo, hi = 63, max(len(wv) - 63, 64)
    sims = [stats(int(rng.integers(lo, hi))) for _ in range(n)]
    calmars = np.array([c for c, _ in sims])
    sharpes = np.array([s for _, s in sims])
    return {
        "actual_calmar": actual_calmar,
        "median_calmar": float(np.median(calmars)),
        "calmar_percentile": float((calmars < actual_calmar).mean()),
        "sharpe_percentile": float((sharpes < actual_sharpe).mean()),
    }
