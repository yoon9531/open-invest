"""가상 계좌 대시보드: 성과와 매매 로그를 HTML 한 장으로 만든다.

외부 파일을 하나도 불러오지 않는다. 내려받아 브라우저로 열면 그대로 보인다.
자료는 계좌 저장소(Store)에서만 읽는다. 비교선(SPY)은 시작일을 100으로 환산한 값만 받는다.
"""

from __future__ import annotations

import json
from bisect import bisect_right
from datetime import datetime, timezone

from open_invest.runner.diagnosis import diagnose
from open_invest.runner.store import Store

EVENT_NAMES = {
    "warn": "낙폭 경고(보유 절반 축소, 신규 진입 차단)",
    "halt": "낙폭 정지(전량 청산)",
    "resume": "정지 해제",
    "dividend": "배당(세후)",
    "strategy_changed": "전략 버전 변경",
    "daily_loss_limit": "일일 손실 한도 초과(다음 날 신규 진입 중단)",
    "warn_end": "낙폭 경고 해제",
    "halt_end": "정지 기간 종료",
}


def _rows(store: Store, table: str) -> list[tuple]:
    return store.recent(table, 10**9)


def collect(store: Store, benchmark: dict[str, float] | None = None,
            dd_warn: float = 0.10, dd_halt: float = 0.15, panel=None, fx: dict | None = None,
            names: dict | None = None, weekly: str | None = None, about: dict | None = None,
            benchmark2: dict[str, float] | None = None) -> dict | None:
    """대시보드에 넣을 자료. 계좌가 없으면 None."""
    acct, created = store.get("account"), store.get("created")
    curve = store.equity_curve()
    if acct is None or created is None or not curve:
        return None
    initial = float(created["initial_cash"])
    marks = store.get("last_marks", {}) or {}

    peak, dds = initial, []
    for _, eq, *_ in curve:
        peak = max(peak, eq)
        dds.append(eq / peak - 1)

    def rebased(index):  # 비교 지수를 계좌 시작 금액에 맞춘다
        base = index.get(curve[0][0]) if index else None
        return [round(initial * index[d] / base, 2) if d in index else None for d, *_ in curve] if base else None

    bench, bench2 = rebased(benchmark), rebased(benchmark2)  # SPY와 둘째 비교선(QQQ)

    months, prev = [], initial
    for i, (d, eq, *_) in enumerate(curve):
        if i + 1 == len(curve) or curve[i + 1][0][:7] != d[:7]:
            months.append([d[:7], eq / prev - 1])
            prev = eq

    positions = []
    for s, p in sorted(acct["positions"].items()):
        mark = marks.get(s)
        positions.append({
            "symbol": s, "qty": p["qty"], "entry": p["entry_price"], "stop": p["stop"],
            "since": p["entry_date"][:10], "mark": mark,
            "value": mark * p["qty"] if mark else None,
            "pnl": (mark - p["entry_price"]) * p["qty"] if mark else None,
        })
    trades = [dict(zip(("symbol", "entry_date", "exit_date", "qty", "entry", "exit", "pnl", "reason"), r[1:]))
              for r in _rows(store, "trades")]
    for t in trades:
        t["entry_date"], t["exit_date"] = str(t["entry_date"])[:10], str(t["exit_date"])[:10]
    wins = [t for t in trades if t["pnl"] > 0]
    equity = curve[-1][1]
    prev_equity = curve[-2][1] if len(curve) > 1 else initial  # 첫날은 원금과 비교한다
    krw = None
    if fx and fx.get("first_rate") and fx.get("prev_rate"):
        # 환율 변동까지 반영한 원화 기준 수익률: 그날 자산에 그날 환율을 곱해 비교한다
        fx_ret, fx_day = fx["rate"] / fx["first_rate"] - 1, fx["rate"] / fx["prev_rate"] - 1
        krw = {
            "initial": initial * fx["first_rate"], "equity": equity * fx["rate"],
            "ret": (equity * fx["rate"]) / (initial * fx["first_rate"]) - 1,
            "day_ret": (equity * fx["rate"]) / (prev_equity * fx["prev_rate"]) - 1,
            "fx_ret": fx_ret, "fx_day_ret": fx_day,
        }
    losses = diagnose(trades, positions, curve[-1][0], initial, panel)
    stats = {
        "n": len(trades), "wins": len(wins), "total": sum(t["pnl"] for t in trades),
        "avg": sum(t["pnl"] for t in trades) / len(trades) if trades else 0.0,
    }
    if fx and fx.get("series") and len(fx["series"]) == len(curve):
        _add_krw(curve, fx, initial, trades, positions, losses, stats, krw)
    return {
        "krw": krw,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "strategy": store.get("strategy"),
        "first_date": created["first_date"], "last_date": curve[-1][0], "initial": initial,
        "equity": equity, "cash": acct["cash"], "exposure": curve[-1][3],
        "prev_equity": prev_equity, "day_pnl": equity - prev_equity, "day_ret": equity / prev_equity - 1,
        "ret": equity / initial - 1, "dd": dds[-1], "max_dd": min(dds),
        "bench_ret": (bench[-1] / initial - 1) if bench and bench[-1] else None,
        "bench2": bench2, "bench2_ret": (bench2[-1] / initial - 1) if bench2 and bench2[-1] else None,
        "state": acct["guard"]["state"], "warn_count": acct["guard"]["warn_count"],
        "halt_count": acct["guard"]["halt_count"], "dd_warn": dd_warn, "dd_halt": dd_halt,
        "dates": [c[0] for c in curve], "eq": [round(c[1], 2) for c in curve],
        "dds": [round(x, 5) for x in dds], "bench": bench, "months": months,
        "fx": fx,  # {"date", "rate", "series"(날짜별)}: 원화 표시에 쓰는 원/달러 환율. 없으면 달러로만 보인다
        "positions": positions,
        "about": about,  # 적용 중인 전략 설명(explain). 없으면 전략 탭을 만들지 않는다
        "weekly": weekly,  # 이번 주 주간 리포트 본문(Markdown). 없으면 탭을 만들지 않는다
        "names": names or {},  # 종목 코드 → {"name", "ko", "why"}
        "losses": losses,
        "pending": [o for batch in acct["queue"] for o in batch],
        "trades": trades,
        "trade_stats": stats,
        "orders": [dict(zip(("date", "symbol", "side", "qty", "reason", "stop"), r[1:])) for r in _rows(store, "orders")],
        "events": [{"date": r[1], "kind": EVENT_NAMES.get(r[2], r[2]), "detail": r[3]} for r in _rows(store, "events")],
    }


def _add_krw(curve: list[tuple], fx: dict, initial: float, trades: list[dict], positions: list[dict],
             losses: dict, stats: dict, krw: dict | None) -> None:
    """매매와 보유 손익을 사고판 날의 환율로 계산한 원화 값으로 붙인다.

    돈은 시작할 때 모두 달러로 바꿔 둔 것으로 본다. 그래서 환율 손익은 계좌 전체에서 생기고,
    주식으로 들고 있던 동안의 몫은 그 거래·보유에(fx_krw), 달러 현금으로 있던 동안의 몫은 현금에 돌린다.

    달러 손익에는 수수료가 이미 빠져 있으므로 '달러 손익 × 나중 환율 + 매수 금액 × 환율 변화'로 구해 비용을 유지한다.
    손실 여부와 원인 분류는 달러 기준 그대로 둔다.
    """
    series, last, dates = fx["series"], fx["rate"], [c[0] for c in curve]

    def rate(day: str) -> float:  # 그날까지의 마지막 환율. 계좌 시작 전이면 첫 환율
        return series[max(0, bisect_right(dates, day) - 1)]

    for t in trades:
        r0, r1 = rate(t["entry_date"]), rate(t["exit_date"])
        t["entry_krw"], t["exit_krw"] = t["entry"] * r0, t["exit"] * r1
        t["fx_krw"] = t["qty"] * t["entry"] * (r1 - r0)  # 보유한 동안의 환율 변동분
        t["pnl_krw"] = t["pnl"] * r1 + t["fx_krw"]
        t["ret_krw"] = t["exit_krw"] / t["entry_krw"] - 1
    for p in positions:
        r0 = rate(p["since"])
        p["entry_krw"] = p["entry"] * r0
        p["fx_krw"] = p["qty"] * p["entry"] * (last - r0)
        if p["pnl"] is not None:
            p["pnl_krw"] = p["pnl"] * last + p["fx_krw"]
    total = sum(t["pnl_krw"] for t in trades)
    stats["krw"] = {"wins": sum(t["pnl_krw"] > 0 for t in trades), "total": total, "avg": total / len(trades) if trades else 0.0}

    if krw is not None:
        # 원화 손익 = 가격 변동(그날 달러 손익 × 그날 환율) + 환율 변동(전날 자산 × 환율 변화). 뒤쪽을 주식분과 현금분으로 나눈다
        price = fx_stock = fx_cash = 0.0
        eq0, cash0, r0 = initial, initial, series[0]
        for (_, eq, cash, *_), r in zip(curve, series):
            price += (eq - eq0) * r
            fx_cash += cash0 * (r - r0)
            fx_stock += (eq0 - cash0) * (r - r0)
            eq0, cash0, r0 = eq, cash, r
        krw["split"] = {"price": price, "fx_stock": fx_stock, "fx_cash": fx_cash, "total": price + fx_stock + fx_cash}

    base = initial * (fx.get("first_rate") or series[0])
    by_trade = {(t["symbol"], t["exit_date"], t["pnl"]): t["pnl_krw"] for t in trades}
    by_cause: dict[str, float] = {}
    for x in losses["closed"]:
        x["pnl_krw"] = by_trade[(x["symbol"], x["exit_date"], x["pnl"])]
        x["impact_krw"] = x["pnl_krw"] / base
        by_cause[x["primary"]] = by_cause.get(x["primary"], 0.0) + x["pnl_krw"]
    held = {p["symbol"]: p.get("pnl_krw") for p in positions}
    for x in losses["held"]:
        x["pnl_krw"] = held[x["symbol"]]
    for x in losses["summary"]:
        x["pnl_krw"] = by_cause[x["cause"]]
    losses["total_krw"] = sum(by_cause.values())


