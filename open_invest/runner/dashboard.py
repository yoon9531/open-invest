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
            names: dict | None = None, weekly: str | None = None) -> dict | None:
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

    bench = None
    if benchmark:
        base = benchmark.get(curve[0][0])
        if base:
            bench = [round(initial * benchmark[d] / base, 2) if d in benchmark else None for d, *_ in curve]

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
        "state": acct["guard"]["state"], "warn_count": acct["guard"]["warn_count"],
        "halt_count": acct["guard"]["halt_count"], "dd_warn": dd_warn, "dd_halt": dd_halt,
        "dates": [c[0] for c in curve], "eq": [round(c[1], 2) for c in curve],
        "dds": [round(x, 5) for x in dds], "bench": bench, "months": months,
        "fx": fx,  # {"date", "rate", "series"(날짜별)}: 원화 표시에 쓰는 원/달러 환율. 없으면 달러로만 보인다
        "positions": positions,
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
          names: dict | None = None, weekly: str | None = None) -> str:
    data = collect(store, benchmark, dd_warn, dd_halt, panel, fx, names, weekly)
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
  --line: #e2e8f0; --axis: #cbd5e1; --ring: #1d4ed8; --select: #cfe0ff;
  --s1: #257de0; --s2: #f47230; --fill1: rgba(37,125,224,0.12);
  --good: #0aac23; --warn: #fbb315; --crit: #dc3c3d; --up: #c62828; --down: #1d4ed8;
  --font: "IBM Plex Sans KR", -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", "Noto Sans KR", "Segoe UI", sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --plane: #0b1120; --surface: #131a2a; --ink: #f1f5f9; --ink2: #a3afc2;
    --line: #243044; --axis: #3b4a61; --ring: #8ab4ff; --select: #1f3a6b;
    --s1: #338ced; --s2: #e76624; --fill1: rgba(51,140,237,0.18);
    --up: #ff7a7a; --down: #7aa7ff;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --plane: #0b1120; --surface: #131a2a; --ink: #f1f5f9; --ink2: #a3afc2;
  --line: #243044; --axis: #3b4a61; --ring: #8ab4ff; --select: #1f3a6b;
  --s1: #338ced; --s2: #e76624; --fill1: rgba(51,140,237,0.18);
  --up: #ff7a7a; --down: #7aa7ff;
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
.seg button { font: 600 0.875rem var(--font); min-height: 44px; min-width: 76px; padding: 0 14px; border: 0; border-radius: 8px; background: transparent; color: var(--ink2); cursor: pointer; transition: background-color .15s, color .15s; }
.seg button:hover { color: var(--ink); }
.seg button[aria-pressed="true"] { background: var(--ink); color: var(--surface); }

/* 요약: 이 화면에서 유일하게 면으로 띄운 곳 */
.lead { background: var(--surface); border: 1px solid var(--line); border-radius: 14px; }
.now { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 16px 64px; padding: 22px 28px 20px; }
.now .k { color: var(--ink2); font-size: 0.9375rem; font-weight: 600; margin-bottom: 2px; }
.now .k small { font-weight: 400; font-size: 0.8125rem; }
.now .v { font-size: 3.25rem; font-weight: 700; line-height: 1.08; letter-spacing: -0.03em; white-space: nowrap; }
.now .n { color: var(--ink2); margin-top: 4px; }
.tri { width: 0.42em; height: 0.36em; margin-right: 0.14em; vertical-align: 0.2em; fill: currentColor; }
.facts { display: grid; grid-template-columns: repeat(3, 1fr); border-top: 1px solid var(--line); margin: 0; overflow: hidden; border-radius: 0 0 14px 14px; }
@media (min-width: 1000px) { .facts { grid-template-columns: repeat(var(--n, 6), 1fr); } }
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
.nm { display: block; color: var(--ink2); font-size: 0.75rem; font-weight: 400; white-space: normal; min-width: 13ch; line-height: 1.35; }
.empty { color: var(--ink2); padding: 10px 0; border-top: 1px solid var(--line); }
.tag { display: inline-block; border: 1px solid var(--ink2); border-radius: 6px; padding: 0 7px; margin: 1px 4px 1px 0; font-size: 0.8125rem; color: var(--ink); }

.months { display: flex; gap: 6px; align-items: stretch; overflow-x: auto; padding-bottom: 4px; }
.mo { flex: 1 0 44px; max-width: 72px; display: grid; grid-template-rows: 20px 64px 64px 20px; text-align: center; font-size: 0.75rem; }
.mo .val { align-self: end; font-size: 0.75rem; color: var(--ink); }
.mo .pos { display: flex; align-items: flex-end; border-bottom: 1px solid var(--axis); }
.mo .neg { display: flex; align-items: flex-start; }
.mo .bar { width: 100%; min-height: 1px; }
.mo .pos .bar { background: var(--up); border-radius: 4px 4px 0 0; }
.mo .neg .bar { background: var(--down); border-radius: 0 0 4px 4px; }
.mo .lab { color: var(--ink2); align-self: end; white-space: nowrap; }

