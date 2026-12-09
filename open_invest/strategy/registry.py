"""전략 버전 파일(YAML) 읽기."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from pathlib import Path

import yaml

from open_invest.backtest.costs import CostModel
from open_invest.risk.guard import RiskLimits
from open_invest.strategy.allocation import (
    GradedExposure, GradedExposureParams, IndexRegime, IndexRegimeParams, Rotation, RotationParams,
    TrendBasket, TrendBasketParams, VolTarget, VolTargetParams,
)
from open_invest.strategy.mean_reversion import MeanReversion, MeanReversionParams
from open_invest.strategy.ml_select import MLSelect, MLSelectParams
from open_invest.strategy.trend_momentum import TrendMomentum, TrendMomentumParams

STRATEGIES = {
    "trend_momentum": (TrendMomentum, TrendMomentumParams),
    "index_regime": (IndexRegime, IndexRegimeParams),
    "graded_exposure": (GradedExposure, GradedExposureParams),
    "vol_target": (VolTarget, VolTargetParams),
    "rotation": (Rotation, RotationParams),
    "trend_basket": (TrendBasket, TrendBasketParams),
    "mean_reversion": (MeanReversion, MeanReversionParams),
    "ml_select": (MLSelect, MLSelectParams),
}


@dataclass(frozen=True)
class StrategySpec:
    name: str
    version: int
    status: str
    params: dict
    limits: RiskLimits
    costs: CostModel
    grid: list[dict]

    def build(self, overrides: dict | None = None):
        cls, params_cls = STRATEGIES[self.name]
        merged = {**self.params, **(overrides or {})}
        merged = {k: tuple(v) if isinstance(v, list) else v for k, v in merged.items()}
        return cls(params_cls(**merged))


def load_spec(path: str | Path) -> StrategySpec:
    return parse_spec(Path(path).read_text(encoding="utf-8"))


def parse_spec(text: str) -> StrategySpec:
    raw = yaml.safe_load(text)
    if raw["name"] not in STRATEGIES:
        raise ValueError(f"알 수 없는 전략: {raw['name']}")
    grid_axes = raw.get("grid") or {}
    grid = [dict(zip(grid_axes, combo)) for combo in itertools.product(*grid_axes.values())] if grid_axes else [{}]
    return StrategySpec(
        name=raw["name"],
        version=int(raw["version"]),
        status=raw.get("status", "draft"),
        params=raw.get("params") or {},
        limits=RiskLimits(**(raw.get("risk") or {})),
        costs=CostModel(**(raw.get("costs") or {})),
        grid=grid,
    )
