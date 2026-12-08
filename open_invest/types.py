"""백테스트, 가상 계좌, 실거래가 함께 쓰는 기본 자료형."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import pandas as pd

Side = Literal["BUY", "SELL"]


@dataclass(frozen=True)
class Order:
    symbol: str
    side: Side
    qty: int
    reason: str
    # 매수 주문에만 쓴다. 체결되면 이 가격이 포지션의 초기 손절가가 된다.
    stop: float | None = None


@dataclass
class Position:
    qty: int
    entry_price: float  # 비용을 반영한 체결가
    entry_date: pd.Timestamp
    stop: float
    entry_commission_per_share: float = 0.0


@dataclass(frozen=True)
class Trade:
    symbol: str
    entry_date: pd.Timestamp
    exit_date: pd.Timestamp
    qty: int
    entry_price: float
    exit_price: float
    pnl: float  # 수수료까지 뺀 손익
    reason: str


@dataclass
class Decision:
    """전략이 하루 종가를 보고 내는 결정. 주문은 다음 거래일 시가에 체결된다."""

    orders: list[Order] = field(default_factory=list)
    # 종목별 새 손절가. 엔진은 기존 손절가보다 높을 때만 반영한다.
    stops: dict[str, float] = field(default_factory=dict)