def build(store: Store, benchmark: dict[str, float] | None = None,
          dd_warn: float = 0.10, dd_halt: float = 0.15, panel=None, fx: dict | None = None,
          names: dict | None = None, weekly: str | None = None, about: dict | None = None,
          benchmark2: dict[str, float] | None = None) -> str:
    data = collect(store, benchmark, dd_warn, dd_halt, panel, fx, names, weekly, about, benchmark2)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return TEMPLATE.replace("__DATA__", payload)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>가상 계좌 대시보드</title>
<meta name="claude:search" content="자동매매 프로그램의 가상 계좌 대시보드. 현재 금액과 금일 수익률, 원화 기준 수익률, 자산 추이와 낙폭, 보유 종목, 손실 원인 정리, 매매·주문·사건 기록, 월별 수익률을 한 화면에서 확인한다. 달러와 원화 표시를 바꿀 수 있고 밝은 화면과 어두운 화면을 모두 지원한다. 실제 주문이 아닌 가상 체결 결과다.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+KR:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
:root {
  /* 읽는 순서: 지금 얼마인가(금액·금일) → 괜찮은가(수익률·낙폭·한도) → 추이 → 들고 있는 것 → 손실 원인 → 기록.
     맨 위 요약만 면으로 띄우고, 나머지는 여백과 가는 선으로 나눈다. */
  --plane: #f5f6f8; --surface: #ffffff; --ink: #0f172a; --ink2: #475569;
  --line: #e2e8f0; --axis: #cbd5e1; --ring: #6d28d9; --select: #e2e8f0;
  --s1: #6d28d9; --s2: #64748b; --s3: #a16207; --fill1: rgba(109,40,217,0.10);
  --good: #0aac23; --warn: #b45309; --warn-ink: #ffffff; --up: #c62828; --down: #1d4ed8;
  --font: "IBM Plex Sans KR", -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", "Noto Sans KR", "Segoe UI", sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --plane: #0b1120; --surface: #131a2a; --ink: #f1f5f9; --ink2: #a3afc2;
    --line: #243044; --axis: #3b4a61; --ring: #b9a5ff; --select: #334155;
    --s1: #9273f0; --s2: #6f7c93; --s3: #b8892a; --fill1: rgba(146,115,240,0.18); --warn: #fbb315; --warn-ink: #0b0b0b;
    --up: #f26d6d; --down: #6b9cf7;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --plane: #0b1120; --surface: #131a2a; --ink: #f1f5f9; --ink2: #a3afc2;
  --line: #243044; --axis: #3b4a61; --ring: #b9a5ff; --select: #334155;
  --s1: #9273f0; --s2: #6f7c93; --s3: #b8892a; --fill1: rgba(146,115,240,0.18); --warn: #fbb315; --warn-ink: #0b0b0b;
  --up: #f26d6d; --down: #6b9cf7;
}
* { box-sizing: border-box; }
html, body { margin: 0; }
body { background: var(--plane); color: var(--ink); font: 0.9375rem/1.55 var(--font); font-variant-numeric: tabular-nums; -webkit-text-size-adjust: 100%; }
::selection { background: var(--select); }
:focus-visible { outline: 2px solid var(--ring); outline-offset: 2px; border-radius: 4px; }
main { max-width: 1120px; margin: 0 auto; padding: 20px 20px 56px; }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }

.top { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin-bottom: 16px; }
h1 { font-size: 1.125rem; font-weight: 700; margin: 0; }
.meta { color: var(--ink2); font-size: 0.8125rem; }
.cur { margin-left: auto; }
.seg { display: inline-flex; border: 1px solid var(--ink2); border-radius: 10px; padding: 2px; gap: 2px; }
.seg[hidden] { display: none; }
.seg button { font: 600 0.875rem var(--font); min-height: 44px; min-width: 76px; padding: 0 14px; border: 0; border-radius: 8px; background: transparent; color: var(--ink2); cursor: pointer; transition: background-color .15s, color .15s; }
.seg button:hover { color: var(--ink); }
.seg button[aria-pressed="true"] { background: var(--ink); color: var(--surface); }

/* 요약: 이 화면에서 유일하게 면으로 띄운 곳 */
.lead { background: var(--surface); border: 1px solid var(--line); border-radius: 14px; }
.now { padding: 20px 28px 18px; }
.now .k { color: var(--ink2); font-size: 0.9375rem; font-weight: 600; }
.now .k small { font-weight: 400; font-size: 0.8125rem; margin-left: 4px; }
.now .big { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 22px; margin: 2px 0 4px; }
.now .v { font-size: 3.5rem; font-weight: 700; line-height: 1.1; letter-spacing: -0.03em; white-space: nowrap; }
.now .r { font-size: 2rem; font-weight: 700; white-space: nowrap; }
.vb { font-family: inherit; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; text-align: left; }
.now .vb[aria-pressed="true"] { font-size: 2.75rem; }
.plothead.second { margin-top: 14px; }
.now .n { color: var(--ink); }
.now .n2 { color: var(--ink2); font-size: 0.8125rem; margin-top: 2px; }
.alert { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 10px 16px; margin-bottom: 12px; background: var(--surface); border: 1px solid var(--ink2); border-left-width: 5px; border-radius: 10px; }
.alert svg { width: 18px; height: 18px; flex: none; }
.alert p { margin: 0; flex: 1 1 240px; }
.alert .more { margin: 0; }
.gauge { position: relative; height: 8px; border-radius: 4px; background: var(--line); margin: 7px 0 5px; max-width: 220px; }
.gauge i { display: block; height: 100%; border-radius: 4px; background: var(--s1); min-width: 2px; }
.gauge.over i { background: var(--warn); }
.gauge b { position: absolute; top: -3px; width: 2px; height: 14px; background: var(--ink2); }
.tri { width: 0.42em; height: 0.36em; margin-right: 0.14em; vertical-align: 0.2em; fill: currentColor; }
.facts { display: grid; grid-template-columns: repeat(2, 1fr); border-top: 1px solid var(--line); margin: 0; overflow: hidden; border-radius: 0 0 14px 14px; }
@media (min-width: 820px) { .facts { grid-template-columns: repeat(var(--n, 4), 1fr); } }
.facts > div { padding: 10px 20px 12px; border-left: 1px solid var(--line); border-top: 1px solid var(--line); margin: -1px 0 0 -1px; }
.facts dt { color: var(--ink2); font-size: 0.8125rem; }
.facts dd { margin: 0; font-size: 1.125rem; font-weight: 600; line-height: 1.3; }
.facts .n { color: var(--ink2); font-size: 0.8125rem; font-weight: 400; margin-top: 2px; }
.up { color: var(--up); } .down { color: var(--down); }
.state { display: inline-flex; align-items: center; gap: 8px; }
.state svg { width: 14px; height: 14px; flex: none; }

/* 탭: 요약 아래를 네 구역으로 나눠 한 화면에 한 구역만 보인다 */
.tabs { display: flex; gap: 4px; margin: 14px 0 18px; border-bottom: 1px solid var(--axis); overflow-x: auto; }
.tabs button { font: 600 0.9375rem var(--font); min-height: 44px; padding: 0 16px; border: 0; border-bottom: 3px solid transparent; margin-bottom: -1px; background: transparent; color: var(--ink2); cursor: pointer; white-space: nowrap; }
.tabs button:hover { color: var(--ink); }
.tabs button[aria-selected="true"] { color: var(--ink); border-bottom-color: var(--ink); }
.panel[hidden] { display: none; }
.gap { margin-top: 32px; }
.report { max-width: 860px; }
.report p, .report li { margin: 0 0 6px; }
.report ul { margin: 0; padding-left: 20px; }
.report h3 { margin-top: 26px; font-size: 0.9375rem; }
.plothead { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px 16px; margin-bottom: 6px; }
.plothead .legend, .plothead .sublabel { margin: 0; }
.seg.small button { min-height: 32px; min-width: 0; padding: 0 12px; font-size: 0.8125rem; }
.sublabel small { font-weight: 400; margin-left: 6px; }
h2 { font-size: 1.0625rem; font-weight: 700; margin: 0 0 4px; }
h3 { font-size: 0.875rem; font-weight: 600; margin: 24px 0 6px; }
.note { color: var(--ink2); font-size: 0.875rem; margin: 0 0 12px; max-width: 72ch; }
.cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(320px, 100%), 1fr)); gap: 36px 40px; }
.cols.wide-first { grid-template-columns: minmax(0, 1.7fr) minmax(280px, 1fr); }
@media (max-width: 820px) { .cols.wide-first { grid-template-columns: minmax(0, 1fr); } }
.cols > div { min-width: 0; }

