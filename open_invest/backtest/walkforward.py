"""워크포워드 검증.

앞 구간(조정)에서 가장 좋았던 파라미터를 고르고, 바로 다음 구간(시험)에서만 성과를 잰다.
시험 구간들을 하나의 계좌로 이어서 운용한 결과가 표본 외 성과다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

import pandas as pd

from open_invest.backtest.costs import CostModel
from open_invest.backtest.engine import run_backtest
from open_invest.backtest.metrics import TRADING_DAYS, summarize
from open_invest.data.bars import Panel
from open_invest.risk.guard import RiskLimits
from open_invest.types import Trade


@dataclass(frozen=True)
class Window:
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp


@dataclass
class WalkForwardResult:
    equity: pd.Series  # 시험 구간만 이어 붙인 자산 곡선
    trades: list[Trade]
    traded_notional: float
    selections: list[tuple[Window, dict, float]]  # (구간, 고른 파라미터, 조정 구간 점수)
    candidates_tried: int
    exposure: pd.Series | None = None
    window_returns: list[float] | None = None  # 시험 구간별 수익률
    halt_count: int = 0
    warn_count: int = 0
    weights: pd.DataFrame | None = None


def make_windows(
    dates: pd.DatetimeIndex, warmup: int, train_days: int, test_days: int, tail: bool = False
) -> list[Window]:
    """warmup일 이후부터 조정·시험 구간을 test_days씩 밀어 가며 만든다.

    tail이 True면 마지막에 남는 1년 미만의 기간도 시험 구간으로 붙인다(최종 확인용).
    """
    out, i = [], warmup
    while i + train_days + test_days <= len(dates):
        tr0, tr1 = i, i + train_days - 1
        te0, te1 = tr1 + 1, tr1 + test_days
        out.append(Window(dates[tr0], dates[tr1], dates[te0], dates[te1]))
        i += test_days
    if tail and i + train_days < len(dates):
        tr0, tr1 = i, i + train_days - 1
        out.append(Window(dates[tr0], dates[tr1], dates[tr1 + 1], dates[-1]))
    return out


class ScheduledStrategy:
    """시험 구간마다 그 구간에 고른 전략으로 바꿔 가며 결정을 낸다.

    계좌, 보유 종목, 위험 한도 상태는 엔진 쪽에서 끊기지 않고 이어진다.
    """

    def __init__(self, schedule: list[tuple[pd.Timestamp, object]]):
        self.schedule = schedule  # (구간 시작일, 전략) 시작일 오름차순

    def prepare(self, panel: Panel) -> None:
        for _, st in self.schedule:
            st.prepare(panel)

    def on_close(self, date, positions, equity, guard):
        current = self.schedule[0][1]
        for start, st in self.schedule:
            if date >= start:
                current = st
            else:
                break
        return current.on_close(date, positions, equity, guard)


def walk_forward(
    panel: Panel,
    make_strategy: Callable[[dict], object],
    grid: Sequence[dict],
    *,
    warmup: int = 252,
    train_days: int = 3 * TRADING_DAYS,
    test_days: int = TRADING_DAYS,
    score: str = "sharpe",
    initial_cash: float = 10_000.0,
    costs: CostModel | None = None,
    limits: RiskLimits | None = None,
    fill_delay: int = 0,
    record_weights: bool = False,
    tail: bool = False,
) -> WalkForwardResult:
    """구간마다 조정 구간 점수가 가장 좋은 후보를 고르고, 시험 구간들을 하나의 계좌로 이어서 운용한다.

    시험 구간이 바뀌어도 계좌와 위험 한도 상태(낙폭 기준 고점 등)는 초기화되지 않는다.
    """
    windows = make_windows(panel.dates, warmup, train_days, test_days, tail)
    if not windows:
        raise ValueError("데이터가 워크포워드 구간 하나를 만들기에도 부족합니다.")
    common = dict(initial_cash=initial_cash, costs=costs, limits=limits, fill_delay=fill_delay)
    built = []
    for params in grid:
        st = make_strategy(params)
        st.prepare(panel)  # 지표는 과거 값만 쓰므로 한 번 계산해 모든 구간에서 재사용한다
        built.append(st)
    selections, schedule = [], []
    for w in windows:
        best, best_score = 0, float("-inf")
        if len(grid) > 1:
            for k, st in enumerate(built):
                r = run_backtest(panel, st, start=w.train_start, end=w.train_end, prepared=True, **common)
                s = summarize(r.equity)[score]
                if s > best_score:
                    best, best_score = k, s
        selections.append((w, grid[best], best_score))
        schedule.append((w.test_start, built[best]))
    r = run_backtest(
        panel, ScheduledStrategy(schedule), start=windows[0].test_start, end=windows[-1].test_end,
        prepared=True, record_weights=record_weights, **common,
    )
    window_returns, prev = [], initial_cash
    for w in windows:
        cur = float(r.equity.loc[w.test_end])
        window_returns.append(cur / prev - 1.0)
        prev = cur
    return WalkForwardResult(
        equity=r.equity,
        trades=r.trades,
        traded_notional=r.traded_notional,
        selections=selections,
        candidates_tried=len(grid),
        exposure=r.exposure,
        window_returns=window_returns,
        halt_count=r.halt_count,
        warn_count=r.warn_count,
        weights=r.weights,
    )
