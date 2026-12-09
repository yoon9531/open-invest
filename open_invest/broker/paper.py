"""가상 계좌: 실제 주문을 내지 않고 장부에서만 체결한다.

백테스트 엔진과 상시 구동 프로그램이 이 클래스를 함께 쓴다. 그래서 같은 시세와
같은 전략이면 백테스트와 가상 운용의 결과가 같다.

하루의 순서(엔진과 같다):
1. open_session: 전날 정한 주문을 당일 시가에 체결(매도 먼저)하고, 손절가에 닿은 종목을 판다.
2. close_session: 종가로 자산을 평가하고 위험 한도 상태를 갱신한다.
3. decide: 전략이 종가까지의 정보로 다음 거래일 주문을 정한다.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Mapping

import pandas as pd

from open_invest.backtest.costs import CostModel
from open_invest.risk.guard import RiskGuard, RiskLimits, RiskState
from open_invest.types import Order, Position, Trade


class PaperAccount:
    def __init__(self, cash: float, limits: RiskLimits | None = None, costs: CostModel | None = None):
        self.costs = costs or CostModel()
        self.cash = float(cash)
        self.positions: dict[str, Position] = {}
        self.guard = RiskGuard(limits or RiskLimits(), self.cash)
        self.queue: deque[list[Order]] = deque()  # 아직 체결하지 않은 주문 묶음(결정한 날 순서)
        self.trades: list[Trade] = []
        self.traded = 0.0

    # --- 체결 ---

    def _sell(self, sym: str, qty: int, ref: float, date, reason: str) -> None:
        pos = self.positions[sym]
        qty = min(qty, pos.qty)
        if qty <= 0:
            return
        fill = self.costs.fill_price("SELL", ref)
        fee = self.costs.commission(fill * qty)
        self.cash += fill * qty - fee
        self.traded += fill * qty
        pnl = (fill - pos.entry_price) * qty - fee - pos.entry_commission_per_share * qty
        self.trades.append(Trade(sym, pos.entry_date, date, qty, pos.entry_price, fill, pnl, reason))
        pos.qty -= qty
        if pos.qty == 0:
            del self.positions[sym]

    def _buy(self, order: Order, ref: float, date) -> None:
        fill = self.costs.fill_price("BUY", ref)
        unit = fill * (1.0 + self.costs.commission_rate)
        qty = min(order.qty, math.floor(self.cash / unit)) if unit > 0 else 0
        if qty <= 0:
            return
        fee = self.costs.commission(fill * qty)
        self.cash -= fill * qty + fee
        self.traded += fill * qty
        if order.symbol in self.positions:  # 추가 매수: 평균 단가로 합친다
            pos = self.positions[order.symbol]
            total = pos.qty + qty
            pos.entry_price = (pos.entry_price * pos.qty + fill * qty) / total
            pos.entry_commission_per_share = (pos.entry_commission_per_share * pos.qty + fee) / total
            pos.qty = total
            if order.stop is not None and order.stop > pos.stop:
                pos.stop = order.stop
            return
        self.positions[order.symbol] = Position(
            qty=qty,
            entry_price=fill,
            entry_date=date,
            stop=order.stop if order.stop is not None else 0.0,
            entry_commission_per_share=fee / qty,
        )

    # --- 하루의 세 단계 ---

    def open_session(self, date, opens: Mapping[str, float], lows: Mapping[str, float], fill_delay: int = 0) -> None:
        pending = self.queue.popleft() if len(self.queue) > fill_delay else []
        for order in sorted(pending, key=lambda x: x.side != "SELL"):
            ref = opens.get(order.symbol)
            if ref is None or pd.isna(ref):
                continue  # 그날 거래가 없으면 주문은 버린다
            if order.side == "SELL":
                if order.symbol in self.positions:
                    self._sell(order.symbol, order.qty, float(ref), date, order.reason)
            else:
                self._buy(order, float(ref), date)
        for sym in list(self.positions):
            pos, lo, op = self.positions[sym], lows.get(sym), opens.get(sym)
            if lo is not None and pd.notna(lo) and pos.stop > 0 and lo <= pos.stop:
                ref = min(float(op), pos.stop) if op is not None and pd.notna(op) else pos.stop
                self._sell(sym, pos.qty, ref, date, "stop")

    def close_session(self, marks: Mapping[str, float]) -> tuple[float, float, list[str]]:
        """종가 평가. (자산, 주식 비중, 위험 한도 사건 목록)을 돌려준다."""
        invested = sum(p.qty * float(marks[s]) for s, p in self.positions.items())
        equity = self.cash + invested
        exposure = invested / equity if equity > 0 else 0.0
        return equity, exposure, self.guard.update(equity)

    def weights(self, marks: Mapping[str, float], equity: float) -> dict[str, float]:
        return {s: p.qty * float(marks[s]) / equity for s, p in self.positions.items()}

    def decide(self, date, strategy, equity: float) -> list[Order]:
        """다음 거래일에 체결할 주문을 정해 대기열에 넣는다."""
        guard = self.guard
        if guard.must_liquidate:
            self.queue.clear()
            pending = [Order(s, "SELL", p.qty, "risk_halt") for s, p in self.positions.items()]
            self.queue.append(pending)
            guard.must_liquidate = False
            return pending
        decision = strategy.on_close(date, self.positions, equity, guard)
        for sym, stop in decision.stops.items():
            if sym in self.positions and stop > self.positions[sym].stop:
                self.positions[sym].stop = stop
        pending = [od for od in decision.orders if od.side == "SELL" or guard.entries_allowed]
        if guard.must_halve:
            closing = {od.symbol for od in pending if od.side == "SELL"}
            pending = [od for od in pending if od.side == "SELL"]
            for s, p in self.positions.items():
                if s not in closing and p.qty // 2 > 0:
                    pending.append(Order(s, "SELL", p.qty // 2, "risk_warn_halve"))
            guard.must_halve = False
        self.queue.append(pending)
        return pending

    # --- 저장과 복원 ---

    def to_dict(self) -> dict:
        g = self.guard
        return {
            "cash": self.cash,
            "traded": self.traded,
            "positions": {
                s: {"qty": p.qty, "entry_price": p.entry_price, "entry_date": pd.Timestamp(p.entry_date).isoformat(),
                    "stop": p.stop, "entry_commission_per_share": p.entry_commission_per_share}
                for s, p in self.positions.items()
            },
            "queue": [
                [{"symbol": o.symbol, "side": o.side, "qty": o.qty, "reason": o.reason, "stop": o.stop} for o in batch]
                for batch in self.queue
            ],
            "guard": {
                "state": g.state.value, "peak": g.peak, "last_equity": g.last_equity, "drawdown": g.drawdown,
                "daily_blocked": g.daily_blocked, "block_left": g.block_left, "halt_left": g.halt_left,
                "halt_count": g.halt_count, "warn_count": g.warn_count,
                "must_halve": g.must_halve, "must_liquidate": g.must_liquidate,
            },
        }

    @classmethod
    def from_dict(cls, d: dict, limits: RiskLimits | None = None, costs: CostModel | None = None) -> "PaperAccount":
        acct = cls(d["cash"], limits, costs)
        acct.traded = d["traded"]
        for s, p in d["positions"].items():
            acct.positions[s] = Position(
                qty=p["qty"], entry_price=p["entry_price"], entry_date=pd.Timestamp(p["entry_date"]),
                stop=p["stop"], entry_commission_per_share=p["entry_commission_per_share"],
            )
        acct.queue = deque([Order(**o) for o in batch] for batch in d["queue"])
        g = d["guard"]
        acct.guard.state = RiskState(g["state"])
        for k in ("peak", "last_equity", "drawdown", "daily_blocked", "block_left", "halt_left",
                  "halt_count", "warn_count", "must_halve", "must_liquidate"):
            setattr(acct.guard, k, g[k])
        return acct
