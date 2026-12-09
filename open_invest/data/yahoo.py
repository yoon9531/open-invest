"""Yahoo Finance 일봉 받기. 백테스트와 가상 계좌용이다. 실거래 판단에는 토스 시세를 쓴다.

- 가격은 분할과 배당을 반영한 수정주가로 맞춘다(시가·고가·저가도 같은 비율로 조정).
- 받은 데이터는 개인 용도로만 쓰고 저장소에 올리지 않는다(/data/는 .gitignore 대상).
"""

from __future__ import annotations

import csv
import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d&events=div%2Csplit"
NY = ZoneInfo("America/New_York")
CLOSE_BUFFER_MIN = 20  # 정규장 마감(16:00) 뒤 이만큼 지나야 그날 일봉을 확정된 것으로 본다


def read_universe(path: str) -> list[str]:
    syms: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0]
        syms += line.split()
    return list(dict.fromkeys(syms))


def last_completed_session(now: datetime | None = None) -> str:
    """지금 기준으로 일봉이 확정됐을 가장 최근 평일(뉴욕 시간). 휴장일은 따지지 않는다."""
    now = (now or datetime.now(timezone.utc)).astimezone(NY)
    day = now.date()
    if now.hour * 60 + now.minute < 16 * 60 + CLOSE_BUFFER_MIN:
        day = day.fromordinal(day.toordinal() - 1)
    while day.weekday() >= 5:
        day = day.fromordinal(day.toordinal() - 1)
    return day.isoformat()


def fetch(sym: str, start: str, now: datetime | None = None) -> tuple[list[tuple], list[tuple]]:
    """(일봉 행, 배당 행)을 돌려준다. 아직 끝나지 않은 당일 봉은 뺀다.

    일봉 행: (날짜, 시가, 고가, 저가, 종가, 거래량) 수정주가. 배당 행: (배당락일, 주당 배당금) 당시 금액.
    """
    p1 = int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    req = urllib.request.Request(
        URL.format(sym=sym, p1=p1, p2=int(time.time())), headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.load(resp)["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    adj = res["indicators"]["adjclose"][0]["adjclose"]
    cutoff = last_completed_session(now)
    rows = []
    for i, ts in enumerate(res["timestamp"]):
        o, h, l, c, v, a = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i], adj[i]
        if None in (o, h, l, c, a) or c <= 0:
            continue
        day = datetime.fromtimestamp(ts, NY).date().isoformat()
        if day > cutoff:
            continue
        k = a / c  # 수정 비율
        rows.append((day, o * k, h * k, l * k, a, v or 0))
    divs = sorted(
        (datetime.fromtimestamp(d["date"], NY).date().isoformat(), float(d["amount"]))
        for d in (res.get("events", {}).get("dividends", {}) or {}).values()
    )
    return rows, divs


def update(symbols: list[str], out: str | Path, start: str = "1993-01-01", log=print) -> list[str]:
    """종목별 일봉을 `out/종목.csv`, 배당을 `out/dividends/종목.csv`로 저장한다. 실패한 종목 목록을 돌려준다."""
    out = Path(out)
    (out / "dividends").mkdir(parents=True, exist_ok=True)
    failed = []
    for sym in symbols:
        try:
            rows, divs = fetch(sym, start)
            if not rows:
                raise ValueError("받은 일봉이 없음")
        except Exception as e:  # 한 종목 실패가 전체를 멈추지 않게 한다
            failed.append(f"{sym}: {e}")
            continue
        with open(out / f"{sym}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "open", "high", "low", "close", "volume"])
            w.writerows(rows)
        with open(out / "dividends" / f"{sym}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "amount"])
            w.writerows(divs)
        log(f"{sym}: {len(rows)}일 ({rows[0][0]} ~ {rows[-1][0]})")
        time.sleep(0.3)
    return failed


def load_dividends(path: str | Path, symbols: list[str]) -> dict[str, dict[str, float]]:
    """종목 → {배당락일: 주당 배당금}. 파일이 없는 종목은 빈 값."""
    out: dict[str, dict[str, float]] = {}
    for sym in symbols:
        file = Path(path) / "dividends" / f"{sym}.csv"
        if file.exists():
            with open(file) as f:
                out[sym] = {r["date"]: float(r["amount"]) for r in csv.DictReader(f)}
    return out


def update_fx(out: str | Path, start: str = "2020-01-01") -> bool:
    """원/달러 환율(일별 종가)을 `out/USDKRW.csv`로 저장한다. 화면 표시용이며 매매 판단에는 쓰지 않는다."""
    try:
        rows, _ = fetch("KRW=X", start)
    except Exception:
        return False
    if not rows:
        return False
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "USDKRW.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "close"])
        w.writerows((r[0], f"{r[4]:.4f}") for r in rows)
    return True


def latest_fx(path: str | Path, on_or_before: str | None = None) -> dict | None:
    """가장 최근 환율 {"date", "rate"}. on_or_before를 주면 그날까지의 마지막 값. 파일이 없으면 None."""
    file = Path(path) / "USDKRW.csv"
    if not file.exists():
        return None
    with open(file, newline="") as f:
        rows = [r for r in csv.DictReader(f) if not on_or_before or r["date"] <= on_or_before]
    return {"date": rows[-1]["date"], "rate": float(rows[-1]["close"])} if rows else None


def fx_series(path: str | Path, dates: list[str]) -> list[float] | None:
    """dates 각각에 대해 그날까지의 마지막 환율. 환율 파일이 없거나 첫 날짜보다 앞선 값이 없으면 None."""
    file = Path(path) / "USDKRW.csv"
    if not file.exists() or not dates:
        return None
    with open(file, newline="") as f:
        rows = [(r["date"], float(r["close"])) for r in csv.DictReader(f)]
    out, i, last = [], 0, None
    for d in dates:  # 두 목록 모두 날짜순
        while i < len(rows) and rows[i][0] <= d:
            last = rows[i][1]
            i += 1
        if last is None:
            return None
        out.append(round(last, 2))
    return out
