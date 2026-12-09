"""가상 계좌 대시보드: 성과와 매매 로그를 HTML 한 장으로 만든다.

외부 파일을 하나도 불러오지 않는다. 내려받아 브라우저로 열면 그대로 보인다.
자료는 계좌 저장소(Store)에서만 읽는다. 비교선(SPY)은 시작일을 100으로 환산한 값만 받는다.
"""

from __future__ import annotations

import json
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
            dd_warn: float = 0.10, dd_halt: float = 0.15, panel=None, fx: dict | None = None) -> dict | None:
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
    return {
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
        "fx": fx,  # {"date", "rate"}: 원화 표시에 쓰는 원/달러 환율. 없으면 달러로만 보인다
        "positions": positions,
        "losses": diagnose(trades, positions, curve[-1][0], initial, panel),
        "pending": [o for batch in acct["queue"] for o in batch],
        "trades": trades,
        "trade_stats": {
            "n": len(trades), "wins": len(wins), "total": sum(t["pnl"] for t in trades),
            "avg": sum(t["pnl"] for t in trades) / len(trades) if trades else 0.0,
        },
        "orders": [dict(zip(("date", "symbol", "side", "qty", "reason", "stop"), r[1:])) for r in _rows(store, "orders")],
        "events": [{"date": r[1], "kind": EVENT_NAMES.get(r[2], r[2]), "detail": r[3]} for r in _rows(store, "events")],
    }


def build(store: Store, benchmark: dict[str, float] | None = None,
          dd_warn: float = 0.10, dd_halt: float = 0.15, panel=None, fx: dict | None = None) -> str:
    data = collect(store, benchmark, dd_warn, dd_halt, panel, fx)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return TEMPLATE.replace("__DATA__", payload)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>가상 계좌 대시보드</title>
