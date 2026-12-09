"""엔진 검증용 합성 일봉.

실제 시장이 아니다. 여기서 나온 수익률은 전략의 성과 근거로 쓸 수 없고,
엔진과 위험 관리 코드가 의도대로 동작하는지 확인하는 데에만 쓴다.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from open_invest.data.bars import Panel, panel_from_frames


def make_synthetic_panel(
    n_days: int = 2520,
    n_stocks: int = 30,
    seed: int = 7,
    start: str = "2015-01-02",
) -> Panel:
    """상승·하락 국면이 번갈아 오는 시장 요인과, 그에 연동된 종목들을 만든다.

    첫 열은 지수 역할의 SPY다.
    """
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=n_days)

    # 국면 전환: 상승(연 +14%, 변동성 12%), 하락(연 -30%, 변동성 30%)
    bull = True
    mkt = np.empty(n_days)
    for t in range(n_days):
        if rng.random() < (1 / 500 if bull else 1 / 120):
            bull = not bull
        mu, vol = (0.14, 0.12) if bull else (-0.30, 0.30)
        mkt[t] = mu / 252 + vol / np.sqrt(252) * rng.standard_normal()

    frames = {"SPY": _bars_from_returns(mkt, 100.0, dates, rng)}
    for k in range(n_stocks):
        beta = rng.uniform(0.6, 1.6)
        # 종목 고유의 느린 추세(수개월 지속)를 넣어 추세가 존재하는 세계로 만든다.
        drift = np.repeat(rng.normal(0.0, 0.25 / 252, n_days // 120 + 1), 120)[:n_days]
        idio = rng.uniform(0.15, 0.35) / np.sqrt(252) * rng.standard_normal(n_days)
        ret = beta * mkt + drift + idio
        frames[f"S{k:02d}"] = _bars_from_returns(ret, rng.uniform(20, 300), dates, rng)
    return panel_from_frames(frames)


def _bars_from_returns(ret, p0, dates, rng) -> pd.DataFrame:
    close = p0 * np.exp(np.cumsum(ret))
    prev = np.concatenate([[p0], close[:-1]])
    open_ = prev * np.exp(rng.normal(0, 0.004, len(ret)))  # 시가 갭
    span = np.abs(rng.normal(0, 0.006, len(ret)))
    high = np.maximum(open_, close) * (1 + span)
    low = np.minimum(open_, close) * (1 - span)
    volume = rng.integers(1_000_000, 5_000_000, len(ret)).astype(float)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume}, index=dates
    )
