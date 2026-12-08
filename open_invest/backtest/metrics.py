"""성과 지표."""

from __future__ import annotations

import numpy as np
import pandas as pd

from open_invest.types import Trade

TRADING_DAYS = 252


def max_drawdown(equity: pd.Series) -> float:
    """고점 대비 최대 하락률(양수). 예: 0.15 = 15% 하락."""
    if len(equity) == 0:
        return 0.0
    return float((1.0 - equity / equity.cummax()).max())


def summarize(
    equity: pd.Series,
    trades: list[Trade] | None = None,
    traded_notional: float = 0.0,
    exposure: pd.Series | None = None,
) -> dict[str, float]:
    """자산 곡선과 거래 기록에서 지표를 계산한다. 샤프 지수는 무위험 수익률 0 기준."""
    ret = equity.pct_change().dropna()
    years = max(len(ret), 1) / TRADING_DAYS
    total = float(equity.iloc[-1] / equity.iloc[0] - 1.0)
    cagr = float((equity.iloc[-1] / equity.iloc[0]) ** (1.0 / years) - 1.0)
    vol = float(ret.std() * np.sqrt(TRADING_DAYS)) if len(ret) > 1 else 0.0
    sharpe = float(ret.mean() / ret.std() * np.sqrt(TRADING_DAYS)) if len(ret) > 1 and ret.std() > 0 else 0.0
    mdd = max_drawdown(equity)
    out = {
        "total_return": total,
        "cagr": cagr,
        "volatility": vol,
        "sharpe": sharpe,
        "max_drawdown": mdd,
        "calmar": cagr / mdd if mdd > 0 else 0.0,
        "years": years,
    }
    if exposure is not None and len(exposure):
        out["avg_exposure"] = float(exposure.mean())
    if traded_notional:
        out["turnover"] = traded_notional / float(equity.mean()) / years
    if trades is not None:
        pnl = np.array([t.pnl for t in trades], dtype=float)
        wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
        out["trades"] = float(len(pnl))
        out["trades_per_year"] = len(pnl) / years
        out["win_rate"] = float(len(wins) / len(pnl)) if len(pnl) else 0.0
        out["payoff"] = float(wins.mean() / -losses.mean()) if len(wins) and len(losses) and losses.mean() < 0 else 0.0
        out["expectancy"] = float(pnl.mean()) if len(pnl) else 0.0
    return out
