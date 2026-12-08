"""기술 지표. 모두 과거 값만 쓰는 계산이라 미래 참조가 없다."""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """단순이동평균. n일이 다 차기 전에는 NaN."""
    return df.rolling(n, min_periods=n).mean()


def roc(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """n일 전 대비 수익률."""
    return df / df.shift(n) - 1.0


def atr(high: pd.DataFrame, low: pd.DataFrame, close: pd.DataFrame, n: int) -> pd.DataFrame:
    """평균 실제 변동폭(ATR). 전일 종가 대비 갭을 포함한 하루 변동폭의 n일 평균."""
    prev = close.shift(1)
    tr = np.maximum(high - low, np.maximum((high - prev).abs(), (low - prev).abs()))
    return tr.rolling(n, min_periods=n).mean()


def rsi(close: pd.DataFrame, n: int) -> pd.DataFrame:
    """와일더 방식 RSI(0~100). 최근 n일의 상승폭과 하락폭 비율."""
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))
