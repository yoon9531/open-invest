"""가상 계좌 구동 프로그램.

    python -m open_invest.runner run --update        # 시세를 받고, 새로 확정된 날을 처리(매일 한 번)
    python -m open_invest.runner run --update --loop # 켜 둔 채로 30분마다 확인
    python -m open_invest.runner status              # 현재 계좌 상태
    python -m open_invest.runner resume --reason "…" # 낙폭 정지 해제(사람만)
    python -m open_invest.runner export --file f.sql # 계좌 상태를 글자 파일로 내보내기
    python -m open_invest.runner import --file f.sql # 내보낸 파일에서 계좌 상태 되살리기
    python -m open_invest.runner dashboard --file d.html # 성과와 매매 로그 대시보드(HTML 한 장)
    python -m open_invest.runner report --file reports   # 이번 주 주간 리포트(reports/weekly-<월요일>.md)

실제 주문은 나가지 않는다. 장부(state/paper.db)에서만 사고판다.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from open_invest.data import yahoo
from open_invest.data.bars import load_csv_dir
from open_invest.runner.daily import DaySummary, resume, run_days
from open_invest.runner.store import Store, dump_text, load_text
from open_invest.strategy.registry import StrategySpec, load_spec

DEFAULT_STRATEGY = "strategies/trend_basket.yaml"


def needed_symbols(spec: StrategySpec) -> list[str] | None:
    """전략이 쓰는 종목. 전략 파일에 종목 목록이 없으면 None(폴더 전체)."""
    p = spec.params
    syms = list(p.get("symbols") or [])
    for key in ("regime_symbol", "risk_symbol", "safe_symbol", "park_symbol"):
        if p.get(key):
            syms.append(p[key])
    return sorted(set(syms)) or None


def git_commit() -> str:
    """지금 코드의 커밋(짧은 해시). 알 수 없으면 빈 글자."""
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return ""


def symbol_names(path: Path) -> dict[str, dict]:
    """종목 코드 → {"name" 정식 이름, "short" 짧은 한글 이름, "ko" 설명, "why" 담는 이유}(universe/names.csv). 파일이 없으면 빈 사전."""
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["symbol"]: {k: r.get(k) or "" for k in ("name", "short", "ko", "why")} for r in csv.DictReader(f)}


def spy_index(data: str, symbol: str = "SPY") -> dict[str, float] | None:
    """비교선용 종가(날짜 → 값). 기본은 SPY. 시세가 없으면 None."""
    try:
        close = load_csv_dir(data, [symbol]).close[symbol].dropna()
    except Exception:
        return None
    return {str(d.date()): float(v) for d, v in close.items()}


def say(msg: str, log_path: Path | None) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def describe(s: DaySummary) -> list[str]:
    out = [f"[{s.date}] 자산 {s.equity:,.2f} | 현금 {s.cash:,.2f} | 주식 비중 {s.exposure:.0%} | 한도 상태 {s.state}"]
    if s.dividends:
        out.append(f"  배당(세후) {s.dividends:,.2f}")
    for t in s.fills:
        out.append(f"  매도 체결 {t.symbol} {t.qty}주 @ {t.exit_price:,.2f} 손익 {t.pnl:+,.2f} ({t.reason})")
    for e in s.events:
        if e != "dividend":
            out.append(f"  사건: {e}")
    for o in s.orders:
        stop = f", 손절가 {o.stop:,.2f}" if o.stop else ""
        out.append(f"  다음 거래일 주문: {o.side} {o.symbol} {o.qty}주 ({o.reason}{stop})")
    return out


def once(args, spec: StrategySpec, store: Store, log_path: Path) -> None:
    symbols = needed_symbols(spec)
    if args.update:
        failed = yahoo.update(symbols or yahoo.read_universe(args.universe), args.data, log=lambda m: None)
        for f in failed:
            say(f"시세 받기 실패 {f}", log_path)
        if failed:
            say("시세를 다 받지 못해 이번에는 처리하지 않는다.", log_path)
            return
        if not yahoo.update_fx(Path(args.data).parent / "fx"):  # 대시보드의 원화 표시용. 실패해도 처리는 계속한다
            say("환율을 받지 못했다(대시보드의 원화 표시가 이전 환율을 쓰거나 빠진다).", log_path)
    panel = load_csv_dir(args.data, symbols)
    expected = yahoo.last_completed_session()
    latest = str(panel.dates[-1].date())
    if latest < expected:
        say(f"주의: 시세의 마지막 날({latest})이 기대한 날({expected})보다 이르다. 휴장일이 아니면 시세가 오래된 것이다.", log_path)
    days = run_days(spec, panel, store, initial_cash=args.initial_cash, start=args.start,
                    dividends=yahoo.load_dividends(args.data, panel.symbols))
    if not days:
        say(f"새로 처리할 날이 없다(마지막 처리일 {store.get('last_date')}).", log_path)
    for s in days[-5:] if len(days) > 5 else days:
        for line in describe(s):
            say(line, log_path)
    if len(days) > 5:
        say(f"(모두 {len(days)}일 처리, 마지막 5일만 표시)", log_path)
    if days and days[-1].state == "halt":
        say("낙폭 정지 상태다. 원인을 확인한 뒤 resume --reason 으로 풀기 전에는 새로 사지 않는다.", log_path)


def status(store: Store) -> None:
    acct = store.get("account")
    if acct is None:
        print("계좌가 아직 없습니다. run을 먼저 실행하세요.")
        return
    created, curve = store.get("created"), store.equity_curve()
    eq = curve[-1][1]
    g = acct["guard"]
    print(f"전략 {store.get('strategy')} | 시작 {created['first_date']} 원금 {created['initial_cash']:,.2f}")
    print(f"마지막 처리일 {store.get('last_date')} | 자산 {eq:,.2f} ({eq / created['initial_cash'] - 1:+.2%}) | 현금 {acct['cash']:,.2f}")
    print(f"한도 상태 {g['state']} | 고점 대비 낙폭 {g['drawdown']:.1%} | 경고 {g['warn_count']}회, 정지 {g['halt_count']}회")
    print("보유:")
    for s, p in sorted(acct["positions"].items()):
        print(f"  {s} {p['qty']}주, 평균 단가 {p['entry_price']:,.2f}, 손절가 {p['stop']:,.2f}, 매수일 {p['entry_date'][:10]}")
    if not acct["positions"]:
        print("  없음")
    pending = [o for batch in acct["queue"] for o in batch]
    print("다음 거래일 주문:" + ("" if pending else " 없음"))
    for o in pending:
        print(f"  {o['side']} {o['symbol']} {o['qty']}주 ({o['reason']})")
    print("최근 사건:")
    for _, d, k, detail in store.recent("events", 8):
        print(f"  {d} {k} {detail}")


def main() -> None:
    ap = argparse.ArgumentParser(description="가상 계좌 구동 프로그램(실제 주문 없음)")
    ap.add_argument("command", choices=["run", "status", "resume", "export", "import", "dashboard", "report"])
    ap.add_argument("--strategy", default=DEFAULT_STRATEGY)
    ap.add_argument("--data", default="data/daily", help="종목별 일봉 CSV 폴더")
    ap.add_argument("--universe", default="universe/us_large.txt")
    ap.add_argument("--state", default="state/paper.db", help="계좌 상태 저장소")
    ap.add_argument("--initial-cash", type=float, default=10_000.0, help="새 계좌의 시작 금액(달러)")
    ap.add_argument("--start", help="새 계좌의 시작일(기본: 시세의 마지막 날)")
    ap.add_argument("--update", action="store_true", help="처리 전에 시세를 새로 받는다")
    ap.add_argument("--loop", action="store_true", help="끝내지 않고 주기적으로 반복한다")
    ap.add_argument("--interval-min", type=int, default=30)
    ap.add_argument("--reason", default="", help="resume: 정지를 푸는 사유")
    ap.add_argument("--file", help="export/import/dashboard: 파일 경로, report: 리포트를 둘 폴더")
    args = ap.parse_args()

    spec = load_spec(args.strategy)
    state = Path(args.state)
    log_path = state.parent / "runner.log"
    if args.command == "status":
        store = Store(state)
        status(store)
        return
    if args.command == "report":
        from open_invest.runner.report import weekly

        if not args.file:
            sys.exit("--file 에 리포트를 둘 폴더가 필요합니다.")
        try:
            panel = load_csv_dir(args.data, sorted(set(needed_symbols(spec)) | {"SPY"}))
        except Exception:
            panel = None
        made = weekly(Store(state), spy_index(args.data), spec.limits.dd_warn, spec.limits.dd_halt, panel, git_commit())
        if not made:
            sys.exit("계좌가 아직 없습니다.")
        out = Path(args.file) / f"weekly-{made[0]}.md"  # 그 주 월요일 날짜. 주중에는 같은 파일을 덮어쓴다
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(made[1], encoding="utf-8")
        print(f"주간 리포트를 만들었다: {out}")
        return
    if args.command == "dashboard":
        from open_invest.runner.dashboard import build
        from open_invest.runner.explain import explain, load_validation
        from open_invest.runner.report import weekly

        if not args.file:
            sys.exit("--file 이 필요합니다.")
        try:  # 손실 원인을 재는 데 쓰는 시세. 없으면 청산 방식만 표시한다
            syms = needed_symbols(spec)
            panel = load_csv_dir(args.data, sorted(set(syms) | {"SPY"}) if syms else None)
        except Exception:
            panel = None
        store = Store(state)
        fx_dir, curve = Path(args.data).parent / "fx", store.equity_curve()
        fx = yahoo.latest_fx(fx_dir, store.get("last_date"))
        if fx and curve:  # 원화 기준 수익률에 쓰는 시작일과 전 거래일의 환율
            first, prev = yahoo.latest_fx(fx_dir, curve[0][0]), yahoo.latest_fx(fx_dir, curve[-2][0] if len(curve) > 1 else curve[0][0])
            fx["first_rate"], fx["prev_rate"] = (first or fx)["rate"], (prev or fx)["rate"]
            series = yahoo.fx_series(fx_dir, [c[0] for c in curve])  # 원화로 본 자산 추이와 하루 손익용
            if series:
                fx["series"] = series
        made = weekly(store, spy_index(args.data), spec.limits.dd_warn, spec.limits.dd_halt, panel, git_commit())
        Path(args.file).write_text(
            build(store, spy_index(args.data), spec.limits.dd_warn, spec.limits.dd_halt, panel, fx,
                  symbol_names(Path(args.universe).parent / "names.csv"), made[1] if made else None, explain(spec, panel, store.get("last_date"), load_validation(spec)),
                  spy_index(args.data, "QQQ")), encoding="utf-8")
        print(f"대시보드를 만들었다: {args.file}")
        return

    # 한 번에 하나만 돈다. 두 프로그램이 같은 계좌를 동시에 움직이면 장부가 망가진다.
    state.parent.mkdir(parents=True, exist_ok=True)
    lock = open(state.with_suffix(".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("이미 다른 구동 프로그램이 이 계좌로 돌고 있습니다.")

    if args.command in ("export", "import"):
        if not args.file:
            sys.exit("--file 이 필요합니다.")
        dump_text(state, args.file) if args.command == "export" else load_text(args.file, state)
        return
    store = Store(state)
    if args.command == "resume":
        resume(spec, store, args.reason)
        say(f"정지 해제: {args.reason}", log_path)
        return
    say(f"시작: 전략 {spec.name} v{spec.version}, 계좌 {state}, 가상 체결(실제 주문 없음)", log_path)
    while True:
        try:
            once(args, spec, store, log_path)
        except Exception as e:  # 한 번의 실패로 죽지 않는다. 장부는 마지막으로 끝난 날 그대로다
            say(f"오류로 이번 처리를 건너뛴다: {type(e).__name__}: {e}", log_path)
            if not args.loop:
                raise
        if not args.loop:
            break
        time.sleep(args.interval_min * 60)


if __name__ == "__main__":
    main()
