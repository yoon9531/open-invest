"""상시 구동의 핵심: 확정된 일봉을 하루씩 처리해 가상 계좌를 움직인다.

- 저장소에 기록된 마지막 날 이후의 거래일만 순서대로 처리한다. 며칠 꺼져 있었어도
  다시 켜면 빠진 날을 차례로 따라잡는다. 같은 날을 두 번 처리하지 않는다.
- 하루 처리는 백테스트 엔진과 같은 가상 계좌 코드(`open_invest/broker/paper.py`)를 쓴다.
- 낙폭 정지는 스스로 풀리지 않는다. 사람이 `resume`으로 풀어야 한다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import pandas as pd

from open_invest.broker.paper import PaperAccount
from open_invest.data.bars import Panel
from open_invest.risk.guard import RiskState
from open_invest.runner.store import Store
from open_invest.strategy.registry import StrategySpec

NEVER = 10**9  # 정지 후 자동 재개까지의 거래일 수. 사실상 '사람이 풀 때까지'
DIVIDEND_TAX = 0.15  # 미국 주식 배당의 원천징수 세율


@dataclass
class DaySummary:
    date: str
    equity: float
    cash: float
    exposure: float
    state: str
    fills: list  # 그날 끝난 거래(Trade)
    orders: list  # 다음 거래일에 체결할 주문(Order)
    events: list[str]
    dividends: float = 0.0


def _limits(spec: StrategySpec, manual_resume: bool):
    return replace(spec.limits, halt_days=NEVER) if manual_resume else spec.limits


def run_days(
    spec: StrategySpec,
    panel: Panel,
    store: Store,
    *,
    initial_cash: float = 10_000.0,
    start=None,
    until=None,
    manual_resume: bool = True,
    dividends: dict[str, dict[str, float]] | None = None,
    max_days: int | None = None,
) -> list[DaySummary]:
    """저장소의 마지막 날 다음부터 panel의 끝(또는 until)까지 처리한다.

    새 계좌는 start(없으면 panel의 마지막 날)에서 시작한다. 첫날은 평가와 주문 결정만 한다.
    """
    limits = _limits(spec, manual_resume)
    strategy = spec.build()
    strategy.prepare(panel)
    marks_all = panel.close.ffill()

    saved = store.get("account")
    last = store.get("last_date")
    if saved is None:
        acct = PaperAccount(initial_cash, limits, spec.costs)
        first = pd.Timestamp(start) if start is not None else panel.dates[-1]
        dates = panel.dates[panel.dates >= first]
        store.set("created", {"initial_cash": initial_cash, "first_date": str(first.date())})
    else:
        acct = PaperAccount.from_dict(saved, limits, spec.costs)
        dates = panel.dates[panel.dates > pd.Timestamp(last)]
    if until is not None:
        dates = dates[dates <= pd.Timestamp(until)]
    if max_days is not None:
        dates = dates[:max_days]

    running = {"name": spec.name, "version": spec.version}
    version_events = []
    if store.get("strategy") not in (None, running):
        version_events.append(("strategy_changed", f"{store.get('strategy')} -> {running}"))
    store.set("strategy", running)

    out: list[DaySummary] = []
    prev = pd.Timestamp(last) if last else None  # 직전에 처리한 날
    for date in dates:
        day = str(date.date())
        events: list[tuple[str, str]] = version_events
        version_events = []
        n_before = len(acct.trades)

        # 배당: 배당락일 전날까지 들고 있던 수량에 대해 세후 금액을 현금으로 받는다.
        # 시세는 수정주가라, 배당락 이후에 받은 자료에서는 그 전날들의 가격이 배당만큼 낮게 다시 적힌다.
        # 전날 평가에 쓴 가격이 지금 자료의 전날 가격과 다를 때만(=전날을 배당 반영 전 가격으로 평가했을 때만)
        # 현금으로 넣는다. 과거를 한꺼번에 재생할 때는 가격에 이미 배당이 들어 있으므로 넣지 않는다.
        div_cash = 0.0
        prev_marks = store.get("last_marks") or {}
        if prev is not None:
            for sym, pos in acct.positions.items():
                amt = (dividends or {}).get(sym, {}).get(day)
                old_mark, now_mark = prev_marks.get(sym), marks_all.at[prev, sym]
                if amt and old_mark and abs(float(now_mark) / old_mark - 1.0) > 1e-6:
                    div_cash += pos.qty * amt * (1.0 - DIVIDEND_TAX)
        if div_cash:
            acct.cash += div_cash
            events.append(("dividend", f"{div_cash:.2f}"))

        acct.open_session(date, panel.open.loc[date], panel.low.loc[date])
        equity, exposure, evs = acct.close_session(marks_all.loc[date])
        events += [(e, "") for e in evs]
        orders = acct.decide(date, strategy, equity)
        fills = acct.trades[n_before:]

        store.commit_day(
            day, acct.to_dict(), equity, acct.cash, exposure, acct.guard.state.value,
            [(t.symbol, str(pd.Timestamp(t.entry_date).date()), str(pd.Timestamp(t.exit_date).date()),
              t.qty, t.entry_price, t.exit_price, t.pnl, t.reason) for t in fills],
            [(day, o.symbol, o.side, o.qty, o.reason, o.stop) for o in orders],
            events,
        )
        store.set("last_marks", {s: float(marks_all.at[date, s]) for s in acct.positions})
        prev = date
        out.append(DaySummary(day, equity, acct.cash, exposure, acct.guard.state.value, fills, orders,
                              [k for k, _ in events], div_cash))
    return out


def resume(spec: StrategySpec, store: Store, reason: str) -> None:
    """낙폭 정지를 사람이 푼다. 현재 자산을 새 기준 고점으로 삼는다. 사유를 반드시 남긴다."""
    if not reason.strip():
        raise ValueError("정지를 푸는 사유를 적어야 합니다.")
    saved = store.get("account")
    if saved is None:
        raise ValueError("계좌가 없습니다.")
    acct = PaperAccount.from_dict(saved, _limits(spec, True), spec.costs)
    g = acct.guard
    if g.state is not RiskState.HALT:
        raise ValueError(f"정지 상태가 아닙니다(현재 {g.state.value}).")
    g.state, g.peak, g.drawdown, g.halt_left = RiskState.NORMAL, g.last_equity, 0.0, 0
    store.set("account", acct.to_dict())
    store.add_event(store.get("last_date"), "resume", reason)
