"""일봉 이벤트 방식 백테스트 엔진.

하루의 순서:
1. 전일 종가에 정해진 주문을 당일 시가에 체결한다(매도 먼저, 그다음 매수).
2. 당일 저가가 손절가 이하이면 손절한다. 시가가 이미 손절가 아래면 시가에 체결된다(갭).
3. 종가로 자산을 평가하고 위험 한도 상태를 갱신한다.
4. 전략이 종가까지의 정보로 다음 날 주문을 정한다.

신호와 체결 사이에 항상 하루가 있으므로 미래 참조가 생기지 않는다.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

import pandas as pd

from open_invest.backtest.costs import CostModel
from open_invest.data.bars import Panel
from open_invest.risk.guard import RiskGuard, RiskLimits
from open_invest.types import Order, Position, Trade

# 기준점(단순 보유)처럼 한도를 적용하지 않을 때 쓴다.
NO_LIMITS = RiskLimits(daily_loss_limit=10.0, dd_warn=10.0, dd_halt=10.0)


@dataclass
class BacktestResult:
    equity: pd.Series
    exposure: pd.Series  # 자산 중 주식 비중
    trades: list[Trade]
    traded_notional: float
    events: list[tuple[pd.Timestamp, str]] = field(default_factory=list)
    halt_count: int = 0
    warn_count: int = 0
    weights: pd.DataFrame | None = None  # 종가 기준 종목별 비중(record_weights일 때만)


def run_backtest(
    panel: Panel,
    strategy,
    *,
    initial_cash: float = 10_000.0,
    costs: CostModel | None = None,
    limits: RiskLimits | None = None,
    start=None,
    end=None,
    prepared: bool = False,
    fill_delay: int = 0,
    record_weights: bool = False,
) -> BacktestResult:
    """start~end 구간에서 매매한다. 지표는 start 이전 데이터까지 써서 계산된다.

    prepared: 전략의 prepare를 이미 같은 panel로 불렀으면 True(반복 실행 시간을 줄인다).
    fill_delay: 주문 체결을 이 거래일 수만큼 더 늦춘다(강건성 시험용, 0이면 다음 날 시가).
    """
    costs = costs or CostModel()
    limits = limits or RiskLimits()
    if not prepared:
        strategy.prepare(panel)

    dates = panel.dates
    if start is not None:
        dates = dates[dates >= pd.Timestamp(start)]
    if end is not None:
        dates = dates[dates <= pd.Timestamp(end)]
    if len(dates) == 0:
        raise ValueError("매매할 날짜가 없습니다.")

    last_close = panel.close.ffill()  # 거래 없는 날의 평가는 직전 종가로
    cash = float(initial_cash)
    positions: dict[str, Position] = {}
    guard = RiskGuard(limits, cash)
    queue: deque[list[Order]] = deque()
    weight_rows: dict[pd.Timestamp, dict[str, float]] = {}
    trades: list[Trade] = []
    events: list[tuple[pd.Timestamp, str]] = []
    equity_curve: dict[pd.Timestamp, float] = {}
    exposure_curve: dict[pd.Timestamp, float] = {}
    traded = 0.0

    def sell(sym: str, qty: int, ref: float, date, reason: str) -> None:
        nonlocal cash, traded
        pos = positions[sym]
        qty = min(qty, pos.qty)
        if qty <= 0:
            return
        fill = costs.fill_price("SELL", ref)
        fee = costs.commission(fill * qty)
        cash += fill * qty - fee
        traded += fill * qty
        pnl = (fill - pos.entry_price) * qty - fee - pos.entry_commission_per_share * qty
        trades.append(Trade(sym, pos.entry_date, date, qty, pos.entry_price, fill, pnl, reason))
        pos.qty -= qty
        if pos.qty == 0:
            del positions[sym]

    def buy(order: Order, ref: float, date) -> None:
        nonlocal cash, traded
        fill = costs.fill_price("BUY", ref)
        unit = fill * (1.0 + costs.commission_rate)
        qty = min(order.qty, math.floor(cash / unit)) if unit > 0 else 0
        if qty <= 0:
            return
        fee = costs.commission(fill * qty)
        cash -= fill * qty + fee
        traded += fill * qty
        if order.symbol in positions:  # 추가 매수: 평균 단가로 합친다
            pos = positions[order.symbol]
            total = pos.qty + qty
            pos.entry_price = (pos.entry_price * pos.qty + fill * qty) / total
            pos.entry_commission_per_share = (pos.entry_commission_per_share * pos.qty + fee) / total
            pos.qty = total
            if order.stop is not None and order.stop > pos.stop:
                pos.stop = order.stop
            return
        positions[order.symbol] = Position(
            qty=qty,
            entry_price=fill,
            entry_date=date,
            stop=order.stop if order.stop is not None else 0.0,
            entry_commission_per_share=fee / qty,
        )

    for n, date in enumerate(dates):
        o, low = panel.open.loc[date], panel.low.loc[date]

        # 1) 전일 결정 체결: 매도 먼저
        pending = queue.popleft() if len(queue) > fill_delay else []
        for order in sorted(pending, key=lambda x: x.side != "SELL"):
            ref = o.get(order.symbol)
            if pd.isna(ref):
                continue  # 그날 거래가 없으면 주문은 버린다
            if order.side == "SELL":
                if order.symbol in positions:
                    sell(order.symbol, order.qty, float(ref), date, order.reason)
            else:
                buy(order, float(ref), date)

        # 2) 손절
        for sym in list(positions):
            pos, lo, op = positions[sym], low.get(sym), o.get(sym)
            if pd.notna(lo) and pos.stop > 0 and lo <= pos.stop:
                ref = min(float(op), pos.stop) if pd.notna(op) else pos.stop
                sell(sym, pos.qty, ref, date, "stop")

        # 3) 평가와 위험 한도 갱신
        marks = last_close.loc[date]
        invested = sum(p.qty * float(marks[s]) for s, p in positions.items())
        equity = cash + invested
        equity_curve[date] = equity
        exposure_curve[date] = invested / equity if equity > 0 else 0.0
        if record_weights and equity > 0:
            weight_rows[date] = {s: p.qty * float(marks[s]) / equity for s, p in positions.items()}
        for ev in guard.update(equity):
            events.append((date, ev))

        if n == len(dates) - 1:
            break

        # 4) 다음 날 주문 결정
        if guard.must_liquidate:
            queue.clear()
            queue.append([Order(s, "SELL", p.qty, "risk_halt") for s, p in positions.items()])
            guard.must_liquidate = False
            continue
        decision = strategy.on_close(date, positions, equity, guard)
        for sym, stop in decision.stops.items():
            if sym in positions and stop > positions[sym].stop:
                positions[sym].stop = stop
        pending = [
            od for od in decision.orders if od.side == "SELL" or guard.entries_allowed
        ]
        if guard.must_halve:
            closing = {od.symbol for od in pending if od.side == "SELL"}
            pending = [od for od in pending if od.side == "SELL"]
            for s, p in positions.items():
                if s not in closing and p.qty // 2 > 0:
                    pending.append(Order(s, "SELL", p.qty // 2, "risk_warn_halve"))
            guard.must_halve = False
        queue.append(pending)

    return BacktestResult(
        equity=pd.Series(equity_curve, name="equity"),
        exposure=pd.Series(exposure_curve, name="exposure"),
        trades=trades,
        traded_notional=traded,
        events=events,
        halt_count=guard.halt_count,
        warn_count=guard.warn_count,
        weights=pd.DataFrame.from_dict(weight_rows, orient="index").fillna(0.0) if record_weights else None,
    )
