import numpy as np
import pandas as pd
import pytest

from open_invest.data.bars import panel_from_frames
from open_invest.data.synthetic import make_synthetic_panel


def frame(opens, highs, lows, closes, start="2024-01-01"):
    idx = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1e6}, index=idx
    )


def flat_frame(prices, start="2024-01-01"):
    """시가=고가=저가=종가인 단순 일봉."""
    p = np.asarray(prices, dtype=float)
    return frame(p, p, p, p, start)


@pytest.fixture(scope="session")
def synth():
    return make_synthetic_panel(n_days=1600, n_stocks=20, seed=3)
