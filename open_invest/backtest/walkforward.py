"""워크포워드 검증.

앞 구간(조정)에서 가장 좋았던 파라미터를 고르고, 바로 다음 구간(시험)에서만 성과를 잰다.
시험 구간들을 이어 붙인 결과가 표본 외 성과다.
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


def make_windows(
    dates: pd.DatetimeIndex, warmup: int, train_days: int, test_days: int
) -> list[Window]:
    """warmup일 이후부터 조정·시험 구간을 test_days씩 밀어 가며 만든다."""
    out, i = [], warmup
    while i + train_days + test_days <= len(dates):
        tr0, tr1 = i, i + train_days - 1
        te0, te1 = tr1 + 1, tr1 + test_days
        out.append(Window(dates[tr0], dates[tr1], dates[te0], dates[te1]))
        i += test_days
    return out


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
) -> WalkForwardResult:
    windows = make_windows(panel.dates, warmup, train_days, test_days)
    if not windows:
        raise ValueError("데이터가 워크포워드 구간 하나를 만들기에도 부족합니다.")
    common = dict(initial_cash=initial_cash, costs=costs, limits=limits)
    pieces, trades, selections, traded = [], [], [], 0.0
    exposures, window_returns, halts, warns = [], [], 0, 0
    capital = initial_cash
    for w in windows:
        best, best_score = None, float("-inf")
        for params in grid:
            r = run_backtest(panel, make_strategy(params), start=w.train_start, end=w.train_end, **common)
            s = summarize(r.equity)[score]
            if s > best_score:
                best, best_score = params, s
        selections.append((w, best, best_score))
        r = run_backtest(panel, make_strategy(best), start=w.test_start, end=w.test_end, **common)
        # 각 시험 구간은 현금에서 새로 시작한다. 구간별 수익률을 이어 붙인다.
        pieces.append(r.equity / initial_cash * capital)
        capital = float(pieces[-1].iloc[-1])
        exposures.append(r.exposure)
        window_returns.append(float(r.equity.iloc[-1] / initial_cash - 1.0))
        halts += r.halt_count
        warns += r.warn_count
        trades.extend(r.trades)
        traded += r.traded_notional
    return WalkForwardResult(
        equity=pd.concat(pieces),
        trades=trades,
        traded_notional=traded,
        selections=selections,
        candidates_tried=len(grid),
        exposure=pd.concat(exposures),
        window_returns=window_returns,
        halt_count=halts,
        warn_count=warns,
    )
