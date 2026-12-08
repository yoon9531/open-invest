"""전략 인터페이스."""

from __future__ import annotations

from typing import Mapping, Protocol

import pandas as pd

from open_invest.data.bars import Panel
from open_invest.risk.guard import RiskGuard
from open_invest.types import Decision, Position


class Strategy(Protocol):
    def prepare(self, panel: Panel) -> None:
        """지표를 미리 계산한다. 과거 값만 쓰는 계산이어야 한다."""

    def on_close(
        self,
        date: pd.Timestamp,
        positions: Mapping[str, Position],
        equity: float,
        guard: RiskGuard,
    ) -> Decision:
        """그날 종가까지의 정보로 결정을 낸다. 주문은 다음 거래일 시가에 체결된다."""
