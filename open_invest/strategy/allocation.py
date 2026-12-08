"""비중 목표형 전략: 지수 ETF를 기본으로 보유하고 조건에 따라 비중을 조절한다.

종목을 고르지 않는다. 매일 "위험 자산을 계좌의 몇 %로 둘 것인가"를 정하고,
현재 비중과의 차이가 허용 폭을 넘을 때만 매매한다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping

import numpy as np
import pandas as pd

from open_invest.data.bars import Panel
from open_invest.risk.guard import RiskGuard
from open_invest.types import Decision, Order, Position


def rebalance_orders(
    targets: Mapping[str, float],
    positions: Mapping[str, Position],
    prices: Mapping[str, float],
    equity: float,
    guard: RiskGuard,
    band: float,
    reason: str,
    stop_pct: float = 0.0,
) -> list[Order]:
    """목표 비중과 현재 비중의 차이를 주문으로 바꾼다.

    - 차이가 band보다 작으면 건드리지 않는다(잦은 매매 방지). 목표가 0이면 전량 판다.
    - 낙폭 경고 상태에서는 목표 비중에 guard.scale(0.5)을 곱한다.
    - 매수는 guard.entries_allowed일 때만 낸다.
    - stop_pct가 있으면 매수 주문에 기준가 × (1 − stop_pct)의 손절가를 붙인다.
    """
    orders: list[Order] = []
    for sym in sorted(set(targets) | set(positions)):
        price = prices.get(sym)
        if price is None or not price > 0 or equity <= 0:
            continue
        pos = positions.get(sym)
        cur = pos.qty * price / equity if pos else 0.0
        tgt = targets.get(sym, 0.0) * guard.scale
        if tgt <= 0:
            if pos:
                orders.append(Order(sym, "SELL", pos.qty, reason))
            continue
        diff = tgt - cur
        if abs(diff) < band and cur > 0:
            continue
        qty = math.floor(abs(diff) * equity / price)
        if qty <= 0:
            continue
        if diff < 0:
            orders.append(Order(sym, "SELL", min(qty, pos.qty), reason))
        elif guard.entries_allowed:
            orders.append(Order(sym, "BUY", qty, reason, stop=price * (1 - stop_pct) if stop_pct > 0 else 0.0))
    return orders


@dataclass(frozen=True)
class IndexRegimeParams:
    risk_symbol: str = "SPY"
    safe_symbol: str | None = None  # 국면이 나쁠 때 옮겨 갈 자산. None이면 현금
    regime_ma: int = 200
    buffer: float = 0.0  # 이동평균 위아래 완충 폭. 0.02면 +2% 위에서 켜지고 −2% 아래에서 꺼진다
    max_weight: float = 0.98  # 체결 갭과 비용을 위한 현금 여유 2%
    band: float = 0.05  # 목표와 현재 비중 차이가 이보다 작으면 매매하지 않는다


class IndexRegime:
    """국면이 좋으면 지수를 보유하고, 나쁘면 현금이나 안전 자산으로 옮긴다."""

    def __init__(self, params: IndexRegimeParams | None = None):
        self.p = params or IndexRegimeParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        if p.risk_symbol not in panel.close.columns:
            raise ValueError(f"{p.risk_symbol} 데이터가 없습니다.")
        self._close = panel.close.ffill()
        self._listed = panel.close.notna().cummax()  # 상장 이후인지
        c = panel.close[p.risk_symbol].ffill()
        ma = c.rolling(p.regime_ma, min_periods=p.regime_ma).mean()
        on = np.zeros(len(c), dtype=bool)
        state = False
        for i, (ci, mi) in enumerate(zip(c.to_numpy(), ma.to_numpy())):
            if not np.isnan(mi):
                if ci > mi * (1 + p.buffer):
                    state = True
                elif ci < mi * (1 - p.buffer):
                    state = False
            on[i] = state
        self._on = pd.Series(on, index=c.index)

    def targets(self, date: pd.Timestamp) -> dict[str, float]:
        p = self.p
        if bool(self._on.loc[date]):
            return {p.risk_symbol: p.max_weight}
        if p.safe_symbol and p.safe_symbol in self._listed.columns and bool(self._listed.at[date, p.safe_symbol]):
            return {p.safe_symbol: p.max_weight}
        return {}

    def on_close(self, date, positions, equity, guard) -> Decision:
        prices = self._close.loc[date]
        tg = self.targets(date)
        px = {s: float(prices[s]) for s in set(tg) | set(positions) if pd.notna(prices.get(s))}
        return Decision(rebalance_orders(tg, positions, px, equity, guard, self.p.band, "regime"))


SECTORS = ("XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB")


def realized_vol(close: pd.Series, lookback: int) -> pd.Series:
    """최근 lookback일 일간 수익률의 연율 변동성."""
    return close.pct_change().rolling(lookback, min_periods=lookback).std() * math.sqrt(252)


class _SingleAssetExposure:
    """위험 자산 하나의 비중을 날짜별로 미리 계산해 두고 따라가는 전략의 공통 부분."""

    p: object
    _weight: pd.Series

    def on_close(self, date, positions, equity, guard) -> Decision:
        sym = self.p.risk_symbol
        price = self._close.at[date, sym]
        w = float(self._weight.loc[date])
        tg = {sym: w} if w > 0 else {}
        px = {sym: float(price)} if pd.notna(price) else {}
        return Decision(rebalance_orders(tg, positions, px, equity, guard, self.p.band, self.reason))


@dataclass(frozen=True)
class GradedExposureParams:
    risk_symbol: str = "SPY"
    regime_ma: int = 200
    vol_lookback: int = 20
    vol_threshold: float = 0.20  # 실현 변동성이 이 아래면 '조용함'
    breadth_ma: int = 200
    floor: float = 0.0  # 세 신호가 모두 나쁠 때의 비중
    max_weight: float = 0.98
    band: float = 0.05


class GradedExposure(_SingleAssetExposure):
    """추세, 변동성, 시장 폭 세 신호의 점수로 지수 비중을 100/75/50/바닥으로 조절한다."""

    reason = "graded"

    def __init__(self, params: GradedExposureParams | None = None):
        self.p = params or GradedExposureParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        self._close = panel.close.ffill()
        c = self._close[p.risk_symbol]
        trend = c > c.rolling(p.regime_ma, min_periods=p.regime_ma).mean()
        calm = realized_vol(c, p.vol_lookback) < p.vol_threshold
        secs = [s for s in SECTORS if s in panel.close.columns]
        sc = self._close[secs]
        ma = sc.rolling(p.breadth_ma, min_periods=p.breadth_ma).mean()
        valid = ma.notna()
        above = (sc > ma) & valid
        frac = above.sum(axis=1) / valid.sum(axis=1).where(valid.sum(axis=1) > 0)
        breadth = (frac >= 0.5).where(frac.notna(), trend)  # 섹터 ETF가 없던 시기는 추세 신호로 대신한다
        score = trend.astype(int) + calm.astype(int) + breadth.astype(bool).astype(int)
        level = score.map({3: 1.0, 2: 0.75, 1: 0.5, 0: p.floor})
        ready = c.rolling(p.regime_ma, min_periods=p.regime_ma).mean().notna()
        self._weight = (level * p.max_weight).where(ready, 0.0)


@dataclass(frozen=True)
class VolTargetParams:
    risk_symbol: str = "SPY"
    target_vol: float = 0.10
    vol_lookback: int = 20
    trend_filter: bool = False
    regime_ma: int = 200
    max_weight: float = 0.98
    band: float = 0.05


class VolTarget(_SingleAssetExposure):
    """지수 비중 = 목표 변동성 ÷ 최근 실현 변동성(최대 max_weight). 추세 필터는 선택."""

    reason = "vol_target"

    def __init__(self, params: VolTargetParams | None = None):
        self.p = params or VolTargetParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        self._close = panel.close.ffill()
        c = self._close[p.risk_symbol]
        vol = realized_vol(c, p.vol_lookback)
        w = (p.target_vol / vol).clip(upper=1.0).fillna(0.0) * p.max_weight
        if p.trend_filter:
            w = w.where(c > c.rolling(p.regime_ma, min_periods=p.regime_ma).mean(), 0.0)
        self._weight = w


@dataclass(frozen=True)
class RotationParams:
    symbols: tuple[str, ...] = SECTORS
    safe_symbol: str | None = None
    lookback: int = 126  # 순위에 쓰는 수익률 기간
    top_n: int = 3
    rebalance_every: int = 21
    max_weight: float = 0.98
    band: float = 0.03


class Rotation:
    """후보 ETF 중 최근 수익률 상위 top_n개를 같은 비중으로 보유한다.

    수익률이 0 이하인 자리는 비워 두거나 안전 자산으로 채운다(절대 모멘텀).
    rebalance_every 거래일마다만 교체한다.
    """

    def __init__(self, params: RotationParams | None = None):
        self.p = params or RotationParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        self._close = panel.close.ffill()
        self._syms = [s for s in p.symbols if s in panel.close.columns]
        c = self._close[self._syms]
        self._mom = c / c.shift(p.lookback) - 1.0
        self._listed = panel.close.notna().cummax()
        self._idx = {d: i for i, d in enumerate(panel.dates)}

    def targets(self, date: pd.Timestamp) -> dict[str, float]:
        p = self.p
        mom = self._mom.loc[date].dropna().sort_values(ascending=False)
        slot = p.max_weight / p.top_n
        tg = {s: slot for s in mom.index[: p.top_n] if mom[s] > 0}
        empty = p.top_n - len(tg)
        if empty and p.safe_symbol and p.safe_symbol in self._listed.columns and bool(self._listed.at[date, p.safe_symbol]):
            tg[p.safe_symbol] = tg.get(p.safe_symbol, 0.0) + slot * empty
        return tg

    def on_close(self, date, positions, equity, guard) -> Decision:
        if self._idx[date] % self.p.rebalance_every != 0:
            return Decision()
        prices = self._close.loc[date]
        tg = self.targets(date)
        px = {s: float(prices[s]) for s in set(tg) | set(positions) if pd.notna(prices.get(s))}
        return Decision(rebalance_orders(tg, positions, px, equity, guard, self.p.band, "rotation"))


@dataclass(frozen=True)
class TrendBasketParams:
    symbols: tuple[str, ...] = ("SPY", "QQQ", "IWM", "IEF", "TLT", "GLD")
    ma: int = 200
    buffer: float = 0.0
    rebalance_every: int = 21
    max_weight: float = 0.98  # 전체 합계 상한. 자산마다 max_weight ÷ 자산 수
    band: float = 0.03
    stop_pct: float = 0.0  # 진입가 대비 고정 손절 폭. 0이면 손절가 없음
    park_symbol: str | None = None  # 비워 둔 몫을 둘 단기 국채 ETF. None이면 현금
    # 아래는 v2 후보용 선택 항목. 기본값이면 v1과 똑같이 움직인다.
    redistribute: bool = False  # 꺼진 자산의 몫을 켜진 자산에 나눠 준다(자산당 slot_cap까지)
    slot_cap: float = 0.20  # 재배분할 때 자산 하나의 비중 상한
    top_n: int = 0  # 0보다 크면 켜진 자산 중 수익률 상위 top_n개만 보유
    mom_lookbacks: tuple[int, ...] = (21, 63, 126, 252)  # 순위에 쓰는 수익률 기간들의 평균
    weighting: str = "equal"  # "equal" 또는 "inv_vol"(변동성의 역수에 비례)
    vol_lookback: int = 60
    equity_symbols: tuple[str, ...] = ()  # 주식군으로 묶을 자산
    equity_cap: float = 0.0  # 주식군 합계 상한. 0이면 묶지 않는다


def capped_weights(raw: Mapping[str, float], total: float, cap: float) -> dict[str, float]:
    """raw에 비례해 total을 나누되 하나가 cap을 넘지 않게 한다. 넘친 몫은 나머지에 다시 나눈다."""
    out: dict[str, float] = {}
    free = {k: v for k, v in raw.items() if v > 0}
    left = total
    while free:
        tot = sum(free.values())
        over = [k for k, v in free.items() if left * v / tot > cap + 1e-12]
        if not over:
            out.update({k: left * v / tot for k, v in free.items()})
            break
        for k in over:
            out[k] = cap
            left -= cap
            del free[k]
    return out


class TrendBasket:
    """여러 자산군에 같은 비중을 배정하고, 각 자산이 자기 이동평균 위에 있을 때만 보유한다.

    이동평균 아래인 자산의 몫과 아직 상장되지 않은 자산의 몫은 현금으로 둔다.
    redistribute, top_n, weighting을 켜면 그 몫을 켜진 자산에 나눠 준다(자산당 slot_cap까지).
    """

    def __init__(self, params: TrendBasketParams | None = None):
        self.p = params or TrendBasketParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        self._syms = [s for s in p.symbols if s in panel.close.columns]
        self._close = panel.close.ffill()
        c = self._close[self._syms]
        ma = c.rolling(p.ma, min_periods=p.ma).mean()
        up, down = (c > ma * (1 + p.buffer)).to_numpy(), (c < ma * (1 - p.buffer)).to_numpy()
        on = np.zeros(up.shape, dtype=bool)
        state = np.zeros(up.shape[1], dtype=bool)
        for i in range(len(up)):
            state = np.where(up[i], True, np.where(down[i], False, state))
            on[i] = state
        self._on = pd.DataFrame(on, index=c.index, columns=self._syms)
        self._listed = panel.close.notna().cummax()
        self._idx = {d: i for i, d in enumerate(panel.dates)}
        if p.weighting not in ("equal", "inv_vol"):
            raise ValueError(f"알 수 없는 weighting: {p.weighting}")
        self._mom = sum(c / c.shift(n) - 1.0 for n in p.mom_lookbacks) / len(p.mom_lookbacks)
        self._vol = c.pct_change().rolling(p.vol_lookback, min_periods=p.vol_lookback).std() * math.sqrt(252)

    def targets(self, date: pd.Timestamp) -> dict[str, float]:
        p = self.p
        row = self._on.loc[date]
        on = [s for s in self._syms if bool(row[s])]
        if p.top_n > 0:
            mom = self._mom.loc[date].reindex(on).dropna().sort_values(ascending=False, kind="stable")
            on = list(mom.index[: p.top_n])
        if p.weighting == "inv_vol":
            vol = self._vol.loc[date].reindex(on).dropna()
            raw = {s: 1.0 / float(v) for s, v in vol.items() if v > 0}
        else:
            raw = {s: 1.0 for s in on}
        if p.redistribute or p.top_n > 0 or p.weighting != "equal":
            tg = capped_weights(raw, p.max_weight, p.slot_cap)
            eq = {s: v for s, v in raw.items() if s in p.equity_symbols}
            if p.equity_cap > 0 and sum(tg.get(s, 0.0) for s in eq) > p.equity_cap + 1e-12:
                rest = {s: v for s, v in raw.items() if s not in eq}
                tg = capped_weights(eq, p.equity_cap, p.slot_cap)
                tg.update(capped_weights(rest, p.max_weight - p.equity_cap, p.slot_cap))
        else:
            slot = p.max_weight / len(p.symbols)
            tg = {s: slot for s in on}
        park = p.park_symbol
        if park and park in self._listed.columns and bool(self._listed.at[date, park]):
            idle = p.max_weight - sum(tg.values())
            if idle > 1e-9:
                tg[park] = tg.get(park, 0.0) + idle
        return tg

    def on_close(self, date, positions, equity, guard) -> Decision:
        if self._idx[date] % self.p.rebalance_every != 0:
            return Decision()
        prices = self._close.loc[date]
        tg = self.targets(date)
        px = {s: float(prices[s]) for s in set(tg) | set(positions) if pd.notna(prices.get(s))}
        return Decision(
            rebalance_orders(tg, positions, px, equity, guard, self.p.band, "trend_basket", self.p.stop_pct)
        )
