"""거래비용 모델: 수수료, 스프레드, 슬리피지."""

from __future__ import annotations

from dataclasses import dataclass, replace

from open_invest.types import Side


@dataclass(frozen=True)
class CostModel:
    """기본값은 왕복 약 0.3%가 되도록 잡은 가정값이다.

    실제 요율은 토스 `GET /api/v1/commissions`와 실거래 체결 기록으로 교체한다.
    """

    commission_rate: float = 0.001  # 거래 금액 대비 수수료율(편도)
    half_spread_bps: float = 2.0  # 스프레드의 절반(편도), 1bp = 0.01%
    slippage_bps: float = 3.0  # 슬리피지(편도)

    def fill_price(self, side: Side, ref_price: float) -> float:
        """기준가에 스프레드와 슬리피지를 불리한 방향으로 더한 체결가."""
        adj = (self.half_spread_bps + self.slippage_bps) / 10_000.0
        return ref_price * (1.0 + adj) if side == "BUY" else ref_price * (1.0 - adj)

    def commission(self, notional: float) -> float:
        return abs(notional) * self.commission_rate

    def scaled(self, k: float) -> "CostModel":
        """모든 비용을 k배로 가정한 모델. 비용 스트레스 시험에 쓴다."""
        return replace(
            self,
            commission_rate=self.commission_rate * k,
            half_spread_bps=self.half_spread_bps * k,
            slippage_bps=self.slippage_bps * k,
        )

    @property
    def round_trip(self) -> float:
        """사고파는 왕복 한 번의 비용 비율(근사)."""
        return 2 * (self.commission_rate + (self.half_spread_bps + self.slippage_bps) / 10_000.0)