footer { margin-top: 48px; padding-top: 16px; border-top: 1px solid var(--line); color: var(--ink2); font-size: 0.8125rem; max-width: 80ch; }
footer p { margin: 0 0 4px; }

@media (max-width: 640px) {
  main { padding: 16px 16px 40px; }
  .cur { margin-left: 0; }
  .now { padding: 16px 16px 14px; gap: 14px; }
  .now .v { font-size: 2.5rem; }
  .tabs button { padding: 0 12px; }
  .seg.small button { min-height: 44px; }
  .facts { grid-template-columns: 1fr 1fr; }
  .facts > div { padding: 8px 16px 10px; }
  .plot { padding: 12px 10px 8px; }
}
@media (max-width: 360px) { .now .v { font-size: 2.25rem; } }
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
  var CUR = D && D.fx ? 'KRW' : 'USD';  // 환율이 있으면 원화가 기본. 달러를 골랐던 사람은 달러로 연다
  try { if (CUR === 'KRW' && localStorage.getItem('oi-currency') === 'USD') CUR = 'USD'; } catch (e) {}
  function money(x, whole) {
    if (x == null) return '–';
    if (CUR === 'KRW') return '₩' + Math.round(Number(x) * D.fx.rate).toLocaleString('en-US');
    var d = whole ? 0 : 2;
    return '$' + Number(x).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function axisMoney(x) {  // 차트 눈금용 짧은 표기
    if (CUR === 'KRW') { var w = x * D.fx.rate; return Math.abs(w) >= 10000 ? (w / 10000).toLocaleString('en-US', { maximumFractionDigits: 1 }) + '만' : Math.round(w).toLocaleString('en-US'); }
    return (x < 0 ? '−' : '') + '$' + Math.abs(x).toLocaleString('en-US', { maximumFractionDigits: Math.abs(x) < 10 ? 2 : 0 });
  }
  function pct(x, d) { return x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + Math.abs(x * 100).toFixed(d == null ? 2 : d) + '%'; }
  function signed(x) { return x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + money(Math.abs(x)); }
  function won(x) { return x == null ? '–' : '₩' + Math.round(x).toLocaleString('en-US'); }
  function signedWon(x) { return x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + won(Math.abs(x)); }
  // 원화로 볼 때 매매·보유 손익과 매수가·매도가는 사고판 날의 환율로 계산한 값(_krw)을 쓴다
  function pnlCell(o) { var k = krwMode() && o.pnl_krw != null, v = k ? o.pnl_krw : o.pnl; return col(v, k ? signedWon(v) : signed(v)); }
  function price(o, key) { return krwMode() && o[key + '_krw'] != null ? won(o[key + '_krw']) : money(o[key]); }
  function retCell(t) { return krwMode() && t.ret_krw != null ? col(t.ret_krw, pct(t.ret_krw)) : col(t.pnl, pct(t.exit / t.entry - 1)); }
  function info(s) { var x = D.names && D.names[s]; return !x ? {} : typeof x === 'string' ? { name: x } : x; }
  // mode 1: 좁은 표(한글 설명만), 2: 담는 이유까지, 그 밖: 정식 이름 · 한글 설명
  function sym(s, mode) {
    var x = info(s), line = mode === 1 ? (x.ko || x.name) : [x.name, x.ko].filter(Boolean).join(' · ');
    return '<b>' + esc(s) + '</b>' + (line ? '<span class="nm">' + esc(line) + '</span>' : '') + (mode === 2 && x.why ? '<span class="nm">' + esc(x.why) + '</span>' : '');
  }
  function fxCell(o) { return o.fx_krw == null ? '–' : col(o.fx_krw, signedWon(o.fx_krw)); }
  function cls(x) { return x > 0 ? 'up' : x < 0 ? 'down' : ''; }
  function col(x, s) { return '<span class="' + cls(x) + '">' + s + '</span>'; }
  var REASON = { stop: '손절', risk_halt: '낙폭 정지', risk_warn_halve: '낙폭 경고 축소' };
  function reason(r) { return REASON[r] || '전략 규칙'; }
  function side(s) { var k = String(s).toLowerCase(); return k === 'buy' ? '매수' : k === 'sell' ? '매도' : esc(s); }
  if (!D) { app.innerHTML = '<h1>가상 계좌 대시보드</h1><p class="note">계좌가 아직 없습니다. 구동 프로그램을 먼저 실행하세요.</p>'; return; }

  // head: [이름, 글자 열 여부]. 숫자는 오른쪽, 글자는 왼쪽으로 맞춘다
  function table(caption, head, rows, empty) {
    if (!rows.length) return '<div class="empty">' + empty + '</div>';
    return '<div class="scroll" tabindex="0" role="region" aria-label="' + caption + '"><table><caption class="sr">' + caption + '</caption><thead><tr>' +
      head.map(function (x) { return '<th scope="col"' + (x[1] ? ' class="t"' : '') + '>' + x[0] + '</th>'; }).join('') + '</tr></thead><tbody>' +
      rows.map(function (r) { return '<tr>' + r.map(function (c, i) { var k = head[i][1]; return '<td' + (k ? ' class="t' + (k === 2 ? ' wrap' : '') + '"' : '') + '>' + c + '</td>'; }).join('') + '</tr>'; }).join('') +
      '</tbody></table></div>';
  }
  var TRI_UP = '<svg class="tri" viewBox="0 0 12 10" aria-hidden="true"><path d="M6 0l6 10H0z"/></svg>';
  var TRI_DN = '<svg class="tri" viewBox="0 0 12 10" aria-hidden="true"><path d="M6 10L0 0h12z"/></svg>';
  var ICON = {
    normal: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="8" fill="var(--good)"/><path d="M4.5 8.2l2.3 2.3 4.7-5" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    warn: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1l7.5 13.5h-15z" fill="var(--warn)"/><path d="M8 6v4" stroke="#0b0b0b" stroke-width="1.8" stroke-linecap="round"/><circle cx="8" cy="12.2" r="1" fill="#0b0b0b"/></svg>',
    halt: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect width="16" height="16" rx="3" fill="var(--crit)"/><path d="M5 5l6 6M11 5l-6 6" stroke="#fff" stroke-width="1.8" stroke-linecap="round"/></svg>'
  };
  var STATE = { normal: '정상', warn: '경고(신규 진입 차단)', halt: '정지(사람이 풀어야 재개)' };

  // ---- 표시 통화에 따른 값 ----
  // 원화로 볼 때 날짜별 값(자산 추이, 하루 손익)은 그날 환율을, 표의 금액은 마지막 환율을 쓴다
  var FXS = D.fx && D.fx.series;
  function krwMode() { return CUR === 'KRW' && D.krw && FXS; }
  function seriesIn(vals) {  // 달러 값 배열을 표시 통화의 '달러 환산값'으로: 원화일 때 그날 환율 ÷ 마지막 환율을 곱한다
    if (!krwMode()) return vals;
    return vals.map(function (v, i) { return v == null ? null : v * FXS[i] / D.fx.rate; });
  }
  var TABS = [['overview', '개요'], ['risk', '손실·위험'], ['trades', '매매'], ['records', '기록']];
  if (D.weekly) TABS.push(['weekly', '주간 리포트']);
  var TAB = 'overview', RANGE = 63;
  (function () { var hsh = (location.hash || '').slice(1); if (TABS.some(function (t) { return t[0] === hsh; })) TAB = hsh; })();
  var RANGES = [[21, '1개월'], [63, '3개월'], [252, '1년'], [0, '전체']];

  function render() {
    var h = '', K = krwMode() ? D.krw : null, n = D.dates.length;
    var EQ = seriesIn(D.eq), BEN = D.bench ? seriesIn(D.bench) : null;
    var initial = K ? D.initial * D.fx.first_rate / D.fx.rate : D.initial;  // 표시 통화 기준 원금(달러 환산)
    var prevEq = n > 1 ? EQ[n - 2] : initial;
    var dayPnl = EQ[n - 1] - prevEq, dayRet = K ? K.day_ret : D.day_ret, totRet = K ? K.ret : D.ret;
    var basis = K ? '원화 기준' : '달러 기준', other = K ? '달러 기준' : '원화 기준';

    h += '<div class="top"><h1>가상 계좌 대시보드</h1><span class="meta">전략 ' + esc(D.strategy.name) + ' v' + esc(D.strategy.version) +
      ' · ' + D.first_date + ' 시작 · 실제 주문 없음</span>' +
      (D.fx ? '<span class="cur seg" role="group" aria-label="표시 통화"><button type="button" data-cur="KRW" aria-pressed="' + (CUR === 'KRW') + '">원화 ₩</button>' +
        '<button type="button" data-cur="USD" aria-pressed="' + (CUR === 'USD') + '">달러 $</button></span>' : '') + '</div>';

    var dayWord = dayRet > 0 ? '상승 ' : dayRet < 0 ? '하락 ' : '';
    h += '<div class="lead"><div class="now"><div><div class="k">현재 금액</div><div class="v">' + money(D.equity) + '</div>' +
      '<div class="n">원금 ' + money(initial) + ' · 누적 ' + col(totRet, pct(totRet)) + '</div></div>' +
      '<div><div class="k">금일 수익률 <small>' + D.last_date + ' 마감 · ' + basis + '</small></div>' +
      '<div class="v ' + cls(dayRet) + '">' + (dayRet > 0 ? TRI_UP : dayRet < 0 ? TRI_DN : '') + '<span class="sr">' + dayWord + '</span>' + Math.abs(dayRet * 100).toFixed(2) + '%</div>' +
      '<div class="n">' + col(dayPnl, signed(dayPnl)) + ' · 전 거래일 ' + money(prevEq) + '</div></div></div>';
    var facts = [];
    if (D.krw) {
      var o = K ? D : D.krw;  // 반대쪽 기준
      facts.push(fact(other + ' 누적', col(o.ret, pct(o.ret)), '환율 효과 ' + pct(D.krw.fx_ret)));
      facts.push(fact(other + ' 금일', col(o.day_ret, pct(o.day_ret)), '환율 효과 ' + pct(D.krw.fx_day_ret)));
    } else facts.push(fact('누적 수익률', col(D.ret, pct(D.ret)), '달러 기준'));
    if (D.bench_ret != null) facts.push(fact('같은 기간 SPY', col(D.bench_ret, pct(D.bench_ret)), '달러 기준 · 계좌 ' + pct(D.ret)));
    facts.push(fact('고점 대비 낙폭', pct(D.dd), '최대 ' + pct(D.max_dd) + ' · 정지선 −' + (D.dd_halt * 100) + '%'));
    facts.push(fact('주식 비중', (D.exposure * 100).toFixed(0) + '%', '현금 ' + money(D.cash)));
    facts.push(fact('한도 상태', '<span class="state">' + (ICON[D.state] || '') + (STATE[D.state] || esc(D.state)) + '</span>', '경고 ' + D.warn_count + '회 · 정지 ' + D.halt_count + '회'));
    h += '<dl class="facts" style="--n:' + facts.length + '">' + facts.join('') + '</dl></div>';
    function fact(k, v, nn) { return '<div><dt>' + k + '</dt><dd>' + v + '<div class="n">' + nn + '</div></dd></div>'; }

    h += '<div class="tabs" role="tablist" aria-label="대시보드 구역">' + TABS.map(function (t) {
      return '<button type="button" role="tab" id="tab-' + t[0] + '" data-tab="' + t[0] + '" aria-controls="panel-' + t[0] + '" aria-selected="' + (TAB === t[0]) + '" tabindex="' + (TAB === t[0] ? 0 : -1) + '">' + t[1] + '</button>'; }).join('') + '</div>';
    function panel(id, body) { return '<div class="panel" role="tabpanel" id="panel-' + id + '" aria-labelledby="tab-' + id + '"' + (TAB === id ? '' : ' hidden') + '>' + body + '</div>'; }
    var rangeBtns = '<span class="seg small" role="group" aria-label="차트 기간">' + RANGES.map(function (r) {
      return '<button type="button" data-range="' + r[0] + '" aria-pressed="' + (RANGE === r[0]) + '">' + r[1] + '</button>'; }).join('') + '</span>';

    var SP = K && D.krw.split;  // 원화 손익을 가격 변동과 환율 변동(주식분, 달러 현금분)으로 나눈 값
    function cashRow(wide) {  // 보유 표의 달러 현금 줄. 원화로 볼 때 손익 칸은 현금으로 들고 있던 동안의 환율 손익
      var f = SP ? col(SP.fx_cash, signedWon(SP.fx_cash)) : '–', name = '<b>달러 현금</b>' + (SP ? '<span class="nm">손익은 환율 변동분</span>' : '');
      return wide ? [name, '–', '–', '–', money(D.cash), f, f, '–', '–'] : [name, '–', money(D.cash), f];
    }
    // 개요: 자산 추이 + 하루 손익, 옆에 지금 들고 있는 것
    var b = '<div class="cols wide-first"><div><div class="plot"><div class="plothead"><ul class="legend"><li><i style="background:var(--s1)"></i>가상 계좌</li>' +
      (BEN ? '<li><i style="background:var(--s2)"></i>SPY를 시작일에 같은 금액으로 샀을 때</li>' : '') + '</ul>' + rangeBtns + '</div>' +
      '<p class="sublabel">자산 추이</p><div class="chart" id="c1"></div>' +
      '<p class="sublabel">하루 손익 <small>전 거래일 대비 자산 변화</small></p><div class="chart" id="c3"></div></div>' +
      '<details><summary>최근 20거래일을 표로 보기</summary>' + table('최근 20거래일 자산과 하루 손익',
        [['날짜', 1], ['자산'], ['하루 손익'], ['하루 수익률'], ['SPY 비교'], ['낙폭']],
        D.dates.map(function (d, i) { var p = i ? EQ[i - 1] : initial, ch = EQ[i] - p;
          return [d, money(EQ[i]), col(ch, signed(ch)), col(ch, pct(ch / p)), BEN ? money(BEN[i]) : '–', pct(D.dds[i])]; }).slice(-20).reverse(), '') + '</details></div>' +
      '<div><h2>보유 종목</h2>' + table('현재 보유 종목', [['종목', 1], ['수량'], ['평가액'], ['평가 손익']],
        D.positions.map(function (p) { return [sym(p.symbol, 1), p.qty, money(p.value), pnlCell(p)]; }).concat(D.positions.length ? [cashRow(0)] : []),
        '보유 종목이 없습니다. 다음 점검일에 조건이 맞으면 매수 주문이 나갑니다.') +
      (SP ? '<h3>원화 손익 나눠 보기</h3>' + table('원화 손익 나눠 보기', [['구분', 1], ['금액']], [
        ['가격 변동', col(SP.price, signedWon(SP.price))], ['환율 변동 · 주식 보유분', col(SP.fx_stock, signedWon(SP.fx_stock))],
        ['환율 변동 · 달러 현금', col(SP.fx_cash, signedWon(SP.fx_cash))], ['<b>합계</b>', '<b>' + col(SP.total, signedWon(SP.total)) + '</b>']], '') : '') +
      '<h3>다음 거래일 주문</h3>' + table('다음 거래일 주문', [['종목', 1], ['방향', 1], ['수량'], ['사유', 1]],
        D.pending.map(function (o) { return [sym(o.symbol, 1), side(o.side), o.qty, reason(o.reason)]; }), '대기 중인 주문이 없습니다.') + '</div></div>';
    h += panel('overview', b);

    // 손실·위험
    var Ls = D.losses, tags = function (a) { return a.map(function (x) { return '<span class="tag">' + esc(x) + '</span>'; }).join(''); };
    b = '<div class="plot"><div class="plothead"><p class="sublabel">고점 대비 낙폭</p>' + rangeBtns + '</div><div class="chart" id="c2"></div></div><h2 class="gap">손실 원인</h2>';
    if (!Ls.closed.length && !Ls.held.length) b += '<div class="empty">손실로 끝난 거래도, 평가 손실 중인 보유도 없습니다.</div>';
    else {
      b += '<p class="note">손실로 끝난 거래 ' + Ls.closed.length + '건, 합계 ' + pnlCell({ pnl: Ls.total, pnl_krw: Ls.total_krw }) + '. ' + (krwMode() ? '손실 여부는 달러 손익으로 가리고, 금액은 사고판 날 환율로 계산한 원화입니다. ' : '') + '원인은 가격 자료로 잰 사실에 따라 자동으로 붙입니다' +
        (Ls.has_prices ? '' : '(시세가 없어 청산 방식만 표시)') + '. 새 규칙의 후보일 뿐이며, 규칙으로 넣으려면 검증 기준을 통과해야 합니다.</p>';
      if (Ls.summary.length) b += '<h3>원인별 합계</h3>' + table('손실 원인별 합계', [['대표 원인', 1], ['건수'], ['손익'], ['살펴볼 점', 2]], Ls.summary.map(function (x) {
        return ['<b>' + esc(x.cause) + '</b>', x.n, pnlCell(x), esc(x.hint)]; }), '');
      if (Ls.closed.length) b += '<h3>손실 거래</h3>' + table('손실로 끝난 거래', [['종목', 1], ['매도일', 1], ['손익'], ['원금 대비'], ['원인', 2], ['경위', 2]], Ls.closed.map(function (x) {
        return [sym(x.symbol), x.exit_date, pnlCell(x), pct(krwMode() && x.impact_krw != null ? x.impact_krw : x.impact), tags(x.tags), esc(x.text)]; }), '');
      if (Ls.held.length) b += '<h3>평가 손실 중인 보유</h3>' + table('평가 손실 중인 보유', [['종목', 1], ['평가 손익'], ['원인', 2], ['경위', 2]], Ls.held.map(function (x) {
        return [sym(x.symbol), pnlCell(x), tags(x.tags) || '–', esc(x.text)]; }), '');
    }
    h += panel('risk', b);

    // 매매
    var ts = D.trade_stats, tk = krwMode() && ts.krw, tw = tk ? ts.krw : ts, sg = tk ? signedWon : signed;
    b = '<h2>보유 상세</h2>' + table('보유 종목 상세',
      [['종목', 1], ['수량'], ['평균 단가'], ['현재가'], ['평가액'], ['평가 손익']].concat(K ? [['그중 환율 손익']] : [], [['손절가'], ['매수일', 1]]),
      D.positions.map(function (p) { return [sym(p.symbol, 2), p.qty, price(p, 'entry'), money(p.mark), money(p.value),
        pnlCell(p)].concat(K ? [fxCell(p)] : [], [p.stop ? money(p.stop) : '–', p.since]); })
        .concat(D.positions.length || SP ? [K ? cashRow(1) : cashRow(1).filter(function (x, i) { return i !== 6; })] : []), '보유 종목이 없습니다.') +
      '<h2 class="gap">매매 로그</h2><p class="note">' +
      (ts.n ? '청산된 거래 ' + ts.n + '건 · 이익 ' + tw.wins + '건(' + (tw.wins / ts.n * 100).toFixed(0) + '%) · 손익 합계 ' + col(tw.total, sg(tw.total)) +
        ' · 건당 평균 ' + col(tw.avg, sg(tw.avg)) : '매수해서 매도까지 끝난 거래가 여기에 쌓입니다.') + '</p>' +
      table('청산된 거래', [['종목', 1], ['매수일', 1], ['매도일', 1], ['수량'], ['매수가'], ['매도가'], ['손익']].concat(K ? [['그중 환율 손익']] : [], [['수익률'], ['사유', 1]]),
        D.trades.slice().reverse().map(function (t) { return [sym(t.symbol), t.entry_date, t.exit_date, t.qty, price(t, 'entry'), price(t, 'exit'),
          pnlCell(t)].concat(K ? [fxCell(t)] : [], [retCell(t), reason(t.reason)]); }), '아직 청산된 거래가 없습니다.') +
      '<h2 class="gap">주문 기록</h2><p class="note">판단한 날 기준. 체결은 다음 거래일 시가입니다.</p>' +
      table('주문 기록', [['판단일', 1], ['종목', 1], ['방향', 1], ['수량'], ['사유', 1]],
        D.orders.slice().reverse().map(function (o) { return [o.date, sym(o.symbol), side(o.side), o.qty, reason(o.reason)]; }), '주문이 아직 없습니다.');
    h += panel('trades', b);

    // 기록
    var syms = Object.keys(D.names || {}).filter(function (s) { return info(s).why; });
    b = (syms.length ? '<h2>담는 종목과 이유</h2><p class="note">전략이 고르는 대상입니다. 각 종목은 오름세일 때만 담고, 아니면 달러 현금으로 둡니다.</p>' +
      table('담는 종목과 이유', [['종목', 1], ['무엇인가', 1], ['왜 담는가', 2]], syms.map(function (s) { var x = info(s);
        return ['<b>' + esc(s) + '</b><span class="nm">' + esc(x.name) + '</span>', esc(x.ko), esc(x.why)]; }), '') : '') +
      '<h2' + (syms.length ? ' class="gap"' : '') + '>월별 수익률</h2><p class="note">달러 기준. 막대 위 숫자가 그 달의 수익률입니다.</p>' + months() +
      '<h2 class="gap">사건 기록</h2><p class="note">한도 경고와 정지, 배당, 전략 버전 변경.</p>' + table('사건 기록', [['날짜', 1], ['사건', 2], ['내용', 1]],
        D.events.slice().reverse().map(function (e) { return [e.date, esc(e.kind), esc(e.detail)]; }), '사건이 없습니다.');
    h += panel('records', b);
    if (D.weekly) h += panel('weekly', '<div class="report">' + md(D.weekly) + '</div>');

    h += '<footer><p>만든 시각 ' + D.generated + ' · 마지막 처리일 ' + D.last_date + ' · 가상 체결 결과이며 실제 계좌가 아닙니다. 배당은 근사로 반영합니다.</p>' +
      (D.fx ? '<p>원화로 볼 때 수익률, 자산 추이, 하루 손익은 그날 환율로, 매매 손익과 보유 평가 손익은 사고판 날의 환율로 계산합니다. 돈은 시작할 때 모두 달러로 바꿔 둔 것으로 보며, 환율 손익은 주식으로 들고 있던 동안의 몫과 달러 현금으로 있던 동안의 몫으로 나눕니다(환전 수수료 제외). 현재가, 평가액, 현금은 ' + D.fx.date + ' 환율(1달러 = ' +
        D.fx.rate.toLocaleString('en-US', { maximumFractionDigits: 2 }) + '원)을 곱한 값입니다.</p>' : '') + '</footer>';
    app.innerHTML = h;
    draw();
  }

  // 주간 리포트 본문(제목, 표, 목록, 문단만 쓰는 Markdown)을 화면 요소로 옮긴다
  function md(text) {
    var out = '', lines = text.split('\n'), i = 0, cells = function (l) { return l.replace(/^\||\|$/g, '').split('|').map(function (c) { return esc(c.trim()); }); };
    while (i < lines.length) {
      var l = lines[i];
      if (/^# /.test(l)) { out += '<h2>' + esc(l.slice(2)) + '</h2>'; i++; }
      else if (/^## /.test(l)) { out += '<h3>' + esc(l.slice(3)) + '</h3>'; i++; }
      else if (/^\|/.test(l)) {
        var head = cells(l), rows = []; i += 2;  // 둘째 줄은 구분선
        while (i < lines.length && /^\|/.test(lines[i])) rows.push(cells(lines[i++]));
        out += table(head.filter(Boolean).join(', ') || '표', head.map(function (x, j) { return [x || '<span class="sr">항목</span>', j ? 0 : 1]; }), rows, '');
      }
      else if (/^- /.test(l)) { out += '<ul>'; while (i < lines.length && /^- /.test(lines[i])) out += '<li>' + esc(lines[i++].slice(2)) + '</li>'; out += '</ul>'; }
      else { if (l.trim()) out += '<p>' + esc(l) + '</p>'; i++; }
    }
    return out;
  }

  function months() {
    var mx = Math.max.apply(null, D.months.map(function (m) { return Math.abs(m[1]); })) || 1;
    return '<div class="months" tabindex="0" role="list" aria-label="월별 수익률">' + D.months.map(function (m) {
      var hgt = Math.round(Math.abs(m[1]) / mx * 100) + '%';
      return '<div class="mo" role="listitem" title="' + m[0] + ' ' + pct(m[1]) + '"><div class="val">' + pct(m[1], 1) + '</div>' +
        '<div class="pos">' + (m[1] > 0 ? '<div class="bar" style="height:' + hgt + '"></div>' : '') + '</div>' +
        '<div class="neg">' + (m[1] < 0 ? '<div class="bar" style="height:' + hgt + '"></div>' : '') + '</div>' +
        '<div class="lab">' + m[0].slice(2).replace('-', '.') + '</div></div>'; }).join('') + '</div>';
  }

  // ---- 차트: 실제 픽셀 폭으로 그려 좁은 화면에서도 글자 크기가 유지된다 ----
  function ticks(lo, hi, n) {
    var span = hi - lo || 1, step = Math.pow(10, Math.floor(Math.log10(span / n))), e = span / n / step;
    step *= e >= 5 ? 10 : e >= 2 ? 5 : e >= 1 ? 2 : 1;
    var out = [], t = Math.ceil(lo / step - 1e-9) * step;
    for (; t <= hi + step * 1e-6; t += step) out.push(Math.abs(t) < step * 1e-6 ? 0 : t);
    return out;
  }
  var hovers = [];
  // dates: 그릴 날짜들, series: [{name, v(같은 길이), c}], opt.bars면 0을 기준으로 한 막대
  function chart(el, dates, series, opt) {
    if (!el || !el.clientWidth) return;
    var W = Math.max(220, el.clientWidth), small = W < 520, H = small ? opt.hs : opt.h, n = dates.length;
    var L = small ? 46 : 58, R = opt.ends ? (small ? 46 : 58) : 14, T = 12, B = opt.xaxis ? 24 : 8;
    var vals = []; series.forEach(function (s) { s.v.forEach(function (x) { if (x != null) vals.push(x); }); });
    (opt.lines || []).forEach(function (l) { if (!l.soft) vals.push(l.v); });
    if (opt.bars) vals.push(0);
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    (opt.lines || []).forEach(function (l) { if (l.soft && l.v > lo - (hi - lo) * 0.5 && l.v < hi + (hi - lo) * 0.5) { lo = Math.min(lo, l.v); hi = Math.max(hi, l.v); } });
    if (opt.zeroTop) hi = 0;
    var pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.02 || 1; lo -= pad; if (!opt.zeroTop) hi += pad;
    var slot = (W - L - R) / (opt.bars ? n : Math.max(1, n - 1));
    var X = function (i) { return opt.bars ? L + (i + 0.5) * slot : L + (n > 1 ? i * slot : (W - L - R) / 2); };
    var Y = function (v) { return T + (hi - v) / (hi - lo) * (H - T - B); };
    var s = '<svg class="c" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + opt.label + '">';
    var k = opt.cur && CUR === 'KRW' ? D.fx.rate : 1;  // 눈금은 표시 통화에서 딱 떨어지는 값으로 잡는다
    ticks(lo * k, hi * k, opt.bars ? 5 : small ? 3 : 4).forEach(function (tk) {
      var t = tk / k;
      s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(t) + '" y2="' + Y(t) + '" stroke="' + (opt.bars && tk === 0 ? 'var(--axis)' : 'var(--line)') + '"/>' +
        '<text x="' + (L - 8) + '" y="' + (Y(t) + 4) + '" text-anchor="end">' + opt.fmt(t) + '</text>';
    });
    if (opt.xaxis) {
      var xt = n > 1 ? (small ? [0, n - 1] : [0, Math.round((n - 1) / 2), n - 1]) : [0];
      xt.forEach(function (i, j) { s += '<text x="' + (j === 0 ? L : j === xt.length - 1 ? W - R : X(i)) + '" y="' + (H - 6) + '" text-anchor="' + (n === 1 ? 'start' : j === 0 ? 'start' : j === xt.length - 1 ? 'end' : 'middle') + '">' + dates[i] + '</text>'; });
    }
    (opt.lines || []).forEach(function (l) {
      if (l.v < lo || l.v > hi) return;
      s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(l.v) + '" y2="' + Y(l.v) + '" stroke="' + l.c + '" stroke-dasharray="6 4" stroke-width="1.5"/>' +
        '<text x="' + (L + 6) + '" y="' + (Y(l.v) + (l.below ? 15 : -5)) + '">' + l.t + '</text>';
    });
    var ends = [];
    series.forEach(function (se) {
      if (opt.bars) {
        var bw = Math.max(1, Math.min(18, slot - (slot > 6 ? 2 : slot > 3 ? 1 : 0))), y0 = Y(0);
        se.v.forEach(function (v, i) {
          if (v == null || v === 0) return;
          var y = Y(v), top = Math.min(y, y0), hh = Math.max(1, Math.abs(y - y0)), r = Math.min(3, bw / 2, hh);
          s += '<rect x="' + (X(i) - bw / 2).toFixed(1) + '" y="' + top.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + hh.toFixed(1) + '" rx="' + (bw > 4 ? r : 0) + '" fill="var(--' + (v > 0 ? 'up' : 'down') + ')"/>';
        });
        return;
      }
      var pts = []; se.v.forEach(function (v, i) { if (v != null) pts.push([X(i).toFixed(1), Y(v).toFixed(1)]); });
      if (!pts.length) return;
      var path = 'M' + pts.map(function (p) { return p.join(','); }).join('L');
      if (se.area && pts.length > 1) s += '<path d="' + path + 'L' + pts[pts.length - 1][0] + ',' + Y(se.base) + 'L' + pts[0][0] + ',' + Y(se.base) + 'Z" fill="var(--fill1)"/>';
      if (pts.length > 1) s += '<path d="' + path + '" fill="none" stroke="' + se.c + '" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>';
      var e = pts[pts.length - 1];
      s += '<circle cx="' + e[0] + '" cy="' + e[1] + '" r="4.5" fill="' + se.c + '" stroke="var(--surface)" stroke-width="2"/>';
      ends.push({ y: +e[1], name: se.short || se.name });
    });
    if (opt.ends && !opt.bars) {  // 선 끝에 이름을 직접 적는다. 가까우면 위아래로 벌린다
      ends.sort(function (a, b) { return a.y - b.y; });
      for (var j = 1; j < ends.length; j++) if (ends[j].y - ends[j - 1].y < 16) { var mid = (ends[j].y + ends[j - 1].y) / 2; ends[j - 1].y = mid - 8; ends[j].y = mid + 8; }
      ends.forEach(function (e) { s += '<text class="end" x="' + (W - R + 10) + '" y="' + (e.y + 4) + '">' + e.name + '</text>'; });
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
      tip.innerHTML = '<b>' + dates[i] + '</b>' + series.map(function (se) {
        return se.v[i] == null ? '' : '<br>' + (opt.bars ? '' : '<i style="background:' + se.c + '"></i>') + se.name + ' ' + opt.tip(se.v[i], i); }).join('');
      tip.style.display = 'block';
      var x = X(i), tw = tip.offsetWidth;
      tip.style.left = Math.max(0, Math.min(W - tw, x + 14 + tw > W - R ? x - tw - 14 : x + 14)) + 'px';
    }
    hovers.push(show);
    function move(ev) {
      var r = svg.getBoundingClientRect(), px = ev.clientX - r.left;
      var i = opt.bars ? Math.floor((px - L) / slot) : (n > 1 ? Math.round((px - L) / slot) : 0);
      i = Math.max(0, Math.min(n - 1, i));
      hovers.forEach(function (f) { f(i); });
    }
    svg.addEventListener('pointermove', move); svg.addEventListener('pointerdown', move);
    svg.addEventListener('pointerleave', function () { hovers.forEach(function (f) { f(null); }); });
  }
  function draw() {
    hovers = [];
    var n = D.dates.length, i0 = RANGE && n > RANGE ? n - RANGE : 0, K = krwMode();
    var EQ = seriesIn(D.eq), BEN = D.bench ? seriesIn(D.bench) : null;
    var initial = K ? D.initial * D.fx.first_rate / D.fx.rate : D.initial;
    var dates = D.dates.slice(i0), cut = function (a) { return a.slice(i0); };
    var chg = EQ.map(function (v, i) { return v - (i ? EQ[i - 1] : initial); });
    var chgPct = EQ.map(function (v, i) { var p = i ? EQ[i - 1] : initial; return (v - p) / p; });
    var s1 = [{ name: '가상 계좌', short: '계좌', v: cut(EQ), c: 'var(--s1)' }];
    if (BEN) s1.unshift({ name: 'SPY', v: cut(BEN), c: 'var(--s2)' });
    chart(document.getElementById('c1'), dates, s1, { h: 230, hs: 200, cur: true, ends: true, label: '자산 추이. 자세한 값은 아래 표로 보기에 있습니다.',
      fmt: axisMoney, tip: function (v) { return money(v); }, lines: [{ v: initial, c: 'var(--ink2)', t: '원금', below: true, soft: true }] });
    chart(document.getElementById('c3'), dates, [{ name: '하루 손익', v: cut(chg) }], { h: 150, hs: 130, cur: true, bars: true, ends: true, xaxis: true,
      label: '하루 손익. 전 거래일 대비 자산 변화', fmt: axisMoney, tip: function (v, i) { return signed(v) + ' (' + pct(chgPct[i0 + i]) + ')'; } });
    chart(document.getElementById('c2'), dates, [{ name: '낙폭', v: cut(D.dds), c: 'var(--s1)', area: true, base: 0 }], { h: 220, hs: 180, xaxis: true, zeroTop: true,
      label: '고점 대비 낙폭', fmt: function (t) { return (t * 100).toFixed(0) + '%'; }, tip: function (v) { return pct(v); },
      lines: [{ v: -D.dd_warn, c: 'var(--warn)', t: '경고 −' + (D.dd_warn * 100) + '%' }, { v: -D.dd_halt, c: 'var(--crit)', t: '정지 −' + (D.dd_halt * 100) + '%' }] });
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
    if (t.dataset.tab) return selectTab(t.dataset.tab);
    if (t.dataset.range != null) {
      RANGE = +t.dataset.range;
      app.querySelectorAll('button[data-range]').forEach(function (b) { b.setAttribute('aria-pressed', +b.dataset.range === RANGE); });
      return draw();
    }
    if (t.dataset.cur && t.dataset.cur !== CUR) {
      CUR = t.dataset.cur;
      try { localStorage.setItem('oi-currency', CUR); } catch (e) {}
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
