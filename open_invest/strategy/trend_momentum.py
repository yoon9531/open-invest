"""핵심 전략: 국면 필터 + 추세·모멘텀 스윙.

- 국면: 지수(SPY)가 장기 이동평균 위에 있을 때만 새로 산다.
- 선택: 자기 추세 이동평균 위에 있는 종목 중 최근 수익률이 높은 순으로 고른다.
- 청산: 추세 이동평균 아래로 내려가거나, 순위에서 밀리거나, 손절가에 닿으면 판다.
- 손절: 종가 − ATR × 배수. trailing_stop이 켜져 있으면 가격이 오를 때 따라 올린다.
  꺼져 있으면 진입 때 정한 값에 고정하고, 청산은 추세 이탈과 순위 이탈이 맡는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import pandas as pd

from open_invest import indicators as ind
from open_invest.data.bars import Panel
from open_invest.risk.guard import RiskGuard, position_size
from open_invest.types import Decision, Order, Position


@dataclass(frozen=True)
class TrendMomentumParams:
    regime_symbol: str = "SPY"
    regime_ma: int = 200  # 국면 판정용 지수 이동평균 기간
    trend_ma: int = 100  # 종목 추세 판정용 이동평균 기간
    momentum_lookback: int = 126  # 모멘텀 순위에 쓰는 수익률 기간(약 6개월)
    top_n: int = 5  # 최대 보유 종목 수
    exit_rank_mult: float = 2.0  # 순위가 top_n × 이 값 밖으로 밀리면 청산
    rebalance_every: int = 5  # 신규 진입과 순위 점검 주기(거래일)
    atr_period: int = 20
    stop_atr_mult: float = 3.0
    trailing_stop: bool = True  # False면 손절가를 진입 때 값에 고정한다
    min_price: float = 5.0


class TrendMomentum:
    def __init__(self, params: TrendMomentumParams | None = None):
        self.p = params or TrendMomentumParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        if p.regime_symbol not in panel.close.columns:
            raise ValueError(f"국면 판정용 종목 {p.regime_symbol} 데이터가 없습니다.")
        self._close = panel.close
        self._trend_ma = ind.sma(panel.close, p.trend_ma)
        self._mom = ind.roc(panel.close, p.momentum_lookback)
        self._atr = ind.atr(panel.high, panel.low, panel.close, p.atr_period)
        regime_close = panel.close[p.regime_symbol]
        self._regime_on = regime_close > regime_close.rolling(p.regime_ma, min_periods=p.regime_ma).mean()
        self._idx = {d: i for i, d in enumerate(panel.dates)}

    def on_close(
        self,
        date: pd.Timestamp,
        positions: Mapping[str, Position],
        equity: float,
        guard: RiskGuard,
    ) -> Decision:
        p = self.p
        i = self._idx[date]
        close = self._close.iloc[i]
        ma = self._trend_ma.iloc[i]
        atr = self._atr.iloc[i]
        mom = self._mom.iloc[i]
        decision = Decision()
        selling: set[str] = set()

        # 1) 매일: 추세 이탈 청산, 손절가 끌어올리기
        for sym, pos in positions.items():
            c, m, a = close.get(sym), ma.get(sym), atr.get(sym)
            if pd.notna(c) and pd.notna(m) and c < m:
                decision.orders.append(Order(sym, "SELL", pos.qty, "trend_exit"))
                selling.add(sym)
            elif p.trailing_stop and pd.notna(c) and pd.notna(a):
                new_stop = c - p.stop_atr_mult * a
                if new_stop > pos.stop:
                    decision.stops[sym] = float(new_stop)

        if i % p.rebalance_every != 0:
            return decision

        # 2) 주기적으로: 순위 점검과 신규 진입
        eligible = mom.notna() & ma.notna() & atr.notna() & (close > ma) & (close >= p.min_price)
        ranked = list(mom[eligible].sort_values(ascending=False).index)
        keep_zone = set(ranked[: int(p.top_n * p.exit_rank_mult)])
        for sym, pos in positions.items():
            if sym not in selling and sym not in keep_zone:
                decision.orders.append(Order(sym, "SELL", pos.qty, "rank_exit"))
                selling.add(sym)

        if not (bool(self._regime_on.iloc[i]) and guard.entries_allowed):
            return decision

        slots = p.top_n - (len(positions) - len(selling))
        for sym in ranked[: p.top_n]:
            if slots <= 0:
                break
            if sym in positions:
                continue
            entry = float(close[sym])
            stop = entry - p.stop_atr_mult * float(atr[sym])
            qty = position_size(equity, entry, stop, guard.limits, guard.scale)
            if qty > 0:
                decision.orders.append(Order(sym, "BUY", qty, "momentum_entry", stop=stop))
                slots -= 1
        return decision


class BuyAndHold:
    """기준점: 한 종목을 처음에 사서 끝까지 보유한다."""

    def __init__(self, symbol: str = "SPY"):
        self.symbol = symbol

    def prepare(self, panel: Panel) -> None:
        self._close = panel.close[self.symbol]

    def on_close(self, date, positions, equity, guard) -> Decision:
        if self.symbol in positions:
            return Decision()
        price = self._close.get(date)
        if pd.isna(price):
            return Decision()
        qty = int(equity * 0.99 / price)  # 시가 갭과 비용을 위한 여유 1%
        return Decision([Order(self.symbol, "BUY", qty, "buy_and_hold", stop=0.0)] if qty > 0 else [])
