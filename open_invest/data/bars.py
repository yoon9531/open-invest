"""일봉 데이터 묶음(Panel)과 CSV 읽기."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

FIELDS = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class Panel:
    """날짜(행) × 종목(열) 형태의 일봉 묶음. 상장 전 구간은 NaN."""

    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    volume: pd.DataFrame

    @property
    def dates(self) -> pd.DatetimeIndex:
        return self.close.index

    @property
    def symbols(self) -> list[str]:
        return list(self.close.columns)

    def truncate(self, end) -> "Panel":
        """end(포함) 이후 데이터를 잘라낸다. 최종 확인 기간을 떼어 둘 때 쓴다."""
        return Panel(*(getattr(self, f).loc[:end] for f in FIELDS))


def panel_from_frames(frames: dict[str, pd.DataFrame]) -> Panel:
    """종목별 일봉 표(날짜 색인, open/high/low/close/volume 열)를 Panel로 합친다."""
    if not frames:
        raise ValueError("종목 데이터가 없습니다.")
    out = {}
    for f in FIELDS:
        wide = pd.DataFrame({sym: df[f] for sym, df in frames.items()}).sort_index()
        wide.index = pd.DatetimeIndex(wide.index)
        out[f] = wide.astype(float)
    return Panel(**out)


def load_csv_dir(path: str | Path, symbols: list[str] | None = None) -> Panel:
    """폴더 안의 `종목.csv` 파일들을 읽는다. symbols를 주면 그 종목만 읽는다.

    각 파일은 date,open,high,low,close,volume 열을 가진다(열 이름 대소문자 무시).
    """
    frames = {}
    for file in sorted(Path(path).glob("*.csv")):
        if symbols is not None and file.stem.upper() not in symbols:
            continue
        df = pd.read_csv(file)
        df.columns = [c.strip().lower() for c in df.columns]
        missing = {"date", *FIELDS} - set(df.columns)
        if missing:
            raise ValueError(f"{file.name}: 열이 없습니다: {sorted(missing)}")
        df["date"] = pd.to_datetime(df["date"])
        df = df.drop_duplicates("date").set_index("date").sort_index()
        frames[file.stem.upper()] = df[list(FIELDS)]
    if not frames:
        raise FileNotFoundError(f"{path} 에 CSV 파일이 없습니다.")
    return panel_from_frames(frames)
