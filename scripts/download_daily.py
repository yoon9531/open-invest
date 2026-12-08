"""Yahoo Finance에서 과거 일봉을 받아 data/daily/종목.csv로 저장한다.

    python scripts/download_daily.py --universe universe/us_large.txt --start 2005-01-01

- 백테스트용이다. 실거래 판단에는 토스 시세를 쓴다.
- 가격은 분할과 배당을 반영한 수정주가로 맞춘다(시가·고가·저가도 같은 비율로 조정).
- 받은 데이터는 개인 용도로만 쓰고 저장소에 올리지 않는다(data/는 .gitignore 대상).
"""

from __future__ import annotations

import argparse
import csv
import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d&events=div%2Csplit"
NY = ZoneInfo("America/New_York")


def read_universe(path: str) -> list[str]:
    syms: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0]
        syms += line.split()
    return list(dict.fromkeys(syms))


def fetch(sym: str, start: str) -> list[tuple]:
    p1 = int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    req = urllib.request.Request(
        URL.format(sym=sym, p1=p1, p2=int(time.time())), headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.load(resp)["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    adj = res["indicators"]["adjclose"][0]["adjclose"]
    rows = []
    for i, ts in enumerate(res["timestamp"]):
        o, h, l, c, v, a = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i], adj[i]
        if None in (o, h, l, c, a) or c <= 0:
            continue
        k = a / c  # 수정 비율
        day = datetime.fromtimestamp(ts, NY).date().isoformat()
        rows.append((day, o * k, h * k, l * k, a, v or 0))
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="universe/us_large.txt")
    ap.add_argument("--start", default="2005-01-01")
    ap.add_argument("--out", default="data/daily")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    failed = []
    for sym in read_universe(args.universe):
        try:
            rows = fetch(sym, args.start)
        except Exception as e:  # 한 종목 실패가 전체를 멈추지 않게 한다
            failed.append(f"{sym}: {e}")
            continue
        with open(out / f"{sym}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "open", "high", "low", "close", "volume"])
            w.writerows(rows)
        print(f"{sym}: {len(rows)}일 ({rows[0][0]} ~ {rows[-1][0]})")
        time.sleep(0.3)
    if failed:
        print("\n받지 못한 종목:")
        print("\n".join(failed))


if __name__ == "__main__":
    main()
