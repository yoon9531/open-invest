"""단기 평균회귀: 상승 추세에 있는 종목이 며칠간 급하게 눌렸을 때 사서 반등하면 판다."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from open_invest import indicators as ind
from open_invest.data.bars import Panel
from open_invest.risk.guard import position_size
from open_invest.types import Decision, Order

ETFS = frozenset(
    "SPY QQQ IWM DIA XLK XLF XLE XLV XLI XLY XLP XLU XLB TLT IEF SHY GLD".split()
)


@dataclass(frozen=True)
class MeanReversionParams:
    regime_symbol: str = "SPY"
    regime_ma: int = 200
    trend_ma: int = 200  # 종목이 이 이동평균 위에 있을 때만 산다
    rsi_period: int = 2
    rsi_threshold: float = 10.0
    exit_ma: int = 5  # 종가가 이 이동평균을 넘으면 판다
    max_hold: int = 10  # 이 거래일 수가 지나면 판다
    max_positions: int = 10
    atr_period: int = 20
    stop_atr_mult: float = 3.0
    min_price: float = 5.0


class MeanReversion:
    def __init__(self, params: MeanReversionParams | None = None):
        self.p = params or MeanReversionParams()

    def prepare(self, panel: Panel) -> None:
        p = self.p
        self._close = panel.close
        self._stocks = [s for s in panel.close.columns if s not in ETFS]
        self._trend = ind.sma(panel.close, p.trend_ma)
        self._exit = ind.sma(panel.close, p.exit_ma)
        self._rsi = ind.rsi(panel.close, p.rsi_period)
        self._atr = ind.atr(panel.high, panel.low, panel.close, p.atr_period)
        rc = panel.close[p.regime_symbol]
        self._regime_on = rc > rc.rolling(p.regime_ma, min_periods=p.regime_ma).mean()
        self._idx = {d: i for i, d in enumerate(panel.dates)}

    def on_close(self, date, positions, equity, guard) -> Decision:
        p = self.p
        i = self._idx[date]
        close, exit_ma = self._close.iloc[i], self._exit.iloc[i]
        decision = Decision()
        selling = set()
        for sym, pos in positions.items():
            c, m = close.get(sym), exit_ma.get(sym)
            held = i - self._idx.get(pos.entry_date, i)
            if pd.notna(c) and pd.notna(m) and c > m:
                decision.orders.append(Order(sym, "SELL", pos.qty, "reversion_exit"))
                selling.add(sym)
            elif held >= p.max_hold:
                decision.orders.append(Order(sym, "SELL", pos.qty, "time_exit"))
                selling.add(sym)
        if not (bool(self._regime_on.iloc[i]) and guard.entries_allowed):
            return decision
        rsi, trend, atr = self._rsi.iloc[i], self._trend.iloc[i], self._atr.iloc[i]
        cs = close[self._stocks]
        ok = (
            rsi[self._stocks].notna() & trend[self._stocks].notna() & atr[self._stocks].notna()
            & (cs > trend[self._stocks]) & (cs >= p.min_price) & (rsi[self._stocks] < p.rsi_threshold)
        )
        slots = p.max_positions - (len(positions) - len(selling))
        for sym in rsi[self._stocks][ok].sort_values().index:
            if slots <= 0:
                break
            if sym in positions:
                continue
            entry = float(close[sym])
            stop = entry - p.stop_atr_mult * float(atr[sym])
            qty = position_size(equity, entry, stop, guard.limits, guard.scale)
            if qty > 0:
                decision.orders.append(Order(sym, "BUY", qty, "reversion_entry", stop=stop))
                slots -= 1
        return decision
