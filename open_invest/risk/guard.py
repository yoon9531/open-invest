"""위험 한도: 포지션 크기 계산과 계좌 단위 보호 장치.

백테스트, 가상 계좌, 실거래가 이 모듈을 그대로 함께 쓴다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum


@dataclass(frozen=True)
class RiskLimits:
    risk_per_trade: float = 0.0075  # 거래 1건이 손절될 때 잃는 계좌 비율
    max_weight: float = 0.20  # 한 종목 최대 비중
    daily_loss_limit: float = 0.02  # 하루 손실이 이 이상이면 다음 날 신규 진입 중단
    dd_warn: float = 0.15  # 낙폭 경고
    dd_halt: float = 0.25  # 낙폭 정지
    warn_block_days: int = 10  # 경고 진입 후 신규 진입을 막는 거래일 수
    warn_release: float = 0.075  # 낙폭이 이 아래로 회복되면 경고 해제(경고선의 절반)
    # 실제 운용에서는 정지 후 사람이 검토해야 재가동된다.
    # 백테스트에서는 그 검토를 이 거래일 수만큼의 휴지로 대신한다.
    halt_days: int = 21


class RiskState(Enum):
    NORMAL = "normal"
    WARN = "warn"
    HALT = "halt"


def position_size(
    equity: float, entry: float, stop: float, limits: RiskLimits, scale: float = 1.0
) -> int:
    """위험 고정 방식의 수량.

    수량 = (계좌 × 건당 위험 × scale) ÷ (진입가 − 손절가), 종목 최대 비중으로 상한.
    """
    risk_per_share = entry - stop
    if not (entry > 0 and risk_per_share > 0 and equity > 0 and scale > 0):
        return 0
    by_risk = equity * limits.risk_per_trade * scale / risk_per_share
    by_weight = equity * limits.max_weight / entry
    qty = math.floor(min(by_risk, by_weight))
    return max(qty, 0)


class RiskGuard:
    """매 거래일 종가 기준 계좌 자산을 받아 상태를 갱신한다.

    - 낙폭 15%: 경고. 보유 포지션을 절반으로 줄이고 일정 기간 신규 진입을 막는다.
      그 뒤에는 낙폭이 7.5% 아래로 회복될 때까지 절반 크기로만 진입한다.
    - 낙폭 25%: 정지. 전량 청산하고 매매를 멈춘다.
    - 하루 손실 2%: 다음 거래일 신규 진입 중단.
    """

    def __init__(self, limits: RiskLimits, equity: float):
        self.limits = limits
        self.state = RiskState.NORMAL
        self.peak = equity
        self.last_equity = equity
        self.drawdown = 0.0
        self.daily_blocked = False
        self.block_left = 0
        self.halt_left = 0
        self.halt_count = 0
        self.warn_count = 0
        # 한 번만 처리할 조치. 엔진이 읽고 지운다.
        self.must_halve = False
        self.must_liquidate = False

    def update(self, equity: float) -> list[str]:
        lim = self.limits
        events: list[str] = []
        day_ret = equity / self.last_equity - 1.0 if self.last_equity > 0 else 0.0
        self.daily_blocked = day_ret <= -lim.daily_loss_limit
        if self.daily_blocked:
            events.append("daily_loss_limit")
        self.last_equity = equity

        if self.state is RiskState.HALT:
            self.halt_left -= 1
            if self.halt_left <= 0:
                # 검토를 마치고 재가동: 현재 자산을 새 기준점으로 삼는다.
                self.state = RiskState.NORMAL
                self.peak = equity
                self.drawdown = 0.0
                events.append("halt_end")
            return events

        self.peak = max(self.peak, equity)
        self.drawdown = 1.0 - equity / self.peak if self.peak > 0 else 0.0

        if self.drawdown >= lim.dd_halt:
            self.state = RiskState.HALT
            self.halt_left = lim.halt_days
            self.halt_count += 1
            self.must_liquidate = True
            self.must_halve = False
            events.append("halt")
        elif self.state is RiskState.NORMAL and self.drawdown >= lim.dd_warn:
            self.state = RiskState.WARN
            self.block_left = lim.warn_block_days
            self.warn_count += 1
            self.must_halve = True
            events.append("warn")
        elif self.state is RiskState.WARN:
            self.block_left = max(0, self.block_left - 1)
            if self.drawdown <= lim.warn_release:
                self.state = RiskState.NORMAL
                events.append("warn_end")
        return events

    @property
    def scale(self) -> float:
        """신규 포지션 크기에 곱하는 배율."""
        if self.state is RiskState.NORMAL:
            return 1.0
        if self.state is RiskState.WARN:
            return 0.5
        return 0.0

    @property
    def entries_allowed(self) -> bool:
        if self.daily_blocked or self.state is RiskState.HALT:
            return False
        if self.state is RiskState.WARN:
            return self.block_left == 0
        return True