.plot { background: var(--surface); border: 1px solid var(--line); border-radius: 14px; padding: 16px 16px 10px; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 18px; color: var(--ink2); font-size: 0.8125rem; margin: 0 0 8px; padding: 0; list-style: none; }
.legend i { display: inline-block; width: 16px; height: 3px; border-radius: 2px; vertical-align: middle; margin-right: 6px; }
.chart { position: relative; }
.chart + .sublabel { margin-top: 14px; }
.sublabel { color: var(--ink2); font-size: 0.8125rem; font-weight: 600; margin: 0 0 2px; }
svg.c { display: block; width: 100%; overflow: visible; touch-action: pan-y; }
svg.c text { fill: var(--ink2); font: 12px var(--font); }
svg.c text.end { fill: var(--ink); font-weight: 600; }
.tip { position: absolute; top: 0; pointer-events: none; background: var(--surface); color: var(--ink); border: 1px solid var(--axis); border-radius: 8px;
  padding: 6px 10px; font-size: 0.8125rem; box-shadow: 0 6px 18px -6px rgba(15,23,42,.35); white-space: nowrap; display: none; z-index: 2; }
.tip i { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
details { margin-top: 8px; color: var(--ink2); font-size: 0.875rem; }
summary { cursor: pointer; min-height: 44px; display: flex; align-items: center; gap: 8px; width: fit-content; list-style: none; }
summary::-webkit-details-marker { display: none; }
summary::before { content: ''; width: 0; height: 0; border: 5px solid transparent; border-left: 7px solid currentColor; border-right: 0; }
details[open] summary::before { transform: rotate(90deg); }
summary:hover { color: var(--ink); }

.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 0.875rem; }
th, td { padding: 9px 12px; text-align: right; white-space: nowrap; border-bottom: 1px solid var(--line); }
th { color: var(--ink2); font-weight: 500; font-size: 0.8125rem; border-bottom-color: var(--axis); }
th.t, td.t { text-align: left; }
th:first-child, td:first-child { padding-left: 0; } th:last-child, td:last-child { padding-right: 0; }
td.wrap { white-space: normal; min-width: 240px; }
td b { font-weight: 600; }
.sn { color: var(--ink2); font-size: 0.8125rem; margin-left: 2px; }
.xb { font: inherit; color: inherit; background: none; border: 0; padding: 6px 0; margin: -6px 0; cursor: pointer; display: inline-flex; align-items: center; gap: 8px; min-height: 32px; text-align: left; }
.xb svg { width: 10px; height: 10px; flex: none; color: var(--ink2); transition: transform .15s; }
.xb[aria-expanded="true"] svg { transform: rotate(90deg); }
.xb:hover svg { color: var(--ink); }
tr.xd > td { text-align: left; white-space: normal; padding: 4px 0 14px 18px; }
.kv { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px 20px; margin: 0; }
.kv dt { color: var(--ink2); font-size: 0.75rem; }
.kv dd { margin: 0; }
tr.xd .note { margin: 0; }
.more { font: 600 0.8125rem var(--font); min-height: 36px; padding: 0 14px; margin-top: 10px; border: 1px solid var(--ink2); border-radius: 8px; background: transparent; color: var(--ink); cursor: pointer; }
.more:hover { background: var(--line); }
details h3 { margin-top: 12px; }
svg.c text.val { fill: var(--ink); font-size: 11px; }
.empty { color: var(--ink2); padding: 10px 0; border-top: 1px solid var(--line); }
.tag { display: inline-block; border: 1px solid var(--ink2); border-radius: 6px; padding: 0 7px; margin: 1px 4px 1px 0; font-size: 0.8125rem; color: var(--ink); }

footer { margin-top: 48px; padding-top: 16px; border-top: 1px solid var(--line); color: var(--ink2); font-size: 0.8125rem; max-width: 80ch; }
footer p { margin: 0 0 4px; }

