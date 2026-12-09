"""일봉 이벤트 방식 백테스트 엔진.

하루의 순서:
1. 전일 종가에 정해진 주문을 당일 시가에 체결한다(매도 먼저, 그다음 매수).
2. 당일 저가가 손절가 이하이면 손절한다. 시가가 이미 손절가 아래면 시가에 체결된다(갭).
3. 종가로 자산을 평가하고 위험 한도 상태를 갱신한다.
4. 전략이 종가까지의 정보로 다음 날 주문을 정한다.

신호와 체결 사이에 항상 하루가 있으므로 미래 참조가 생기지 않는다.
체결과 장부 처리는 가상 계좌(`open_invest/broker/paper.py`)가 맡는다. 상시 구동 프로그램도 같은 코드를 쓴다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from open_invest.backtest.costs import CostModel
from open_invest.broker.paper import PaperAccount
from open_invest.data.bars import Panel
from open_invest.risk.guard import RiskLimits
from open_invest.types import Trade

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
    acct = PaperAccount(initial_cash, limits, costs)
    weight_rows: dict[pd.Timestamp, dict[str, float]] = {}
    events: list[tuple[pd.Timestamp, str]] = []
    equity_curve: dict[pd.Timestamp, float] = {}
    exposure_curve: dict[pd.Timestamp, float] = {}

    for n, date in enumerate(dates):
        # 1) 전일 결정 체결(매도 먼저)과 2) 손절
        acct.open_session(date, panel.open.loc[date], panel.low.loc[date], fill_delay)

        # 3) 평가와 위험 한도 갱신
        marks = last_close.loc[date]
        equity, exposure, evs = acct.close_session(marks)
        equity_curve[date] = equity
        exposure_curve[date] = exposure
        if record_weights and equity > 0:
            weight_rows[date] = acct.weights(marks, equity)
        events += [(date, ev) for ev in evs]

        if n == len(dates) - 1:
            break

        # 4) 다음 날 주문 결정
        acct.decide(date, strategy, equity)

    trades, traded, guard = acct.trades, acct.traded, acct.guard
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
