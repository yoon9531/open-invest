"""가상 계좌 주간 리포트: 한 주의 성과, 거래, 한도 상태를 글자 파일(Markdown) 한 장으로 만든다.

수익률은 비율로만 적는다(금액 없음). 자료는 계좌 저장소(Store)에서만 읽는다.
한 주의 수익률은 잡음이다. 이 리포트로 볼 것은 실행과 한도 상태이고, 전략 판단은 거래가 30건 이상 쌓인 뒤에 한다.
"""

from __future__ import annotations

from datetime import date, timedelta

from open_invest.runner.diagnosis import diagnose
from open_invest.runner.store import Store

EXIT_NAMES = {"stop": "손절", "risk_halt": "낙폭 정지", "risk_warn_halve": "낙폭 경고 축소"}
MIN_TRADES = 30  # 전략을 판단하기에 필요한 거래 수


def _pct(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x * 100:+.{digits}f}%"


def _max_dd(values: list[float]) -> float:
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


def _r_multiple(trade: dict, orders: list[dict]) -> float | None:
    """거래 손익 ÷ 진입 때 감수한 위험(진입가 − 처음 손절가) × 수량. 손절가가 없으면 None."""
    buys = [o for o in orders if o["symbol"] == trade["symbol"] and o["side"].lower() == "buy"
            and o["date"] < trade["entry_date"] and o["stop"]]
    if not buys:
        return None
    risk = (trade["entry"] - buys[-1]["stop"]) * trade["qty"]
    return trade["pnl"] / risk if risk > 0 else None