<meta name="claude:search" content="자동매매 프로그램의 가상 계좌 대시보드. 자산 곡선과 낙폭, 현재 보유 종목, 다음 거래일 주문, 청산된 거래의 손익, 주문과 사건 기록, 월별 수익률을 한 화면에서 확인한다. 실제 주문이 아닌 가상 체결 결과이며 밝은 화면과 어두운 화면을 모두 지원한다.">
<style>
:root {
  /* 배치: 요약 타일 → 자산·낙폭 차트 → 보유·주문 → 매매 로그 → 손실 원인 → 주문·사건 → 월별 수익률 */
  --plane: #f9f9f9; --surface: #ffffff; --ink: #191919; --ink2: #666666;
  --grid: #e7e7e7; --axis: #c2c2c2; --border: rgba(11,11,11,0.10);
  --s1: #257de0; --s2: #f47230; --fill1: rgba(37,125,224,0.12);
  --good: #0aac23; --warn: #fbb315; --crit: #dc3c3d; --up: #006c10; --down: #b3262b;
  --font: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", "Noto Sans KR", "Segoe UI", sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --plane: #0b0b0b; --surface: #191919; --ink: #efefef; --ink2: #9c9c9c;
    --grid: #303030; --axis: #474747; --border: rgba(255,255,255,0.10);
    --s1: #338ced; --s2: #e76624; --fill1: rgba(51,140,237,0.16);
    --up: #53c556; --down: #eb6263;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --plane: #0b0b0b; --surface: #191919; --ink: #efefef; --ink2: #9c9c9c;
  --grid: #303030; --axis: #474747; --border: rgba(255,255,255,0.10);
  --s1: #338ced; --s2: #e76624; --fill1: rgba(51,140,237,0.16);
  --up: #53c556; --down: #eb6263;
}
* { box-sizing: border-box; }
html, body { margin: 0; }
body { background: var(--plane); color: var(--ink); font: 14px/1.5 var(--font); font-variant-numeric: tabular-nums; }
main { max-width: 1080px; margin: 0 auto; padding: 24px 16px 48px; display: flex; flex-direction: column; gap: 16px; }
header { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 16px; }
.cur { margin-left: auto; display: inline-flex; border: 1px solid var(--axis); border-radius: 8px; overflow: hidden; align-self: center; }
.cur button { font: 600 13px var(--font); padding: 6px 14px; border: 0; background: transparent; color: var(--ink2); cursor: pointer; }
.cur button[aria-pressed="true"] { background: var(--ink); color: var(--surface); }
.cur button:focus-visible { outline: 2px solid var(--s1); outline-offset: -2px; }
h1 { font-size: 20px; margin: 0; }
h2 { font-size: 15px; margin: 0 0 10px; }
.sub { color: var(--ink2); font-size: 13px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 16px; min-width: 0; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }
.tile .k { color: var(--ink2); font-size: 12px; }
.tile .v { font-size: 22px; font-weight: 650; line-height: 1.25; }
.tile .n { color: var(--ink2); font-size: 12px; }
.hero { display: flex; flex-wrap: wrap; gap: 24px 56px; align-items: center; align-content: center; min-height: 260px; padding: 28px 32px; }
.hero .k { color: var(--ink2); font-size: 15px; font-weight: 600; }
.hero .v { font-size: clamp(38px, 7.6vw, 76px); font-weight: 700; line-height: 1.1; letter-spacing: -0.02em; white-space: nowrap; }
.hero .n { color: var(--ink2); font-size: 15px; margin-top: 6px; }
.hero .arrow { font-size: 0.5em; vertical-align: 0.25em; margin-right: 0.15em; }
.two { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }
.pill { display: inline-flex; align-items: center; gap: 6px; padding: 2px 10px; border-radius: 999px; border: 1px solid var(--border); font-size: 13px; font-weight: 600; }
.pill i { width: 9px; height: 9px; border-radius: 50%; display: inline-block; }
.up { color: var(--up); } .down { color: var(--down); }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { padding: 6px 10px; text-align: right; white-space: nowrap; border-bottom: 1px solid var(--grid); }
th { color: var(--ink2); font-weight: 500; }
th:first-child, td:first-child, .left th, .left td { text-align: left; }
tr:last-child td { border-bottom: 0; }
.empty { color: var(--ink2); padding: 8px 0; }
.tag { display: inline-block; border: 1px solid var(--border); border-radius: 4px; padding: 0 6px; margin-right: 4px; font-size: 12px; color: var(--ink2); }
.wrap td:last-child { white-space: normal; min-width: 260px; }
h3 { font-size: 13px; margin: 14px 0 6px; color: var(--ink2); font-weight: 600; }
.legend { display: flex; flex-wrap: wrap; gap: 14px; color: var(--ink2); font-size: 12px; margin-bottom: 4px; }
.legend i { display: inline-block; width: 14px; height: 2px; vertical-align: middle; margin-right: 6px; }
.chart { position: relative; }
svg { display: block; width: 100%; height: auto; overflow: visible; }
svg text { fill: var(--ink2); font: 11px var(--font); }
.tip { position: absolute; pointer-events: none; background: var(--surface); border: 1px solid var(--border); border-radius: 6px;
  padding: 6px 8px; font-size: 12px; box-shadow: 0 2px 8px rgba(0,0,0,.15); white-space: nowrap; display: none; }
