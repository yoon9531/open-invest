"""손실 원인 정리: 손실로 끝난 거래와 평가 손실 중인 보유를 사실에 근거해 분류한다.

판단이 아니라 측정이다. 각 거래에 대해 보유 기간, 보유 중 최고 수익, 같은 기간 SPY 수익률,
청산 직전 종가 대비 체결가를 재고, 정해 둔 기준으로 원인 꼬리표를 붙인다.
여기서 나온 원인은 새 규칙의 후보일 뿐이다. 규칙으로 넣으려면 검증 기준을 통과해야 한다.
"""

from __future__ import annotations

import pandas as pd

MARKET_DROP = -0.03  # 같은 기간 SPY가 이만큼 이상 내렸으면 '시장 전체 하락'
GIVE_BACK = 0.05  # 보유 중 이만큼 이상 올랐다가 손실로 끝났으면 '이익 반납'
QUICK_DAYS = 42  # 이 거래일 안에 손실로 끝났으면 '진입 직후 반전'
GAP = -0.02  # 전날 종가보다 이만큼 이상 낮게 체결됐으면 '갭 하락 체결'

# 대표 원인을 고르는 순서와, 원인별로 살펴볼 점
CAUSES = {
    "낙폭 한도 청산": "계좌 낙폭이 한도에 닿아 강제로 줄였다. 한도가 제 역할을 한 것이다. 한도까지 간 경위(여러 자산이 함께 내렸는지)를 본다.",
    "갭 하락 체결": "밤사이 가격이 뛰어내려 정한 가격보다 나쁘게 팔렸다. 일봉 전략에서는 피하기 어렵다. 잦으면 종목당 비중을 본다.",
    "진입 직후 반전": "사자마자 추세가 꺾였다(휩쏘). 진입 여유 폭이나 재진입 대기 규칙이 후보다.",
    "이익 반납": "오른 뒤 되돌려 주고 손실로 끝났다. 이익 보호 규칙(손절가 끌어올리기)이 후보다.",
    "시장 전체 하락": "시장이 함께 내렸다. 종목 문제가 아니라 주식 비중 문제다.",
    "이 자산만 하락": "시장은 버텼는데 이 자산만 내렸다. 자산 고유의 움직임이다.",
    "기타": "위 기준에 들지 않는 작은 손실이다.",
}
EXIT_KINDS = {"stop": "손절가 도달", "risk_halt": "낙폭 정지로 전량 청산", "risk_warn_halve": "낙폭 경고로 절반 축소"}


def _measure(sym: str, entry_date: str, end_date: str, entry: float, panel) -> dict:
    """보유 기간의 사실들. 시세가 없으면 빈 값."""
    if panel is None or sym not in panel.close.columns:
        return {}
    close = panel.close[sym].dropna()
    held = close.loc[pd.Timestamp(entry_date):pd.Timestamp(end_date)]
    if held.empty:
        return {}
    before = close.loc[:pd.Timestamp(end_date)].iloc[:-1]
    out = {"days": len(held), "mfe": float(held.max() / entry - 1),
           "prev_close": float(before.iloc[-1]) if len(before) else None}
    if "SPY" in panel.close.columns:
        spy = panel.close["SPY"].dropna().loc[pd.Timestamp(entry_date):pd.Timestamp(end_date)]
        if len(spy) > 1:
            out["spy"] = float(spy.iloc[-1] / spy.iloc[0] - 1)
    return out


def _tags(reason: str, ret: float, m: dict, exit_price: float | None) -> list[str]:
    tags = []
    if reason.startswith("risk_"):
        tags.append("낙폭 한도 청산")
    prev = m.get("prev_close")
    if exit_price is not None and prev and exit_price / prev - 1 <= GAP:
        tags.append("갭 하락 체결")
    if m.get("days") is not None and m["days"] <= QUICK_DAYS and exit_price is not None and not reason.startswith("risk_"):
        tags.append("진입 직후 반전")
    if m.get("mfe", 0.0) >= GIVE_BACK:
        tags.append("이익 반납")
    if "spy" in m:
        if m["spy"] <= MARKET_DROP:
            tags.append("시장 전체 하락")
        elif m["spy"] >= 0 and ret < 0:
            tags.append("이 자산만 하락")
    return tags or ["기타"]


def _sentence(kind: str, ret: float, m: dict) -> str:
    parts = [f"{kind}, 수익률 {ret:+.1%}"]
    if "days" in m:
        parts.append(f"{m['days']}거래일 보유")
    if m.get("mfe", 0.0) > 0.005:
        parts.append(f"보유 중 최고 {m['mfe']:+.1%}")
    if "spy" in m:
        parts.append(f"같은 기간 SPY {m['spy']:+.1%}")
    return " · ".join(parts)


def diagnose(trades: list[dict], positions: list[dict], last_date: str, initial: float, panel=None) -> dict:
    """trades: 청산된 거래(대시보드의 형식), positions: 현재 보유. 손실인 것만 정리한다."""
    closed, summary = [], {}
    for t in trades:
        if t["pnl"] >= 0:
            continue
        ret = t["exit"] / t["entry"] - 1
        m = _measure(t["symbol"], t["entry_date"], t["exit_date"], t["entry"], panel)
        tags = _tags(t["reason"], ret, m, t["exit"])
        primary = next(c for c in CAUSES if c in tags)
        kind = EXIT_KINDS.get(t["reason"], "전략 규칙에 따른 매도")
        closed.append({"symbol": t["symbol"], "exit_date": t["exit_date"], "pnl": t["pnl"], "impact": t["pnl"] / initial,
                       "primary": primary, "tags": tags, "text": _sentence(kind, ret, m)})
        s = summary.setdefault(primary, {"n": 0, "pnl": 0.0})
        s["n"] += 1
        s["pnl"] += t["pnl"]
    held = []
    for p in positions:
        if p.get("pnl") is None or p["pnl"] >= 0:
            continue
        ret = p["mark"] / p["entry"] - 1
        m = _measure(p["symbol"], p["since"], last_date, p["entry"], panel)
        tags = [x for x in _tags("", ret, m, None) if x != "기타"]
        room = f" · 손절가까지 {p['stop'] / p['mark'] - 1:+.1%}" if p.get("stop") else ""
        held.append({"symbol": p["symbol"], "pnl": p["pnl"], "tags": tags, "text": _sentence("보유 중", ret, m) + room})
    return {
        "closed": sorted(closed, key=lambda x: x["pnl"]),
        "held": sorted(held, key=lambda x: x["pnl"]),
        "summary": [{"cause": c, "n": summary[c]["n"], "pnl": summary[c]["pnl"], "hint": CAUSES[c]}
                    for c in CAUSES if c in summary],
        "total": sum(x["pnl"] for x in closed),
        "has_prices": panel is not None,
    }