def weekly(store: Store, benchmark: dict[str, float] | None = None, dd_warn: float = 0.10, dd_halt: float = 0.15,
           panel=None, commit: str = "") -> tuple[str, str] | None:
    """마지막 처리일이 든 주(월~금)의 리포트. (그 주 월요일, 본문)을 돌려준다. 계좌가 없으면 None."""
    curve, created, acct = store.equity_curve(), store.get("created"), store.get("account")
    if not curve or not created or not acct:
        return None
    initial, last = created["initial_cash"], curve[-1][0]
    monday = date.fromisoformat(last) - timedelta(days=date.fromisoformat(last).weekday())
    start = monday.isoformat()
    week = [c for c in curve if c[0] >= start]
    before = [c for c in curve if c[0] < start]
    base = before[-1][1] if before else initial  # 이번 주가 시작하기 전의 자산

    eq_all = [initial] + [c[1] for c in curve]
    dd_now = curve[-1][1] / max(eq_all) - 1
    rows = [
        ("수익률", week[-1][1] / base - 1, curve[-1][1] / initial - 1),
        ("최대 낙폭", _max_dd([base] + [c[1] for c in week]), _max_dd(eq_all)),
        ("현재 낙폭", None, dd_now),
    ]
    spy_week = spy_all = spy_dd = None
    if benchmark:
        closes = [(d, benchmark[d]) for d, *_ in curve if d in benchmark]
        if closes and closes[0][0] == curve[0][0]:
            spy_all, spy_dd = closes[-1][1] / closes[0][1] - 1, _max_dd([v for _, v in closes])
            prev = [v for d, v in closes if d < start]
            if prev:
                spy_week = closes[-1][1] / prev[-1] - 1
    exp_week = sum(c[3] for c in week) / len(week)
    exp_all = sum(c[3] for c in curve) / len(curve)

    trades = [dict(zip(("symbol", "entry_date", "exit_date", "qty", "entry", "exit", "pnl", "reason"), r[1:]))
              for r in store.recent("trades", 10**9)]
    for t in trades:
        t["entry_date"], t["exit_date"] = str(t["entry_date"])[:10], str(t["exit_date"])[:10]
    orders = [dict(zip(("date", "symbol", "side", "qty", "reason", "stop"), r[1:])) for r in store.recent("orders", 10**9)]
    events = [(r[1], r[2], r[3]) for r in store.recent("events", 10**9)]
    w_orders = [o for o in orders if o["date"] >= start]
    w_closed = [t for t in trades if t["exit_date"] >= start]
    w_events = [e for e in events if e[0] >= start]
    count = lambda kind, rows=w_events: sum(e[1] == kind for e in rows)  # noqa: E731

    exits: dict[str, int] = {}
    for t in w_closed:
        name = EXIT_NAMES.get(t["reason"], "전략 규칙")
        exits[name] = exits.get(name, 0) + 1
    rs = [(t, _r_multiple(t, orders)) for t in w_closed]
    rvals = [r for _, r in rs if r is not None]
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [-t["pnl"] for t in trades if t["pnl"] < 0]

    marks = store.get("last_marks") or {}
    equity = curve[-1][1]
    risk_open, biggest, near = 0.0, ("", 0.0), []
    for s, p in sorted(acct["positions"].items()):
        mark = marks.get(s)
        if not mark:
            continue
        weight = mark * p["qty"] / equity
        biggest = max(biggest, (s, weight), key=lambda x: x[1])
        if p.get("stop"):
            risk_open += max(0.0, mark - p["stop"]) * p["qty"] / equity
            if mark / p["stop"] - 1 < 0.05:
                near.append(f"{s}(손절가까지 {_pct(p['stop'] / mark - 1, 1)})")

    # 결론: 정지면 조치 필요, 경고·한도 발동·1.5R을 넘는 손실이 있으면 주의
    state, notes = acct["guard"]["state"], []
    big_losses = [f"{t['symbol']} {r:+.1f}R" for t, r in rs if r is not None and r < -1.5]
    if state == "halt" or dd_now <= -dd_halt:
        verdict = f"조치 필요 — 낙폭 {_pct(dd_now)}로 정지 상태다. 재개는 사람이 정한다."
    elif state == "warn" or count("warn") or count("daily_loss_limit") or big_losses:
        why = []
        if state == "warn" or count("warn"):
            why.append(f"낙폭 경고(현재 낙폭 {_pct(dd_now)})")
        if count("daily_loss_limit"):
            why.append(f"일일 손실 한도 발동 {count('daily_loss_limit')}회")
        if big_losses:
            why.append("계획한 위험을 크게 넘는 손실 " + ", ".join(big_losses))
        verdict = "주의 — " + ", ".join(why) + "."
    else:
        verdict = f"정상 — 한도 발동이 없고 현재 낙폭은 {_pct(dd_now)}다."

    if big_losses:
        notes.append("손절 계획(−1R)을 크게 벗어난 손실: " + ", ".join(big_losses) + ". 갭 하락이나 체결 문제인지 확인한다.")
    diag = diagnose(w_closed, [], last, initial, panel)
    for x in diag["closed"]:
        notes.append(f"{x['symbol']} 손실({_pct(x['impact'])}, 원금 대비): {x['primary']}. {x['text']}")
    for d, kind, detail in w_events:
        if kind in ("strategy_changed", "resume", "halt", "warn"):
            notes.append(f"{d} {kind}: {detail}".rstrip(": "))

    ahead = [f"대기 주문: {o['symbol']} {'매수' if o['side'].lower() == 'buy' else '매도'} {o['qty']}주" for b in acct["queue"] for o in b]
    if near:
        ahead.append("손절가에 가까운 보유: " + ", ".join(near))
    if dd_now <= -dd_warn * 0.8:
        ahead.append(f"낙폭이 경고선(−{dd_warn:.0%})에 가깝다.")
    if len(trades) < MIN_TRADES:
        ahead.append(f"누적 청산 {len(trades)}건. 전략 판단은 {MIN_TRADES}건 이상 쌓인 뒤에 한다.")

    strat = store.get("strategy") or {}
    days = f"{week[0][0]} ~ {week[-1][0]}" if len(week) > 1 else week[0][0]
    out = [
        f"# 주간 리포트 {days}", "",
        f"전략 {strat.get('name', '?')} v{strat.get('version', '?')}" + (f" (커밋 {commit})" if commit else "") +
        f" · 단계: 가상 계좌 · 거래일 {len(week)}일 · 운용 시작 {created['first_date']}", "",
        "## 한 줄 결론", verdict, "",
        "## 성과", "| | 이번 주 | 운용 시작 이후 | 같은 기간 SPY |", "|---|---|---|---|",
        f"| 수익률 | {_pct(rows[0][1])} | {_pct(rows[0][2])} | {_pct(spy_all)} (이번 주 {_pct(spy_week)}) |",
        f"| 최대 낙폭 | {_pct(rows[1][1])} | {_pct(rows[1][2])} | {_pct(spy_dd)} |",
        f"| 현재 낙폭 | - | {_pct(dd_now)} | - |",
        f"| 평균 노출도 | {exp_week:.0%} | {exp_all:.0%} | 100% |", "",
        "## 거래",
        f"- 주문 판단: 매수 {sum(o['side'].lower() == 'buy' for o in w_orders)}건, 매도 {sum(o['side'].lower() == 'sell' for o in w_orders)}건",
        f"- 청산 {len(w_closed)}건" + (" (" + " / ".join(f"{k} {v}" for k, v in exits.items()) + ")" if exits else ""),
        "- 청산 거래의 R 배수: " + (f"평균 {sum(rvals) / len(rvals):+.2f}, 최고 {max(rvals):+.2f}, 최저 {min(rvals):+.2f}" if rvals else "해당 없음"),
        "- 누적: " + (f"청산 {len(trades)}건, 승률 {len(wins) / len(trades):.0%}"
                    + (f", 손익비 {(sum(wins) / len(wins)) / (sum(losses) / len(losses)):.2f}" if wins and losses else "")
                    if trades else "청산된 거래 없음"), "",
        "## 실행 품질",
        "- 가상 체결이다. 다음 거래일 시가에 비용 모델의 가정 슬리피지를 적용해 체결한 것으로 본다. 실제 슬리피지, 미체결, 장부 대조는 실계좌 단계에서 잰다.",
        f"- 처리한 거래일 {len(week)}일(이번 주), 마지막 처리일 {last}", "",
        "## 위험 한도",
        f"- 이번 주: 일일 손실 한도 발동 {count('daily_loss_limit')}회, 낙폭 경고 {count('warn')}회, 정지 {count('halt')}회",
        f"- 누적: 경고 {acct['guard']['warn_count']}회, 정지 {acct['guard']['halt_count']}회 · 현재 상태 {state}",
        f"- 현재 위험 열(보유 종목의 손절까지 거리 합): 계좌의 {risk_open:.1%}",
        "- 가장 큰 포지션 비중: " + (f"{biggest[0]} {biggest[1]:.1%}" if biggest[0] else "보유 없음"), "",
        "## 눈에 띄는 것", *([f"- {n}" for n in notes] or ["없음"]), "",
        "## 다음 주에 볼 것", *([f"- {a}" for a in ahead] or ["없음"]), "",
    ]
    return start, "\n".join(out)