.months { display: flex; flex-wrap: wrap; gap: 8px; }
.months > div { border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; min-width: 84px; }
.months .k { color: var(--ink2); font-size: 12px; }
footer { color: var(--ink2); font-size: 12px; }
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
  function pct(x, d) { return x == null ? '–' : (x > 0 ? '+' : '') + (x * 100).toFixed(d == null ? 2 : d) + '%'; }
  function signed(x) { return x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + money(Math.abs(x)); }
  function cls(x) { return x > 0 ? 'up' : x < 0 ? 'down' : ''; }
  if (!D) { app.innerHTML = '<div class="card">계좌가 아직 없습니다. 구동 프로그램을 먼저 실행하세요.</div>'; return; }

  function render() {
  var STATE = { normal: ['정상', 'var(--good)'], warn: ['경고: 낙폭 ' + (D.dd_warn * 100) + '% 초과', 'var(--warn)'], halt: ['정지: 사람이 풀어야 재개', 'var(--crit)'] };
  var st = STATE[D.state] || [D.state, 'var(--ink2)'];
  var h = '';
  h += '<header><h1>가상 계좌 대시보드</h1><span class="sub">전략 ' + esc(D.strategy.name) + ' v' + esc(D.strategy.version) +
    ' · 시작 ' + D.first_date + ' · 마지막 처리일 ' + D.last_date + ' · 실제 주문 없음(가상 체결)</span>' +
    (D.fx ? '<span class="cur" role="group" aria-label="표시 통화"><button type="button" data-cur="KRW" aria-pressed="' + (CUR === 'KRW') + '">원화 ₩</button>' +
      '<button type="button" data-cur="USD" aria-pressed="' + (CUR === 'USD') + '">달러 $</button></span>' : '') + '</header>';

  var arrow = D.day_ret > 0 ? '<span class="arrow">▲</span>' : D.day_ret < 0 ? '<span class="arrow">▼</span>' : '';
  h += '<section class="card hero"><div><div class="k">현재 금액</div><div class="v">' + money(D.equity) + '</div>' +
    '<div class="n">원금 ' + money(D.initial) + ' · 누적 <span class="' + cls(D.ret) + '">' + pct(D.ret) + '</span></div></div>' +
    '<div><div class="k">금일 수익률 <span style="font-weight:400">(' + D.last_date + ' 마감 기준)</span></div>' +
    '<div class="v ' + cls(D.day_ret) + '">' + arrow + pct(D.day_ret).replace(/^[+-]/, '') + '</div>' +
    '<div class="n"><span class="' + cls(D.day_pnl) + '">' + signed(D.day_pnl) + '</span> · 전 거래일 ' + money(D.prev_equity) + '</div></div></section>';

  h += '<section class="tiles">' +
    tile('누적 수익률', '<span class="' + cls(D.ret) + '">' + pct(D.ret) + '</span>', D.bench_ret == null ? '' : '같은 기간 SPY ' + pct(D.bench_ret)) +
    tile('고점 대비 낙폭', pct(D.dd), '최대 ' + pct(D.max_dd) + ' · 정지선 −' + (D.dd_halt * 100) + '%') +
    tile('주식 비중', (D.exposure * 100).toFixed(0) + '%', '현금 ' + money(D.cash)) +
    tile('한도 상태', '<span class="pill"><i style="background:' + st[1] + '"></i>' + st[0] + '</span>', '경고 ' + D.warn_count + '회 · 정지 ' + D.halt_count + '회') +
    '</section>';
  function tile(k, v, n) { return '<div class="card tile"><div class="k">' + k + '</div><div class="v">' + v + '</div><div class="n">' + (n || '&nbsp;') + '</div></div>'; }

  h += '<section class="card"><h2>자산 추이</h2><div class="legend"><span><i style="background:var(--s1)"></i>가상 계좌</span>' +
    (D.bench ? '<span><i style="background:var(--s2)"></i>SPY를 시작일에 같은 금액으로 샀을 때</span>' : '') + '</div><div class="chart" id="c1"></div></section>';
  h += '<section class="card"><h2>고점 대비 낙폭</h2><div class="chart" id="c2"></div></section>';

  h += '<section class="two"><div class="card"><h2>현재 보유</h2>' + table(
    ['종목', '수량', '평균 단가', '현재가', '평가액', '평가 손익', '손절가', '매수일'],
    D.positions.map(function (p) { return [esc(p.symbol), p.qty, money(p.entry), money(p.mark), money(p.value),
      '<span class="' + cls(p.pnl) + '">' + signed(p.pnl) + '</span>', p.stop ? money(p.stop) : '–', p.since]; }), '보유 종목이 없습니다.') + '</div>' +
    '<div class="card"><h2>다음 거래일 주문</h2>' + table(['종목', '방향', '수량', '사유'],
    D.pending.map(function (o) { return [esc(o.symbol), side(o.side), o.qty, esc(o.reason)]; }), '대기 중인 주문이 없습니다.') + '</div></section>';
  function side(s) { var k = String(s).toLowerCase(); return k === 'buy' ? '매수' : k === 'sell' ? '매도' : esc(s); }

  var ts = D.trade_stats;
  h += '<section class="card"><h2>매매 로그(청산된 거래)</h2><div class="sub" style="margin-bottom:8px">' +
    (ts.n ? '거래 ' + ts.n + '건 · 이익 ' + ts.wins + '건(' + (ts.wins / ts.n * 100).toFixed(0) + '%) · 손익 합계 <span class="' + cls(ts.total) + '">' + signed(ts.total) +
      '</span> · 건당 평균 <span class="' + cls(ts.avg) + '">' + signed(ts.avg) + '</span>' : '아직 청산된 거래가 없습니다.') + '</div>' +
    table(['종목', '매수일', '매도일', '수량', '매수가', '매도가', '손익', '수익률', '사유'],
      D.trades.slice().reverse().map(function (t) { return [esc(t.symbol), t.entry_date, t.exit_date, t.qty, money(t.entry), money(t.exit),
        '<span class="' + cls(t.pnl) + '">' + signed(t.pnl) + '</span>', pct(t.exit / t.entry - 1), esc(t.reason)]; }), '') + '</section>';

  var Ls = D.losses, tags = function (a) { return a.map(function (x) { return '<span class="tag">' + esc(x) + '</span>'; }).join(''); };
  h += '<section class="card left wrap"><h2>손실 원인 정리</h2>';
  if (!Ls.closed.length && !Ls.held.length) h += '<div class="empty">손실로 끝난 거래도, 평가 손실 중인 보유도 없습니다.</div>';
  else {
    h += '<div class="sub">손실로 끝난 거래 ' + Ls.closed.length + '건, 합계 <span class="' + cls(Ls.total) + '">' + signed(Ls.total) + '</span>. 원인은 가격 자료로 잰 사실에 따라 자동으로 붙입니다' +
      (Ls.has_prices ? '' : '(시세가 없어 청산 방식만 표시)') + '. 새 규칙의 후보일 뿐이며, 규칙으로 넣으려면 검증 기준을 통과해야 합니다.</div>';
    if (Ls.summary.length) h += '<h3>원인별 합계</h3>' + table(['대표 원인', '건수', '손익', '살펴볼 점'], Ls.summary.map(function (x) {
      return [esc(x.cause), x.n, '<span class="down">' + signed(x.pnl) + '</span>', esc(x.hint)]; }), '');
    if (Ls.closed.length) h += '<h3>손실 거래</h3>' + table(['종목', '매도일', '손익', '원금 대비', '원인', '경위'], Ls.closed.map(function (x) {
      return [esc(x.symbol), x.exit_date, '<span class="down">' + signed(x.pnl) + '</span>', pct(x.impact), tags(x.tags), esc(x.text)]; }), '');
    if (Ls.held.length) h += '<h3>평가 손실 중인 보유</h3>' + table(['종목', '평가 손익', '원인', '경위'], Ls.held.map(function (x) {
      return [esc(x.symbol), '<span class="down">' + signed(x.pnl) + '</span>', tags(x.tags) || '–', esc(x.text)]; }), '');
  }
  h += '</section>';

  h += '<section class="two"><div class="card"><h2>주문 기록</h2>' + table(['판단일', '종목', '방향', '수량', '사유'],
    D.orders.slice().reverse().map(function (o) { return [o.date, esc(o.symbol), side(o.side), o.qty, esc(o.reason)]; }), '주문이 아직 없습니다.') + '</div>' +
    '<div class="card left"><h2>사건 기록</h2>' + table(['날짜', '사건', '내용'],
    D.events.slice().reverse().map(function (e) { return [e.date, esc(e.kind), esc(e.detail)]; }), '사건이 없습니다.') + '</div></section>';

  h += '<section class="card"><h2>월별 수익률</h2><div class="months">' + D.months.map(function (m) {
    return '<div><div class="k">' + m[0] + '</div><div class="' + cls(m[1]) + '">' + pct(m[1]) + '</div></div>'; }).join('') + '</div></section>';
  h += '<footer>만든 시각 ' + D.generated + (D.fx ? ' · 원화는 모든 금액에 ' + D.fx.date + ' 환율(1달러 = ' + D.fx.rate.toLocaleString('en-US', { maximumFractionDigits: 2 }) + '원)을 똑같이 적용한 값이며 수익률은 달러 기준입니다' : '') + ' · 가상 체결 결과이며 실제 계좌가 아닙니다. 배당은 근사로 반영합니다.</footer>';
  app.innerHTML = h;

  function table(head, rows, empty) {
    if (!rows.length) return empty ? '<div class="empty">' + empty + '</div>' : '';
    return '<div class="scroll"><table><thead><tr>' + head.map(function (x) { return '<th>' + x + '</th>'; }).join('') + '</tr></thead><tbody>' +
      rows.map(function (r) { return '<tr>' + r.map(function (c) { return '<td>' + c + '</td>'; }).join('') + '</tr>'; }).join('') + '</tbody></table></div>';
  }

  // ---- 차트 ----
  function ticks(lo, hi, n) {
    var span = hi - lo || 1, step = Math.pow(10, Math.floor(Math.log10(span / n))), e = span / n / step;
    step *= e >= 5 ? 10 : e >= 2 ? 5 : e >= 1 ? 2 : 1;
    var out = [], t = Math.ceil(lo / step) * step;
    for (; t <= hi + 1e-9; t += step) out.push(Math.abs(t) < 1e-12 ? 0 : t);
    return out;
  }
  function chart(el, series, opt) {
    var W = 1000, H = opt.h, L = 64, R = 16, T = 10, B = 24, n = D.dates.length;
    var vals = []; series.forEach(function (s) { s.v.forEach(function (x) { if (x != null) vals.push(x); }); });
    (opt.lines || []).forEach(function (l) { vals.push(l.v); });
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    if (opt.zeroTop) hi = 0;
    var pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.02 || 1; lo -= pad; if (!opt.zeroTop) hi += pad;
    var X = function (i) { return L + (n > 1 ? i / (n - 1) : 0.5) * (W - L - R); };
    var Y = function (v) { return T + (hi - v) / (hi - lo) * (H - T - B); };
    var s = '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + opt.label + '">';
    var k = opt.cur && CUR === 'KRW' ? D.fx.rate : 1;  // 눈금은 표시 통화에서 딱 떨어지는 값으로 잡는다
    ticks(lo * k, hi * k, 4).forEach(function (tk) {
      var t = tk / k;
      s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(t) + '" y2="' + Y(t) + '" stroke="var(--grid)"/>' +
        '<text x="' + (L - 8) + '" y="' + (Y(t) + 4) + '" text-anchor="end">' + opt.fmt(t) + '</text>';
    });
    var xt = n > 1 ? [0, Math.round((n - 1) / 2), n - 1] : [0];
    xt.forEach(function (i, k) { s += '<text x="' + X(i) + '" y="' + (H - 6) + '" text-anchor="' + (n === 1 ? 'middle' : k === 0 ? 'start' : k === xt.length - 1 ? 'end' : 'middle') + '">' + D.dates[i] + '</text>'; });
    (opt.lines || []).forEach(function (l) {
      s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(l.v) + '" y2="' + Y(l.v) + '" stroke="' + l.c + '" stroke-dasharray="5 4" stroke-width="1.5"/>' +
        '<text x="' + (W - R) + '" y="' + (Y(l.v) - 5) + '" text-anchor="end">' + l.t + '</text>';
    });
    series.forEach(function (se) {
      var pts = []; se.v.forEach(function (v, i) { if (v != null) pts.push([X(i), Y(v)]); });
      if (!pts.length) return;
      if (se.area && pts.length > 1) s += '<path d="M' + pts.map(function (p) { return p.join(','); }).join('L') + 'L' + pts[pts.length - 1][0] + ',' + Y(se.base) + 'L' + pts[0][0] + ',' + Y(se.base) + 'Z" fill="var(--fill1)"/>';
      if (pts.length > 1) s += '<path d="M' + pts.map(function (p) { return p.join(','); }).join('L') + '" fill="none" stroke="' + se.c + '" stroke-width="2" stroke-linejoin="round"/>';
      var e = pts[pts.length - 1];
      s += '<circle cx="' + e[0] + '" cy="' + e[1] + '" r="4" fill="' + se.c + '" stroke="var(--surface)" stroke-width="2"/>';
    });
    s += '<line class="cross" y1="' + T + '" y2="' + (H - B) + '" stroke="var(--axis)" style="display:none"/></svg><div class="tip"></div>';
    el.innerHTML = s;
    var svg = el.querySelector('svg'), cross = el.querySelector('.cross'), tip = el.querySelector('.tip');
    function move(ev) {
      var r = svg.getBoundingClientRect(), px = (ev.clientX - r.left) / r.width * W;
      var i = Math.max(0, Math.min(n - 1, Math.round((px - L) / (W - L - R) * (n - 1) || 0)));
      cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.style.display = '';
      tip.innerHTML = '<b>' + D.dates[i] + '</b>' + series.map(function (se) {
        return se.v[i] == null ? '' : '<br><i style="display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;background:' + se.c + '"></i>' + se.name + ' ' + opt.tip(se.v[i]); }).join('');
      tip.style.display = 'block';
      var x = X(i) / W * r.width, tw = tip.offsetWidth;
      tip.style.left = Math.max(0, Math.min(r.width - tw, x + 12 + tw > r.width ? x - tw - 12 : x + 12)) + 'px'; tip.style.top = '4px';
    }
    svg.addEventListener('pointermove', move); svg.addEventListener('pointerdown', move);
    svg.addEventListener('pointerleave', function () { cross.style.display = 'none'; tip.style.display = 'none'; });
  }
  var s1 = [{ name: '가상 계좌', v: D.eq, c: 'var(--s1)' }];
  if (D.bench) s1.unshift({ name: 'SPY', v: D.bench, c: 'var(--s2)' });
  chart(document.getElementById('c1'), s1, { h: 300, label: '자산 추이', cur: true, fmt: function (t) { return money(t, true); }, tip: function (v) { return money(v); },
    lines: [{ v: D.initial, c: 'var(--axis)', t: '원금' }] });
  chart(document.getElementById('c2'), [{ name: '낙폭', v: D.dds, c: 'var(--s1)', area: true, base: 0 }], { h: 200, label: '고점 대비 낙폭', zeroTop: true,
    fmt: function (t) { return (t * 100).toFixed(0) + '%'; }, tip: function (v) { return (v * 100).toFixed(2) + '%'; },
    lines: [{ v: -D.dd_warn, c: 'var(--warn)', t: '경고 −' + (D.dd_warn * 100) + '%' }, { v: -D.dd_halt, c: 'var(--crit)', t: '정지 −' + (D.dd_halt * 100) + '%' }] });
  }
  app.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('button[data-cur]');
    if (!b || b.dataset.cur === CUR) return;
    CUR = b.dataset.cur;
    try { localStorage.setItem('oi-currency', CUR); } catch (e) {}
    render();
    var again = app.querySelector('button[data-cur="' + CUR + '"]'); if (again) again.focus();
  });
  render();
})();
</script>
</body>
</html>
"""