@media (max-width: 640px) {
  main { padding: 16px 16px 40px; }
  .cur { margin-left: 0; }
  .now { padding: 16px 16px 14px; }
  .now .v { font-size: 2.5rem; }
  .now .r { font-size: 1.5rem; }
  .now .vb[aria-pressed="true"] { font-size: 1.9rem; }
  .more, .xb { min-height: 44px; }
  .tabs button { padding: 0 12px; }
  .seg.small button { min-height: 44px; }
  .facts { grid-template-columns: 1fr 1fr; }
  .facts > div { padding: 8px 16px 10px; }
  .plot { padding: 12px 10px 8px; }
}
@media (max-width: 360px) { .now .v { font-size: 2.125rem; } .now .r { font-size: 1.25rem; } .now .vb[aria-pressed="true"] { font-size: 1.6rem; } }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
</style>
</head>
<body>
<main id="app"></main>
<script id="data" type="application/json">__DATA__</script>
<script>
(function () {
  var D = JSON.parse(document.getElementById('data').textContent), app = document.getElementById('app');
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  if (!D) { app.innerHTML = '<h1>가상 계좌 대시보드</h1><p class="note">계좌가 아직 없습니다. 구동 프로그램을 먼저 실행하세요.</p>'; return; }
  // 고른 것(통화, 기간, 막대 단위, 금액 표기)은 이 브라우저에 기억해 둔다
  function recall(key, allowed, dflt) { try { var v = localStorage.getItem('oi-' + key); return allowed.indexOf(v) >= 0 ? v : dflt; } catch (e) { return dflt; } }
  function remember(key, v) { try { localStorage.setItem('oi-' + key, v); } catch (e) {} }
  var CUR = D.fx ? recall('currency', ['KRW', 'USD'], 'KRW') : 'USD';  // 환율이 있으면 원화가 기본

  // ---- 숫자 표기 ----
  // 원화는 만원 단위로 줄여 적는다: 100만 이상은 만원까지, 그 아래는 소수 한 자리, 1만 미만은 원
  function man(w) {
    var a = Math.abs(w);
    if (a >= 1e6) return Math.round(a / 1e4).toLocaleString('en-US') + '만원';
    if (a >= 1e4) return (a / 1e4).toFixed(1) + '만원';
    return Math.round(a).toLocaleString('en-US') + '원';
  }
  function won(x) { return x == null ? '–' : (x < 0 ? '−' : '') + man(x); }
  function signedWon(x) { return x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + man(x); }
  function money(x) {  // 달러 값을 표시 통화로. 원화는 마지막 환율을 곱한다
    if (x == null) return '–';
    if (CUR === 'KRW') return won(Number(x) * D.fx.rate);
    return (x < 0 ? '−' : '') + '$' + Math.abs(Number(x)).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function signed(x) { return x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + money(Math.abs(x)); }
  function pct(x, d) {  // 반올림한 뒤에 부호를 정한다. 0으로 보이는 값에 −가 붙지 않게
    if (x == null) return '–';
    d = d == null ? 2 : d; var v = +(x * 100).toFixed(d);
    return (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(d) + '%';
  }
  function pp(x) { return x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + Math.abs(x * 100).toFixed(2) + '%p'; }
  function axisPct(t) { var v = t * 100; return (Math.abs(v - Math.round(v)) > 1e-6 ? v.toFixed(1) : v.toFixed(0)) + '%'; }
  // 빨강(오름)·파랑(내림)은 손익 숫자에만 쓴다
  function cls(x) { return x > 5e-5 ? 'up' : x < -5e-5 ? 'down' : ''; }  // 0.00%로 보이는 값에는 색을 입히지 않는다
  function col(x, s) { return '<span class="' + cls(x) + '">' + s + '</span>'; }
  // 원화로 볼 때 매매·보유 손익과 매수가·매도가는 사고판 날의 환율로 계산한 값(_krw)을 쓴다
  var FXS = D.fx && D.fx.series;
  function krwMode() { return CUR === 'KRW' && D.krw && FXS; }
  function pnlCell(o) { var k = krwMode() && o.pnl_krw != null, v = k ? o.pnl_krw : o.pnl; return col(v, k ? signedWon(v) : signed(v)); }
  function price(o, key) { return krwMode() && o[key + '_krw'] != null ? won(o[key + '_krw']) : money(o[key]); }
  function fxCell(o) { return o.fx_krw == null ? '–' : col(o.fx_krw, signedWon(o.fx_krw)); }
  var REASON = { stop: '손절', risk_halt: '낙폭 정지', risk_warn_halve: '낙폭 경고 축소' };
  function reason(r) { return REASON[r] || '전략 규칙'; }
  function side(s) { var k = String(s).toLowerCase(); return k === 'buy' ? '매수' : k === 'sell' ? '매도' : esc(s); }
  // 종목은 한 줄: 코드 + 짧은 한글 이름. 정식 이름과 담는 이유는 행을 펼치면 나온다
  function info(s) { var x = D.names && D.names[s]; return !x ? {} : typeof x === 'string' ? { name: x } : x; }
  function sym(s) { var x = info(s), n = x.short || x.ko || ''; return '<b>' + esc(s) + '</b>' + (n ? ' <span class="sn">' + esc(n) + '</span>' : ''); }
  function about(s) { var x = info(s); return [['정식 이름', esc(x.name)], ['무엇인가', esc(x.ko)], ['왜 담는가', esc(x.why)]].filter(function (p) { return p[1]; }); }
  function kv(pairs) { return '<dl class="kv">' + pairs.map(function (p) { return '<div><dt>' + p[0] + '</dt><dd>' + p[1] + '</dd></div>'; }).join('') + '</dl>'; }

  // ---- 표 ----
  // head: [이름, 글자 열 여부(2면 줄바꿈 허용)]. 숫자는 오른쪽, 글자는 왼쪽.
  // rows: 칸 배열, 또는 {c: 칸 배열, d: 펼쳤을 때 보일 상세}. limit을 주면 그만큼만 보이고 나머지는 '더 보기'로 연다
  var XID = 0;
  function table(caption, head, rows, empty, limit) {
    if (!rows.length) return '<div class="empty">' + empty + '</div>';
    var body = rows.map(function (r, n) {
      var cells = r.c || r, extra = limit && n >= limit ? ' data-extra hidden' : '', id = 'x' + (++XID);
      var tr = '<tr' + extra + '>' + cells.map(function (c, i) {
        var k = head[i][1];
        if (i === 0 && r.d) c = '<button type="button" class="xb" aria-expanded="false" aria-controls="' + id + '"><svg viewBox="0 0 10 10" aria-hidden="true"><path d="M3 1l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg><span>' + c + '</span></button>';
        return '<td' + (k ? ' class="t' + (k === 2 ? ' wrap' : '') + '"' : '') + '>' + c + '</td>'; }).join('') + '</tr>';
      return tr + (r.d ? '<tr class="xd" id="' + id + '" hidden><td colspan="' + head.length + '">' + r.d + '</td></tr>' : '');
    }).join('');
    var more = limit && rows.length > limit ? '<button type="button" class="more" data-more>더 보기 (' + (rows.length - limit) + '건)</button>' : '';
    return '<div class="scroll" tabindex="0" role="region" aria-label="' + caption + '"><table><caption class="sr">' + caption + '</caption><thead><tr>' +
      head.map(function (x) { return '<th scope="col"' + (x[1] ? ' class="t"' : '') + '>' + x[0] + '</th>'; }).join('') + '</tr></thead><tbody>' + body + '</tbody></table></div>' + more;
  }
  var TRI_UP = '<svg class="tri" viewBox="0 0 12 10" aria-hidden="true"><path d="M6 0l6 10H0z"/></svg>';
  var TRI_DN = '<svg class="tri" viewBox="0 0 12 10" aria-hidden="true"><path d="M6 10L0 0h12z"/></svg>';
  var ICON = {
    normal: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="8" fill="var(--good)"/><path d="M4.5 8.2l2.3 2.3 4.7-5" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    warn: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1l7.5 13.5h-15z" fill="var(--warn)"/><path d="M8 6v4" stroke="var(--warn-ink)" stroke-width="1.8" stroke-linecap="round"/><circle cx="8" cy="12.2" r="1" fill="var(--warn-ink)"/></svg>',
    halt: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect width="16" height="16" rx="3" fill="var(--ink)"/><path d="M5 5l6 6M11 5l-6 6" stroke="var(--surface)" stroke-width="1.8" stroke-linecap="round"/></svg>'
  };
  var STATE = { normal: '정상', warn: '경고(신규 진입 차단)', halt: '정지(사람이 풀어야 재개)' };

  // ---- 표시 통화에 따른 날짜별 값 ----
  function seriesIn(vals) {  // 달러 값 배열을 표시 통화의 '달러 환산값'으로: 원화일 때 그날 환율 ÷ 마지막 환율을 곱한다
    if (!krwMode()) return vals;
    return vals.map(function (v, i) { return v == null ? null : v * FXS[i] / D.fx.rate; });
  }
  function shown() {
    var K = krwMode(), EQ = seriesIn(D.eq), initial = K ? D.initial * FXS[0] / D.fx.rate : D.initial;  // 첫날 자산과 같은 환율로 맞춘다
    return { K: K, EQ: EQ, BEN: D.bench ? seriesIn(D.bench) : null, BEN2: D.bench2 ? seriesIn(D.bench2) : null, initial: initial };
  }
  function monthly(EQ, initial) {  // [['25.06', 수익률], …] 달의 마지막 거래일 자산끼리 비교
    var out = [], prev = initial;
    D.dates.forEach(function (d, i) {
      if (i + 1 === D.dates.length || D.dates[i + 1].slice(0, 7) !== d.slice(0, 7)) { out.push([d.slice(2, 7).replace('-', '.'), EQ[i] / prev - 1]); prev = EQ[i]; }
    });
    return out;
  }
  var TABS = [['overview', '개요'], ['risk', '손실·위험'], ['trades', '매매'], ['records', '기록']];
  if (D.about) TABS.push(['strategy', '전략']);
  if (D.weekly) TABS.push(['weekly', '주간 리포트']);
  var TAB = 'overview', RANGE = +recall('range', ['21', '63', '252', '0'], '63');
  // BAR: 아래 막대의 단위(월별·하루), UNIT: 하루 막대를 수익률로 볼지 손익 금액으로 볼지, EXACT: 큰 숫자를 원 단위까지
  var BAR = recall('bar', ['month', 'day'], 'month'), UNIT = recall('unit', ['pct', 'amt'], 'pct'), EXACT = recall('exact', ['1', '0'], '0') === '1';
  (function () { var hsh = (location.hash || '').slice(1); if (TABS.some(function (t) { return t[0] === hsh; })) TAB = hsh; })();
  var RANGES = [[21, '1개월'], [63, '3개월'], [252, '1년'], [0, '전체']];
  // 주간 리포트의 한 줄 결론. '주의'나 '조치 필요'면 맨 위에 알린다
  var VERDICT = D.weekly ? ((D.weekly.match(/## 한 줄 결론\n([^\n]+)/) || [])[1] || '') : '';
  var VLEVEL = /^조치 필요/.test(VERDICT) ? 'halt' : /^주의/.test(VERDICT) ? 'warn' : '';

  function render() {
    var h = '', S = shown(), K = S.K ? D.krw : null, EQ = S.EQ, BEN = S.BEN, initial = S.initial, n = D.dates.length;
    var prevEq = n > 1 ? EQ[n - 2] : initial;
    var dayPnl = EQ[n - 1] - prevEq, dayRet = K ? K.day_ret : D.day_ret, totRet = K ? K.ret : D.ret;
    var inCur = function (r) { return r == null ? null : K ? (1 + r) * (1 + K.fx_ret) - 1 : r; }, spyRet = inCur(D.bench_ret), qqqRet = inCur(D.bench2_ret);
    var basis = K ? '원화 기준' : '달러 기준';

    h += '<div class="top"><h1>가상 계좌 대시보드</h1><span class="meta">전략 ' + esc(D.strategy.name) + ' v' + esc(D.strategy.version) +
      ' · ' + D.first_date + ' 시작 · 실제 주문 없음</span>' +
      (D.fx ? '<span class="cur seg" role="group" aria-label="표시 통화"><button type="button" data-cur="KRW" aria-pressed="' + (CUR === 'KRW') + '">원화 ₩</button>' +
        '<button type="button" data-cur="USD" aria-pressed="' + (CUR === 'USD') + '">달러 $</button></span>' : '') + '</div>';

    if (VLEVEL) h += '<div class="alert" role="status">' + ICON[VLEVEL] + '<p><b>이번 주 리포트: ' + esc(VERDICT.split(' — ')[0]) + '</b> ' +
      esc(VERDICT.split(' — ').slice(1).join(' — ')) + '</p><button type="button" class="more" data-tab="weekly">리포트 보기</button></div>';

    // 요약: 큰 숫자는 현재 금액과 누적 수익률 하나뿐
    var word = totRet > 0 ? '상승 ' : totRet < 0 ? '하락 ' : '';
    h += '<div class="lead"><div class="now"><div class="k">현재 금액 <small>' + D.last_date + ' 마감 · ' + basis + (CUR === 'KRW' ? ' · 금액을 누르면 원 단위까지' : '') + '</small></div>' +
      '<div class="big">' + (CUR === 'KRW' ? '<button type="button" class="v vb" data-exact aria-pressed="' + EXACT + '" title="' + (EXACT ? '만원 단위로 보기' : '정확한 금액 보기') + '">' +
        (EXACT ? Math.round(D.equity * D.fx.rate).toLocaleString('en-US') + '원' : money(D.equity)) + '</button>' : '<span class="v">' + money(D.equity) + '</span>') + '<span class="r ' + cls(totRet) + '">' + (totRet > 0 ? TRI_UP : totRet < 0 ? TRI_DN : '') +
      '<span class="sr">누적 ' + word + '</span>' + Math.abs(totRet * 100).toFixed(2) + '%</span></div>' +
      '<div class="n">금일 ' + col(dayRet, pct(dayRet)) + ' (' + col(dayPnl, signed(dayPnl)) + ') · 원금 ' + money(initial) + '</div>' +
      (D.krw ? '<div class="n2">' + (K ? '달러 기준 누적 ' + pct(D.ret) : '원화 기준 누적 ' + pct(D.krw.ret)) + ' · 환율 효과 ' + pct(D.krw.fx_ret) + '</div>' : '') + '</div>';

    var facts = [];
    if (spyRet != null) facts.push(fact('SPY 대비', col(totRet - spyRet, pp(totRet - spyRet)), '', '계좌 ' + pct(totRet) + ' · SPY ' + pct(spyRet)));
    if (spyRet != null && qqqRet != null) facts[0] = facts[0].replace('</div></dd>', '<br>QQQ 대비 ' + col(totRet - qqqRet, pp(totRet - qqqRet)) + ' · QQQ ' + pct(qqqRet) + '</div></dd>');
    var used = Math.min(1, -D.dd / D.dd_halt), left = Math.max(0, D.dd_halt + D.dd);
    facts.push(fact('정지선까지 남은 낙폭', (left * 100).toFixed(2) + '%p',
      '<div class="gauge' + (-D.dd >= D.dd_warn ? ' over' : '') + '" role="img" aria-label="현재 낙폭 ' + (-D.dd * 100).toFixed(2) + '%, 경고선 ' + (D.dd_warn * 100) + '%, 정지선 ' + (D.dd_halt * 100) + '%">' +
      '<i style="width:' + (used * 100).toFixed(1) + '%"></i><b style="left:' + (D.dd_warn / D.dd_halt * 100).toFixed(1) + '%"></b></div>',
      '현재 ' + pct(D.dd) + ' · 경고 −' + (D.dd_warn * 100) + '% · 정지 −' + (D.dd_halt * 100) + '%'));
    facts.push(fact('주식 비중', (D.exposure * 100).toFixed(0) + '%',
      '<div class="gauge" role="img" aria-label="주식 ' + (D.exposure * 100).toFixed(0) + '%, 현금 ' + ((1 - D.exposure) * 100).toFixed(0) + '%"><i style="width:' + (D.exposure * 100).toFixed(1) + '%"></i></div>',
      '달러 현금 ' + money(D.cash)));
    facts.push(fact('한도 상태', '<span class="state">' + (ICON[D.state] || '') + (STATE[D.state] || esc(D.state)) + '</span>', '', '경고 ' + D.warn_count + '회 · 정지 ' + D.halt_count + '회'));
    h += '<dl class="facts" style="--n:' + facts.length + '">' + facts.join('') + '</dl></div>';
    function fact(k, v, mid, nn) { return '<div><dt>' + k + '</dt><dd>' + v + mid + '<div class="n">' + nn + '</div></dd></div>'; }

    h += '<div class="tabs" role="tablist" aria-label="대시보드 구역">' + TABS.map(function (t) {
      return '<button type="button" role="tab" id="tab-' + t[0] + '" data-tab="' + t[0] + '" aria-controls="panel-' + t[0] + '" aria-selected="' + (TAB === t[0]) + '" tabindex="' + (TAB === t[0] ? 0 : -1) + '">' + t[1] + '</button>'; }).join('') + '</div>';
    function panel(id, body) { return '<div class="panel" role="tabpanel" id="panel-' + id + '" aria-labelledby="tab-' + id + '"' + (TAB === id ? '' : ' hidden') + '>' + body + '</div>'; }
    var rangeBtns = '<span class="seg small" role="group" aria-label="차트 기간">' + RANGES.map(function (r) {
      return '<button type="button" data-range="' + r[0] + '" aria-pressed="' + (RANGE === r[0]) + '">' + r[1] + '</button>'; }).join('') + '</span>';
    var SP = K && D.krw.split;  // 원화 손익을 가격 변동과 환율 변동(주식분, 달러 현금분)으로 나눈 값

    // ---- 개요: 수익률 비교선과 월별 수익률, 옆에 지금 들고 있는 것 ----
    var mo = monthly(EQ, initial);
    var b = '<div class="cols wide-first"><div><div class="plot"><div class="plothead"><p class="sublabel">누적 수익률 <small>고른 기간의 시작을 0%로 맞춤 · ' + basis + '</small></p>' + rangeBtns + '</div>' +
      '<div class="chart" id="c1"></div>' +
      '<div class="plothead second"><p class="sublabel" id="c3t"></p><span class="seg small" role="group" aria-label="막대 단위">' +
      [['month', '월별'], ['day', '하루']].map(function (x) { return '<button type="button" data-bar="' + x[0] + '" aria-pressed="' + (BAR === x[0]) + '">' + x[1] + '</button>'; }).join('') +
      '</span><span class="seg small" id="c3u" role="group" aria-label="하루 막대에 보일 값">' +
      [['pct', '수익률'], ['amt', '손익 금액']].map(function (x) { return '<button type="button" data-unit="' + x[0] + '" aria-pressed="' + (UNIT === x[0]) + '">' + x[1] + '</button>'; }).join('') +
      '</span></div><div class="chart" id="c3"></div></div>' +
      '<details><summary>표로 보기</summary><h3>최근 20거래일</h3>' + table('최근 20거래일 자산과 하루 손익',
        [['날짜', 1], ['자산'], ['하루 손익'], ['하루 수익률'], ['낙폭']],
        D.dates.map(function (d, i) { var p = i ? EQ[i - 1] : initial, ch = EQ[i] - p;
          return [d, money(EQ[i]), col(ch, signed(ch)), col(ch, pct(ch / p)), pct(D.dds[i])]; }).slice(-20).reverse(), '') +
        '<h3>월별 수익률</h3>' + table('월별 수익률', [['달', 1], ['수익률']], mo.slice().reverse().map(function (m) { return [m[0], col(m[1], pct(m[1]))]; }), '', 12) + '</details></div>';
    var holds = D.positions.map(function (p) {
      var k = K && p.pnl_krw != null, r = p.mark ? (k ? p.pnl_krw / (p.entry_krw * p.qty) : p.mark / p.entry - 1) : null;
      return { c: [sym(p.symbol), money(p.value), pnlCell(p), col(r, pct(r))],
        d: kv([['수량', p.qty + '주'], ['평균 단가', price(p, 'entry')], ['현재가', money(p.mark)], ['손절가', p.stop ? money(p.stop) : '–'], ['매수일', p.since]]
          .concat(k ? [['그중 환율 손익', fxCell(p)]] : [], about(p.symbol))) };
    });
    holds.push({ c: ['<b>달러 현금</b>', money(D.cash), SP ? col(SP.fx_cash, signedWon(SP.fx_cash)) : '–', '–'],
      d: '<p class="note">주식을 사지 않고 달러로 들고 있는 돈입니다.' + (SP ? ' 손익은 현금으로 있던 동안의 환율 변동분입니다.' : '') + '</p>' });
    b += '<div><h2>보유</h2>' + table('현재 보유', [['종목', 1], ['평가액'], ['평가 손익'], ['수익률']], holds, '') +
      (D.positions.length ? '' : '<p class="note">보유 종목이 없습니다. 다음 점검일에 조건이 맞으면 매수 주문이 나갑니다.</p>') +
      '<h3>다음 거래일 주문</h3>' + table('다음 거래일 주문', [['종목', 1], ['방향', 1], ['수량'], ['사유', 1]],
        D.pending.map(function (o) { return [sym(o.symbol), side(o.side), o.qty, reason(o.reason)]; }), '대기 중인 주문이 없습니다.') +
      (SP ? '<h3>원화 손익 나눠 보기</h3>' + table('원화 손익 나눠 보기', [['구분', 1], ['금액']], [
        ['가격 변동', col(SP.price, signedWon(SP.price))], ['환율 변동 · 주식 보유분', col(SP.fx_stock, signedWon(SP.fx_stock))],
        ['환율 변동 · 달러 현금', col(SP.fx_cash, signedWon(SP.fx_cash))], ['<b>합계</b>', '<b>' + col(SP.total, signedWon(SP.total)) + '</b>']], '') : '') + '</div></div>';
    h += panel('overview', b);

    // ---- 손실·위험 ----
    var Ls = D.losses, tags = function (a) { return a.map(function (x) { return '<span class="tag">' + esc(x) + '</span>'; }).join(''); };
    b = '<div class="plot"><div class="plothead"><p class="sublabel">고점 대비 낙폭</p>' + rangeBtns + '</div><div class="chart" id="c2"></div></div><h2 class="gap">손실 원인</h2>';
    if (!Ls.closed.length && !Ls.held.length) b += '<div class="empty">손실로 끝난 거래도, 평가 손실 중인 보유도 없습니다.</div>';
    else {
      b += '<p class="note">손실로 끝난 거래 ' + Ls.closed.length + '건, 합계 ' + pnlCell({ pnl: Ls.total, pnl_krw: Ls.total_krw }) + '. ' +
        (K ? '손실 여부는 달러 손익으로 가리고, 금액은 사고판 날 환율로 계산한 원화입니다. ' : '') + '원인은 가격 자료로 잰 사실에 따라 자동으로 붙입니다' +
        (Ls.has_prices ? '' : '(시세가 없어 청산 방식만 표시)') + '. 새 규칙의 후보일 뿐이며, 규칙으로 넣으려면 검증 기준을 통과해야 합니다.</p>';
      if (Ls.summary.length) b += '<h3>원인별 합계</h3>' + table('손실 원인별 합계', [['대표 원인', 1], ['건수'], ['손익']], Ls.summary.map(function (x) {
        return { c: ['<b>' + esc(x.cause) + '</b>', x.n, pnlCell(x)], d: '<p class="note">' + esc(x.hint) + '</p>' }; }), '');
      if (Ls.closed.length) b += '<h3>손실 거래</h3>' + table('손실로 끝난 거래', [['종목', 1], ['매도일', 1], ['손익'], ['원인', 1]], Ls.closed.map(function (x) {
        return { c: [sym(x.symbol), x.exit_date, pnlCell(x), tags(x.tags)],
          d: kv([['원금 대비', pct(K && x.impact_krw != null ? x.impact_krw : x.impact)], ['경위', esc(x.text)]]) }; }), '', 10);
      if (Ls.held.length) b += '<h3>평가 손실 중인 보유</h3>' + table('평가 손실 중인 보유', [['종목', 1], ['평가 손익'], ['원인', 1]], Ls.held.map(function (x) {
        return { c: [sym(x.symbol), pnlCell(x), tags(x.tags) || '–'], d: kv([['경위', esc(x.text)]]) }; }), '');
    }
    h += panel('risk', b);

    // ---- 매매 ----
    var ts = D.trade_stats, tk = K && ts.krw, tw = tk ? ts.krw : ts, sg = tk ? signedWon : signed;
    b = '<h2>매매 로그</h2><p class="note">' +
      (ts.n ? '청산된 거래 ' + ts.n + '건 · 이익 ' + tw.wins + '건(' + (tw.wins / ts.n * 100).toFixed(0) + '%) · 손익 합계 ' + col(tw.total, sg(tw.total)) +
        ' · 건당 평균 ' + col(tw.avg, sg(tw.avg)) + '. 줄을 누르면 상세가 펼쳐집니다.' : '매수해서 매도까지 끝난 거래가 여기에 쌓입니다.') + '</p>' +
      table('청산된 거래', [['종목', 1], ['매도일', 1], ['손익'], ['수익률']],
        D.trades.slice().reverse().map(function (t) {
          var k = K && t.ret_krw != null, r = k ? t.ret_krw : t.exit / t.entry - 1;
          return { c: [sym(t.symbol), t.exit_date, pnlCell(t), col(r, pct(r))],
            d: kv([['매수일', t.entry_date], ['수량', t.qty + '주'], ['매수가', price(t, 'entry')], ['매도가', price(t, 'exit')], ['사유', reason(t.reason)]]
              .concat(k ? [['그중 환율 손익', fxCell(t)]] : [], about(t.symbol))) }; }), '아직 청산된 거래가 없습니다.', 10) +
      '<h2 class="gap">주문 기록</h2><p class="note">판단한 날 기준. 체결은 다음 거래일 시가입니다.</p>' +
      table('주문 기록', [['판단일', 1], ['종목', 1], ['방향', 1], ['수량'], ['사유', 1]],
        D.orders.slice().reverse().map(function (o) { return [o.date, sym(o.symbol), side(o.side), o.qty, reason(o.reason)]; }), '주문이 아직 없습니다.', 10);
    h += panel('trades', b);

    // ---- 기록 ----
    b = '<h2>사건 기록</h2><p class="note">한도 경고와 정지, 배당, 전략 버전 변경.</p>' + table('사건 기록', [['날짜', 1], ['사건', 2], ['내용', 1]],
        D.events.slice().reverse().map(function (e) { return [e.date, esc(e.kind), esc(e.detail)]; }), '사건이 없습니다.', 10);
    h += panel('records', b);

    // ---- 전략: 지금 적용 중인 규칙을 글로 ----
    if (D.about) {
      var A = D.about, held = {}; D.positions.forEach(function (p) { held[p.symbol] = 1; });
      b = '<div class="report"><h2>' + esc(D.strategy.name) + ' v' + esc(D.strategy.version) + '</h2><p>' + esc(A.summary) + '</p>';
      if (A.signals && A.signals.length) {
        b += '<h3>지금 조건</h3><p class="note">' + D.last_date + ' 종가 기준. ' + (A.next ? (A.next.days ? '다음 점검까지 ' + A.next.days + '거래일 남았습니다.' : '오늘이 점검일입니다. 주문은 다음 거래일 시가에 체결됩니다.') +
          ' 점검일이 아닌 날에는 조건이 바뀌어도 사고팔지 않습니다.' : '') + '</p>' +
          table('종목별 지금 조건', [['종목', 1], [(A.ma || 200) + '일 평균 대비'], ['조건', 1], ['보유', 1]], A.signals.map(function (x) {
            return { c: [sym(x.symbol), pct(x.gap), x.on ? '평균 위 · 담는 조건 충족' : '평균 아래 · 담지 않음', held[x.symbol] ? '보유 중' : '–'], d: kv(about(x.symbol)) }; }), '');
      }
      A.sections.forEach(function (sec) { b += '<h3>' + esc(sec.title) + '</h3><ul>' + sec.items.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>'; });
      if (A.validation) {  // 과거 검증 결과. 금액 없이 비율만
        var V = A.validation, plain = function (x, d) { return x == null ? '–' : (x * 100).toFixed(d == null ? 1 : d) + '%'; }, vr = [];
        (V.periods || []).forEach(function (q) {
          [['전략', q.strategy], ['SPY 보유', q.spy], ['QQQ 보유', q.qqq]].forEach(function (w) { if (w[1]) vr.push([esc(q.label) + ' · ' + w[0], plain(w[1].cagr), plain(w[1].mdd), w[1].calmar == null ? '–' : w[1].calmar.toFixed(2)]); });
        });
        b += '<h3>과거 검증 결과</h3><p class="note">' + esc(V.method || '') + ' ' + (V.periods || []).map(function (q) { return esc(q.label) + ': ' + esc(q.range); }).join(', ') + '.</p>' +
          table('과거 검증 결과', [['구간', 1], ['연수익률'], ['최대 낙폭'], ['수익 ÷ 낙폭']], vr, '');
        var li = [];
        if (V.final) li.push('설정을 정한 뒤 한 번만 열어 본 기간(' + esc(V.final.range) + '): 전략 ' + pct(V.final.strategy.total, 1) + ', 최대 낙폭 ' + plain(V.final.strategy.mdd) + (V.final.spy ? '. 같은 기간 SPY ' + pct(V.final.spy.total, 1) : '') + (V.final.qqq ? ', QQQ ' + pct(V.final.qqq.total, 1) + '(최대 낙폭 ' + plain(V.final.qqq.mdd) + ')' : '') + '.');
        (V.notes || []).forEach(function (x) { li.push(esc(x)); });
        li.push('수익 ÷ 낙폭은 연수익률을 최대 낙폭으로 나눈 값(칼마 지수)이다. 클수록 같은 낙폭에서 더 벌었다는 뜻이다.');
        li.push('과거 자료로 계산한 값이며 앞으로의 수익을 보장하지 않는다. 출처: ' + esc(V.source || '') + ' (' + esc(V.date || '') + ').');
        b += '<ul>' + li.map(function (x) { return '<li>' + x + '</li>'; }).join('') + '</ul>';
      }
      var syms = Object.keys(D.names || {}).filter(function (s) { return info(s).why; });
      if (syms.length) b += '<h3>종목별로 담는 이유</h3>' + table('담는 종목과 이유', [['종목', 1], ['왜 담는가', 2]], syms.map(function (s) { var x = info(s);
        return { c: [sym(s), esc(x.why)], d: kv([['정식 이름', esc(x.name)], ['무엇인가', esc(x.ko)]]) }; }), '');
      h += panel('strategy', b + '</div>');
    }
    if (D.weekly) h += panel('weekly', '<div class="report">' + md(D.weekly) + '</div>');

    h += '<footer><p>만든 시각 ' + D.generated + ' · 마지막 처리일 ' + D.last_date + ' · 가상 체결 결과이며 실제 계좌가 아닙니다. 배당은 근사로 반영합니다.</p>' +
      (D.fx ? '<p>원화 금액은 만원 단위로 줄여 적습니다. 원화로 볼 때 수익률과 비교선은 그날 환율로, 매매 손익과 보유 평가 손익은 사고판 날의 환율로 계산합니다. 돈은 시작할 때 모두 달러로 바꿔 둔 것으로 보며(환전 수수료 제외), 현재가·평가액·현금은 ' +
        D.fx.date + ' 환율(1달러 = ' + D.fx.rate.toLocaleString('en-US', { maximumFractionDigits: 2 }) + '원)을 곱한 값입니다.</p>' : '') + '</footer>';
    app.innerHTML = h;
    draw();
  }

  // 주간 리포트 본문(제목, 표, 목록, 문단만 쓰는 Markdown)을 화면 요소로 옮긴다. 부호가 붙은 수익률에는 손익 색을 입힌다
  function tint(s) { return s.replace(/([+\-−])(\d+(?:\.\d+)?)%/g, function (m, sign, num) { return +num === 0 ? m : '<span class="' + (sign === '+' ? 'up' : 'down') + '">' + m + '</span>'; }); }
  function md(text) {
    var out = '', lines = text.split('\n'), i = 0, cells = function (l) { return l.replace(/^\||\|$/g, '').split('|').map(function (c) { return tint(esc(c.trim())); }); };
    while (i < lines.length) {
      var l = lines[i];
      if (/^# /.test(l)) { out += '<h2>' + esc(l.slice(2)) + '</h2>'; i++; }
      else if (/^## /.test(l)) { out += '<h3>' + esc(l.slice(3)) + '</h3>'; i++; }
      else if (/^\|/.test(l)) {
        var head = cells(l), rows = []; i += 2;  // 둘째 줄은 구분선
        while (i < lines.length && /^\|/.test(lines[i])) rows.push(cells(lines[i++]));
        out += table(head.filter(Boolean).join(', ') || '표', head.map(function (x, j) { return [x || '<span class="sr">항목</span>', j ? 0 : 1]; }), rows, '');
      }
      else if (/^- /.test(l)) { out += '<ul>'; while (i < lines.length && /^- /.test(lines[i])) out += '<li>' + tint(esc(lines[i++].slice(2))) + '</li>'; out += '</ul>'; }
      else { if (l.trim()) out += '<p>' + tint(esc(l)) + '</p>'; i++; }
    }
    return out;
  }

  // ---- 차트: 실제 픽셀 폭으로 그려 좁은 화면에서도 글자 크기가 유지된다 ----
  function ticks(lo, hi, n) {
    var span = hi - lo || 1, step = Math.pow(10, Math.floor(Math.log10(span / n))), e = span / n / step;
    step *= e >= 5 ? 10 : e >= 2 ? 5 : e >= 1 ? 2 : 1;
    var out = [], t = Math.ceil(lo / step - 1e-9) * step;
    for (; t <= hi + step * 1e-6; t += step) out.push(Math.abs(t) < step * 1e-6 ? 0 : t);
    return out;
  }
  // labels: 가로축 이름들, series: [{name, v(같은 길이), c}], opt.bars면 0을 기준으로 한 막대(오르면 빨강, 내리면 파랑)
  function chart(el, labels, series, opt) {
    if (!el || !el.clientWidth) return;
    var W = Math.max(220, el.clientWidth), small = W < 520, H = small ? opt.hs : opt.h, n = labels.length;
    var L = small ? 44 : 52, R = opt.ends ? (small ? 44 : 52) : 14, T = opt.bars ? 18 : 12, B = opt.xaxis ? 24 : 8;
    var vals = []; series.forEach(function (s) { s.v.forEach(function (x) { if (x != null) vals.push(x); }); });
    (opt.lines || []).forEach(function (l) { vals.push(l.v); });
    if (opt.bars || opt.zero) vals.push(0);
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    if (opt.zeroTop) hi = 0;
    var pad = (hi - lo) * (opt.bars ? 0.16 : 0.08) || 0.01; lo -= lo < 0 || !opt.bars ? pad : 0; if (!opt.zeroTop) hi += pad;
    var slot = (W - L - R) / (opt.bars ? n : Math.max(1, n - 1));
    var X = function (i) { return opt.bars ? L + (i + 0.5) * slot : L + (n > 1 ? i * slot : (W - L - R) / 2); };
    var Y = function (v) { return T + (hi - v) / (hi - lo) * (H - T - B); };
    var s = '<svg class="c" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + opt.label + '">';
    ticks(lo, hi, small || H < 170 ? 3 : 4).forEach(function (t) {
      s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(t) + '" y2="' + Y(t) + '" stroke="' + (t === 0 && (opt.bars || opt.zero) ? 'var(--axis)' : 'var(--line)') + '"/>' +
        '<text x="' + (L - 8) + '" y="' + (Y(t) + 4) + '" text-anchor="end">' + opt.fmt(t) + '</text>';
    });
    if (opt.xaxis) {
      var xt = n > 2 ? (small ? [0, n - 1] : [0, Math.round((n - 1) / 2), n - 1]) : n === 2 ? [0, 1] : [0];
      xt.forEach(function (i, j) {
        var edge = !opt.bars && n > 1;
        s += '<text x="' + (edge ? (j === 0 ? L : j === xt.length - 1 ? W - R : X(i)) : X(i)) + '" y="' + (H - 6) + '" text-anchor="' +
          (edge ? (j === 0 ? 'start' : j === xt.length - 1 ? 'end' : 'middle') : 'middle') + '">' + labels[i] + '</text>'; });
    }
    (opt.lines || []).forEach(function (l) {
      if (l.v < lo || l.v > hi) return;
      s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(l.v) + '" y2="' + Y(l.v) + '" stroke="' + l.c + '" stroke-dasharray="6 4" stroke-width="1.5"/>' +
        '<text x="' + (L + 6) + '" y="' + (Y(l.v) - 5) + '">' + l.t + '</text>';
    });
    var ends = [];
    series.forEach(function (se) {
      if (opt.bars) {
        var bw = Math.max(1, Math.min(34, slot - (slot > 8 ? 6 : slot > 3 ? 1 : 0))), y0 = Y(0), direct = slot >= 40 && !opt.plain;
        se.v.forEach(function (v, i) {
          if (v == null) return;
          var y = Y(v), top = Math.min(y, y0), hh = Math.max(1, Math.abs(y - y0)), r = Math.min(3, bw / 2, hh);
          if (Math.abs(v) >= (opt.eps || 0) && v !== 0) s += '<rect x="' + (X(i) - bw / 2).toFixed(1) + '" y="' + top.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + hh.toFixed(1) + '" rx="' + (bw > 4 ? r : 0) + '" fill="var(--' + (v > 0 ? 'up' : 'down') + ')"/>';
          if (direct) s += '<text class="val" x="' + X(i) + '" y="' + (v >= 0 ? top - 5 : top + hh + 13) + '" text-anchor="middle">' + opt.tip(v, i) + '</text>';
        });
        return;
      }
      var pts = []; se.v.forEach(function (v, i) { if (v != null) pts.push([X(i).toFixed(1), Y(v).toFixed(1)]); });
      if (!pts.length) return;
      var path = 'M' + pts.map(function (p) { return p.join(','); }).join('L');
      if (se.area && pts.length > 1) s += '<path d="' + path + 'L' + pts[pts.length - 1][0] + ',' + Y(se.base) + 'L' + pts[0][0] + ',' + Y(se.base) + 'Z" fill="var(--fill1)"/>';
      if (pts.length > 1) s += '<path d="' + path + '" fill="none" stroke="' + se.c + '" stroke-width="' + (se.w || 2) + '" stroke-linejoin="round" stroke-linecap="round"/>';
      var e = pts[pts.length - 1];
      s += '<circle cx="' + e[0] + '" cy="' + e[1] + '" r="' + (se.w ? 4.5 : 3.5) + '" fill="' + se.c + '" stroke="var(--surface)" stroke-width="2"/>';
      ends.push({ y: +e[1], name: se.short || se.name, strong: !!se.w });
    });
    if (opt.ends && !opt.bars) {  // 선 끝에 이름을 직접 적는다. 가까우면 위아래로 벌린다
      ends.sort(function (a, b) { return a.y - b.y; });
      for (var j = 1; j < ends.length; j++) if (ends[j].y - ends[j - 1].y < 16) { var mid = (ends[j].y + ends[j - 1].y) / 2; ends[j - 1].y = mid - 8; ends[j].y = mid + 8; }
      ends.forEach(function (e) { s += '<text class="' + (e.strong ? 'end' : '') + '" x="' + (W - R + 10) + '" y="' + (e.y + 4) + '">' + e.name + '</text>'; });
    }
    s += '<line class="cross" y1="' + T + '" y2="' + (H - B) + '" stroke="var(--axis)" style="display:none"/>';
    if (!opt.bars) series.forEach(function (se, j) { s += '<circle class="dot" data-j="' + j + '" r="4.5" fill="' + se.c + '" stroke="var(--surface)" stroke-width="2" style="display:none"/>'; });
    s += '</svg><div class="tip" aria-hidden="true"></div>';
    el.innerHTML = s;
    var svg = el.querySelector('svg'), cross = el.querySelector('.cross'), tip = el.querySelector('.tip'), dots = el.querySelectorAll('.dot');
    function show(i) {
      if (i == null) { cross.style.display = 'none'; tip.style.display = 'none'; dots.forEach(function (d) { d.style.display = 'none'; }); return; }
      cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.style.display = '';
      dots.forEach(function (d, j) { var v = series[j].v[i]; if (v == null) { d.style.display = 'none'; return; } d.setAttribute('cx', X(i)); d.setAttribute('cy', Y(v)); d.style.display = ''; });
      tip.innerHTML = '<b>' + labels[i] + '</b>' + series.map(function (se) {
        return se.v[i] == null ? '' : '<br>' + (opt.bars ? '' : '<i style="background:' + se.c + '"></i>') + se.name + ' ' + opt.tip(se.v[i], i); }).join('');
      tip.style.display = 'block';
      var x = X(i), tw = tip.offsetWidth;
      tip.style.left = Math.max(0, Math.min(W - tw, x + 14 + tw > W - R ? x - tw - 14 : x + 14)) + 'px';
    }
    function move(ev) {
      var r = svg.getBoundingClientRect(), px = ev.clientX - r.left;
      var i = opt.bars ? Math.floor((px - L) / slot) : (n > 1 ? Math.round((px - L) / slot) : 0);
      show(Math.max(0, Math.min(n - 1, i)));
    }
    svg.addEventListener('pointermove', move); svg.addEventListener('pointerdown', move);
    svg.addEventListener('pointerleave', function () { show(null); });
  }
  function draw() {
    var S = shown(), EQ = S.EQ, BEN = S.BEN, n = D.dates.length, i0 = RANGE && n > RANGE ? n - RANGE : 0;
    var dates = D.dates.slice(i0), cut = function (a) { return a.slice(i0); };
    // 고른 기간이 시작하기 직전 값을 0%로 맞춘다. 계좌 선만 강조색, SPY는 회색 기준선, QQQ는 금색 가는 선
    var rebase = function (a, first) { var base = i0 ? a[i0 - 1] : first; return cut(a).map(function (v) { return v == null || !base ? null : v / base - 1; }); };
    var s1 = [];
    if (S.BEN2) s1.push({ name: 'QQQ', v: rebase(S.BEN2, S.initial), c: 'var(--s3)' });
    if (BEN) s1.push({ name: 'SPY', v: rebase(BEN, S.initial), c: 'var(--s2)' });
    s1.push({ name: '가상 계좌', short: '계좌', v: rebase(EQ, S.initial), c: 'var(--s1)', w: 2.5 });
    chart(document.getElementById('c1'), dates, s1, { h: 240, hs: 200, ends: true, xaxis: true, zero: true,
      label: '누적 수익률 비교. 가상 계좌와 SPY' + (S.BEN2 ? ', QQQ' : '') + '. 자세한 값은 아래 표로 보기에 있습니다.', fmt: axisPct, tip: function (v) { return pct(v); } });
    var title = document.getElementById('c3t'), unit = document.getElementById('c3u');
    if (unit) unit.hidden = BAR !== 'day';  // 수익률·금액 선택은 하루 단위에서만
    if (BAR === 'day' && UNIT === 'amt' && title) {  // 전 거래일 대비 손익 금액. 표시 통화의 금액으로 바꿔서 그린다
      var k = CUR === 'KRW' ? D.fx.rate : 1, prevs = EQ.map(function (v, i) { return i ? EQ[i - 1] : S.initial; });
      var amt = EQ.map(function (v, i) { return (v - prevs[i]) * k; });
      title.innerHTML = '하루 손익 <small>전 거래일 대비 금액</small>';
      chart(document.getElementById('c3'), dates, [{ name: '손익', v: cut(amt) }], { h: 170, hs: 150, bars: true, ends: true, xaxis: true, eps: CUR === 'KRW' ? 0.5 : 0.005, plain: true,
        label: '하루 손익 금액. 자세한 값은 아래 표로 보기에 있습니다.',
        fmt: function (t) { return CUR === 'KRW' ? (Math.abs(t) >= 1e4 ? (t / 1e4).toLocaleString('en-US', { maximumFractionDigits: 1 }) + '만' : Math.round(t).toLocaleString('en-US')) : (t < 0 ? '−' : '') + '$' + Math.abs(t).toLocaleString('en-US', { maximumFractionDigits: Math.abs(t) < 10 ? 2 : 0 }); },
        tip: function (v, i) { return signed(v / k) + ' (' + pct(v / k / prevs[i0 + i]) + ')'; } });
    } else if (BAR === 'day') {  // 전 거래일 대비 수익률. 기간은 위 비교선과 같다
      var chg = EQ.map(function (v, i) { return v - (i ? EQ[i - 1] : S.initial); }), ret = EQ.map(function (v, i) { return chg[i] / (i ? EQ[i - 1] : S.initial); });
      if (title) title.innerHTML = '하루 수익률 <small>전 거래일 대비</small>';
      chart(document.getElementById('c3'), dates, [{ name: '수익률', v: cut(ret) }], { h: 170, hs: 150, bars: true, ends: true, xaxis: true, eps: 5e-5, plain: true,
        label: '하루 수익률. 자세한 값은 아래 표로 보기에 있습니다.', fmt: axisPct, tip: function (v, i) { return pct(v) + ' (' + signed(chg[i0 + i]) + ')'; } });
    } else {
      var mo = monthly(EQ, S.initial).slice(-24);
      if (title) title.textContent = '월별 수익률';
      chart(document.getElementById('c3'), mo.map(function (m) { return m[0]; }), [{ name: '수익률', v: mo.map(function (m) { return m[1]; }) }],
        { h: 170, hs: 150, bars: true, ends: true, xaxis: true, eps: 5e-4, label: '월별 수익률. 자세한 값은 아래 표로 보기에 있습니다.', fmt: axisPct, tip: function (v) { return pct(v, 1); } });
    }
    chart(document.getElementById('c2'), dates, [{ name: '낙폭', v: cut(D.dds), c: 'var(--s1)', area: true, base: 0, w: 2 }], { h: 220, hs: 180, xaxis: true, zeroTop: true,
      label: '고점 대비 낙폭', fmt: axisPct, tip: function (v) { return pct(v); },
      lines: [{ v: -D.dd_warn, c: 'var(--warn)', t: '경고 −' + (D.dd_warn * 100) + '%' }, { v: -D.dd_halt, c: 'var(--ink)', t: '정지 −' + (D.dd_halt * 100) + '%' }] });
  }

  function selectTab(id, focus) {
    TAB = id;
    app.querySelectorAll('[role="tab"]').forEach(function (t) { var on = t.dataset.tab === id; t.setAttribute('aria-selected', on); t.tabIndex = on ? 0 : -1; if (on && focus) t.focus(); });
    app.querySelectorAll('[role="tabpanel"]').forEach(function (p) { p.hidden = p.id !== 'panel-' + id; });
    try { history.replaceState(null, '', '#' + id); } catch (e) { location.hash = id; }
    draw();
  }
  app.addEventListener('click', function (ev) {
    var t = ev.target.closest && ev.target.closest('button');
    if (!t) return;
    if (t.classList.contains('xb')) {  // 표의 한 줄을 펼치거나 접는다
      var open = t.getAttribute('aria-expanded') !== 'true';
      t.setAttribute('aria-expanded', open); document.getElementById(t.getAttribute('aria-controls')).hidden = !open; return;
    }
    if (t.hasAttribute('data-more')) {  // 숨겨 둔 나머지 줄을 연다
      var rows = t.previousElementSibling.querySelectorAll('tr[data-extra]');
      rows.forEach(function (r) { r.hidden = false; });
      var first = rows[0] && rows[0].querySelector('button'); t.remove(); if (first) first.focus(); return;
    }
    if (t.dataset.tab) return selectTab(t.dataset.tab, t.getAttribute('role') !== 'tab');
    if (t.hasAttribute('data-exact')) { EXACT = !EXACT; remember('exact', EXACT ? '1' : '0'); render(); var big = app.querySelector('[data-exact]'); if (big) big.focus(); return; }
    if (t.dataset.bar) {
      BAR = t.dataset.bar; remember('bar', BAR);
      app.querySelectorAll('button[data-bar]').forEach(function (b) { b.setAttribute('aria-pressed', b.dataset.bar === BAR); });
      return draw();
    }
    if (t.dataset.unit) {
      UNIT = t.dataset.unit; remember('unit', UNIT);
      app.querySelectorAll('button[data-unit]').forEach(function (b) { b.setAttribute('aria-pressed', b.dataset.unit === UNIT); });
      return draw();
    }
    if (t.dataset.range != null) {
      RANGE = +t.dataset.range; remember('range', String(RANGE));
      app.querySelectorAll('button[data-range]').forEach(function (b) { b.setAttribute('aria-pressed', +b.dataset.range === RANGE); });
      return draw();
    }
    if (t.dataset.cur && t.dataset.cur !== CUR) {
      CUR = t.dataset.cur;
      remember('currency', CUR);
      render();
      var again = app.querySelector('button[data-cur="' + CUR + '"]'); if (again) again.focus();
    }
  });
  app.addEventListener('keydown', function (ev) {  // 탭 목록은 좌우 화살표로 옮긴다
    var t = ev.target.closest && ev.target.closest('[role="tab"]');
    if (!t) return;
    var i = TABS.findIndex(function (x) { return x[0] === t.dataset.tab; }), j = i;
    if (ev.key === 'ArrowRight') j = (i + 1) % TABS.length; else if (ev.key === 'ArrowLeft') j = (i + TABS.length - 1) % TABS.length;
    else if (ev.key === 'Home') j = 0; else if (ev.key === 'End') j = TABS.length - 1; else return;
    ev.preventDefault(); selectTab(TABS[j][0], true);
  });
  window.addEventListener('hashchange', function () {
    var hsh = (location.hash || '').slice(1);
    if (hsh !== TAB && TABS.some(function (x) { return x[0] === hsh; })) selectTab(hsh);
  });
  var lastW = 0, timer;
  window.addEventListener('resize', function () {
    clearTimeout(timer);
    timer = setTimeout(function () { var w = app.clientWidth; if (w !== lastW) { lastW = w; draw(); } }, 120);
  });
  render();
  lastW = app.clientWidth;
})();
</script>
</body>
</html>
"""
