"""백테스트 실행과 검증 리포트.

    python -m open_invest.backtest.run --data data/daily
    python -m open_invest.backtest.run --data data/daily --baseline-ref main
    python -m open_invest.backtest.run --synthetic
"""

from __future__ import annotations

import argparse
import subprocess

import pandas as pd
from pathlib import Path

from open_invest.backtest.engine import NO_LIMITS, run_backtest
from open_invest.backtest import robustness as rb
from open_invest.backtest.metrics import TRADING_DAYS, summarize
from open_invest.backtest.walkforward import WalkForwardResult, make_windows, walk_forward
from open_invest.data.bars import FIELDS, Panel, load_csv_dir
from open_invest.data.synthetic import make_synthetic_panel
from open_invest.strategy.registry import StrategySpec, load_spec, parse_spec
from open_invest.strategy.trend_momentum import BuyAndHold

DEFAULT_STRATEGY = "strategies/trend_basket.yaml"

ROWS = [
    ("연평균 수익률(CAGR)", "cagr", "pct"),
    ("변동성", "volatility", "pct"),
    ("최대 낙폭", "max_drawdown", "pct"),
    ("칼마 지수", "calmar", "num"),
    ("샤프 지수", "sharpe", "num"),
    ("평균 노출도", "avg_exposure", "pct"),
    ("연 회전율", "turnover", "num"),
    ("연 거래 수", "trades_per_year", "num"),
    ("승률", "win_rate", "pct"),
    ("손익비", "payoff", "num"),
    ("낙폭 경고 횟수", "warn_count", "int"),
    ("낙폭 정지 횟수", "halt_count", "int"),
]


def _fmt(v, kind):
    if v is None:
        return "-"
    if kind == "pct":
        return f"{v * 100:.1f}%"
    return f"{v:.0f}" if kind == "int" else f"{v:.2f}"


def _table(columns: dict[str, dict]) -> str:
    names = list(columns)
    lines = ["| 지표 | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for label, key, kind in ROWS:
        lines.append(f"| {label} | " + " | ".join(_fmt(columns[n].get(key), kind) for n in names) + " |")
    return "\n".join(lines)


def _wf_summary(wf: WalkForwardResult) -> dict:
    s = summarize(wf.equity, wf.trades, wf.traded_notional, wf.exposure)
    s["warn_count"], s["halt_count"] = wf.warn_count, wf.halt_count
    return s


JUDGE_START = "2005-01-01"  # 판정 구간의 시작. 표본 외 계좌를 이 무렵부터 새로 시작한다(성윤님 결정, 2026-12-10)
SUB_START = "2020-01-01"  # 이 날짜 이후 구간은 참고용으로 따로 보여 준다. 통과 기준에는 넣지 않는다
WF = dict(warmup=TRADING_DAYS, train_days=3 * TRADING_DAYS, test_days=TRADING_DAYS)


def judge_panel(panel: Panel, start: str = JUDGE_START) -> Panel:
    """첫 시험 구간이 start 무렵에 시작하도록 앞쪽 자료를 잘라 낸다.

    지표 계산 1년과 조정 3년은 start 앞의 자료로 채운다. 자료가 그만큼 없으면 그대로 돌려준다.
    """
    need = WF["warmup"] + WF["train_days"]
    i = int(panel.dates.searchsorted(pd.Timestamp(start)))
    if i <= need or i >= len(panel.dates):
        return panel
    return Panel(*(getattr(panel, f).iloc[i - need:] for f in FIELDS))


def _slice_summary(equity, trades, exposure, start) -> dict:
    eq = equity[equity.index >= start]
    tr = [t for t in trades if t.exit_date >= start]
    ex = exposure[exposure.index >= start] if exposure is not None else None
    return summarize(eq, tr, 0.0, ex)


def evaluate(
    panel: Panel,
    spec: StrategySpec,
    holdout_days: int = TRADING_DAYS,
    baseline: StrategySpec | None = None,
    robustness: bool = False,
    n_trials: int | None = None,
) -> dict:
    """워크포워드 표본 외 성과, 비용 2배 시험, SPY 단순 보유를 같은 구간에서 비교한다.

    판정 구간은 JUDGE_START 이후다(judge_panel). SUB_START 이후 구간은 참고용으로만 보여 준다.

    마지막 holdout_days는 최종 확인 기간으로 떼어 두고 여기서는 쓰지 않는다.
    baseline을 주면 변경 전 전략을 같은 구간, 같은 비용으로 돌려 함께 보여 준다.
    robustness를 켜면 강건성 점검을 추가로 돌리고 통과 조건에 넣는다.
    """
    if holdout_days:
        panel = panel.truncate(panel.dates[-holdout_days - 1])
    panel = judge_panel(panel)
    common = WF
    wf = walk_forward(panel, spec.build, spec.grid, costs=spec.costs, limits=spec.limits, record_weights=robustness, **common)
    wf2 = walk_forward(panel, spec.build, spec.grid, costs=spec.costs.scaled(2), limits=spec.limits, **common)
    start, end = wf.equity.index[0], wf.equity.index[-1]
    bh = run_backtest(
        panel, BuyAndHold("SPY"), costs=spec.costs, limits=NO_LIMITS, start=start, end=end,
    )
    cols: dict[str, dict] = {}
    wf0 = None
    if baseline is not None:
        wf0 = walk_forward(panel, baseline.build, baseline.grid, costs=spec.costs, limits=baseline.limits, **common)
        cols[f"변경 전(v{baseline.version})"] = _wf_summary(wf0)
    cols[f"변경 후(v{spec.version})" if baseline else "전략(표본 외)"] = s = _wf_summary(wf)
    cols["비용 2배"] = s2 = _wf_summary(wf2)
    cols["SPY 단순 보유"] = b = summarize(bh.equity, bh.trades, bh.traded_notional, bh.exposure)
    checks = {
        f"최대 낙폭 {spec.limits.dd_halt:.0%} 이내": s["max_drawdown"] <= spec.limits.dd_halt,
        "칼마 지수가 SPY 단순 보유 이상": s["calmar"] >= b["calmar"],
        "비용 2배에서도 수익 양수": s2["total_return"] > 0,
        "거래 수 100건 이상": s.get("trades", 0) >= 100,
    }
    sub = None
    sub_start = pd.Timestamp(SUB_START)
    if start < sub_start < end:
        ss = _slice_summary(wf.equity, wf.trades, wf.exposure, sub_start)
        ss2 = _slice_summary(wf2.equity, wf2.trades, wf2.exposure, sub_start)
        sb = _slice_summary(bh.equity, [], bh.exposure, sub_start)
        sub = {"전략": ss, "비용 2배": ss2, "SPY 단순 보유": sb}  # 참고용. 통과 기준에 넣지 않는다
    bh_year, prev = [], float(bh.equity.iloc[0])
    for w, _, _ in wf.selections:
        cur = float(bh.equity.loc[w.test_end])
        bh_year.append(cur / prev - 1.0)
        prev = cur
    robust = None
    if robustness:
        wf3 = walk_forward(panel, spec.build, spec.grid, costs=spec.costs.scaled(3), limits=spec.limits, **common)
        wfd = walk_forward(panel, spec.build, spec.grid, costs=spec.costs, limits=spec.limits, fill_delay=1, **common)
        s3, sd = _wf_summary(wf3), _wf_summary(wfd)
        fixed = rb.fixed_candidates(panel, spec, start, end)
        conc = rb.year_concentration(wf.equity)
        shuffle = rb.timing_shuffle(panel, wf.weights)
        # 기록부에는 이번 가설도 미리 적혀 있으므로 그대로 쓴다
        trials = n_trials if n_trials else len(spec.grid)
        sr_std = float(fixed["daily_sharpe"].std()) if len(fixed) > 1 else 0.0
        if sr_std == 0.0:  # 후보가 하나뿐이면 귀무가설의 표준오차로 대신한다
            sr_std = 1.0 / (len(wf.equity) - 1) ** 0.5
        dsr = rb.deflated_sharpe(wf.equity.pct_change(), trials, sr_std)
        ok_frac = float((fixed["max_drawdown"] <= spec.limits.dd_halt).mean())
        robust = {"cost3": s3, "delay": sd, "fixed": fixed, "conc": conc, "shuffle": shuffle,
                  "dsr": dsr, "trials": trials, "ok_frac": ok_frac}
        checks.update({
            "진입 1일 지연에서도 칼마 지수가 SPY 이상": sd["calmar"] >= b["calmar"],
            "후보 과반이 고정 운용에서 낙폭 한도 이내": ok_frac > 0.5 or (len(fixed) == 1 and ok_frac == 1.0),
            "가장 좋은 해의 수익이 전체의 50% 이하": conc["best_year_share"] <= 0.5,
            "Deflated Sharpe 0.95 이상": dsr["dsr"] >= 0.95,
        })
    return {
        "columns": cols, "checks": checks, "wf": wf, "wf_baseline": wf0, "sub": sub, "robust": robust,
        "bh_window_returns": bh_year, "period": (start, end), "passed": all(checks.values()),
    }


def render(result: dict, spec: StrategySpec, source: str) -> str:
    start, end = result["period"]
    wf, wf0 = result["wf"], result["wf_baseline"]
    out = [
        f"### 검증 리포트: {spec.name} v{spec.version}",
        "",
        f"- 데이터: {source}",
        f"- 표본 외 구간: {start.date()} ~ {end.date()} (시험 구간 {len(wf.selections)}개, 조정 3년 → 시험 1년, 계좌는 구간을 넘어 이어짐)",
        f"- 구간당 시험한 후보 수: {wf.candidates_tried}",
        f"- 비용 가정: 왕복 {spec.costs.round_trip:.2%}",
        f"- 판정: {'통과' if result['passed'] else '미달'}",
        "",
        _table(result["columns"]),
        "",
    ]
    if result["sub"]:
        out += [f"#### {SUB_START[:4]}년 이후 구간만(참고용, 판정에 쓰지 않음)", "", _table(result["sub"]), ""]
    rbs = result["robust"]
    if rbs:
        f, c, sh, d = rbs["fixed"], rbs["conc"], rbs["shuffle"], rbs["dsr"]
        out += [
            "#### 강건성", "",
            "| 시험 | 연수익률 | 최대 낙폭 | 칼마 |", "|---|---|---|---|",
            f"| 비용 3배 | {rbs['cost3']['cagr']*100:.1f}% | {rbs['cost3']['max_drawdown']*100:.1f}% | {rbs['cost3']['calmar']:.2f} |",
            f"| 진입 1일 지연 | {rbs['delay']['cagr']*100:.1f}% | {rbs['delay']['max_drawdown']*100:.1f}% | {rbs['delay']['calmar']:.2f} |",
            "",
            f"- 후보 고정 운용({len(f)}개): 칼마 {f['calmar'].min():.2f} ~ {f['calmar'].max():.2f} (중앙값 {f['calmar'].median():.2f}), "
            f"최대 낙폭 {f['max_drawdown'].min()*100:.1f}% ~ {f['max_drawdown'].max()*100:.1f}%, 낙폭 한도 이내 비율 {rbs['ok_frac']*100:.0f}%",
            f"- 연도별: {c['years']}개 해 중 손실 {c['negative_years']}개 해, 가장 나쁜 해 {c['worst_year']}년 {c['worst_year_return']*100:+.1f}%, "
            f"가장 좋은 해({c['best_year']}년)가 전체 수익의 {c['best_year_share']*100:.0f}%",
            f"- 시점 뒤섞기 200회: 실제 칼마 {sh['actual_calmar']:.2f}(비용 전), 뒤섞은 중앙값 {sh['median_calmar']:.2f}, "
            f"실제가 뒤섞은 결과의 {sh['calmar_percentile']*100:.0f}%보다 높음(샤프 기준 {sh['sharpe_percentile']*100:.0f}%)",
            f"- Deflated Sharpe: {d['dsr']:.3f} (누적 시험 후보 {rbs['trials']}개, 우연으로 기대되는 최고 샤프 {d['sr0_annual']:.2f})",
            "",
        ]
    out += ["#### 통과 기준", ""]
    out += [f"- [{'x' if ok else ' '}] {name}" for name, ok in result["checks"].items()]
    out += ["", "#### 구간별 수익률과 고른 파라미터", ""]
    head = "| 시험 구간 | " + ("변경 전 | " if wf0 else "") + "전략 | SPY | 고른 파라미터 |"
    out += [head, "|---|" + ("---|" if wf0 else "") + "---|---|---|"]
    for i, (w, params, _) in enumerate(wf.selections):
        before = f"{wf0.window_returns[i] * 100:+.1f}% | " if wf0 else ""
        out.append(
            f"| {w.test_start.date()} ~ {w.test_end.date()} | {before}{wf.window_returns[i] * 100:+.1f}% | "
            f"{result['bh_window_returns'][i] * 100:+.1f}% | {params} |"
        )
    return "\n".join(out) + "\n"


def final_check(panel: Panel, spec: StrategySpec, holdout_days: int = TRADING_DAYS) -> str:
    """최종 확인: 지금까지 쓰지 않은 마지막 기간까지 같은 계좌로 이어서 운용한다.

    전략 하나에 한 번만 쓴다. 결과를 보고 전략을 고치면 이 기간은 더 이상 확인용이 아니다.
    """
    common = WF
    panel = judge_panel(panel)
    seen = panel.truncate(panel.dates[-holdout_days - 1])
    seen_end = make_windows(seen.dates, **common)[-1].test_end
    wf = walk_forward(panel, spec.build, spec.grid, costs=spec.costs, limits=spec.limits, tail=True, **common)
    eq = wf.equity
    unseen = eq[eq.index > seen_end]
    last = eq.iloc[-holdout_days - 1:]
    bh = run_backtest(panel, BuyAndHold("SPY"), costs=spec.costs, limits=NO_LIMITS, start=eq.index[0], end=eq.index[-1]).equity
    seen_wr = wf.window_returns[: len(make_windows(seen.dates, **common))]
    lo, hi = min(seen_wr), max(seen_wr)
    ret_last = float(last.iloc[-1] / last.iloc[0] - 1)
    mdd_all = summarize(eq)["max_drawdown"]
    dd = 1 - eq / eq.cummax()
    checks = {
        f"이어진 계좌의 최대 낙폭 {spec.limits.dd_halt:.0%} 이내": mdd_all <= spec.limits.dd_halt,
        f"마지막 {holdout_days}거래일 수익률이 표본 외 구간 범위({lo*100:+.1f}% ~ {hi*100:+.1f}%) 안": lo <= ret_last <= hi,
    }

    def row(name, e, b):
        s1 = summarize(e)
        return (f"| {name} | {e.index[0].date()} ~ {e.index[-1].date()} | {(e.iloc[-1]/e.iloc[0]-1)*100:+.1f}% | "
                f"{s1['max_drawdown']*100:.1f}% | {float(dd.loc[e.index].max())*100:.1f}% | {(b.loc[e.index[-1]]/b.loc[e.index[0]]-1)*100:+.1f}% |")

    out = [
        f"### 최종 확인: {spec.name} v{spec.version}", "",
        f"- 판정: {'통과' if all(checks.values()) else '미달'}",
        f"- 낙폭 경고 {wf.warn_count}회, 정지 {wf.halt_count}회(전체 기간 누적)", "",
        "| 구간 | 기간 | 수익률 | 구간 안 최대 낙폭 | 이전 고점 대비 최대 낙폭 | SPY 수익률 |", "|---|---|---|---|---|---|",
        row("처음 보는 구간 전체", unseen, bh), row(f"마지막 {holdout_days}거래일", last, bh), "",
    ]
    out += [f"- [{'x' if ok else ' '}] {name}" for name, ok in checks.items()]
    out += ["", "고른 파라미터: " + "; ".join(f"{w.test_start.date()}부터 {p}" for w, p, _ in wf.selections[-2:])]
    return "\n".join(out) + "\n"


def _spec_at_ref(ref: str, path: str) -> StrategySpec:
    text = subprocess.run(
        ["git", "show", f"{ref}:{path}"], check=True, capture_output=True, text=True
    ).stdout
    return parse_spec(text)


def main() -> None:
    ap = argparse.ArgumentParser(description="전략 검증 리포트 생성")
    ap.add_argument("--strategy", default=DEFAULT_STRATEGY)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", help="종목별 일봉 CSV 폴더")
    src.add_argument("--synthetic", action="store_true", help="합성 데이터(엔진 점검용)")
    ap.add_argument("--baseline-ref", help="비교할 변경 전 전략 파일의 git 참조(예: main)")
    ap.add_argument("--robustness", action="store_true", help="강건성 점검을 함께 돌리고 통과 조건에 넣는다")
    ap.add_argument("--trials", type=int, help="지금까지 시험한 후보 수(기본: 시험 기록부에서 센다)")
    ap.add_argument("--final-check", action="store_true", help="최종 확인 기간까지 이어서 운용한다. 전략 하나에 한 번만 쓴다")
    ap.add_argument("--out", help="리포트를 저장할 경로")
    args = ap.parse_args()

    spec = load_spec(args.strategy)
    baseline = _spec_at_ref(args.baseline_ref, args.strategy) if args.baseline_ref else None
    if args.synthetic:
        panel, source = make_synthetic_panel(), "합성 데이터. 실제 시장이 아니므로 성과 근거로 쓸 수 없음"
    else:
        panel = load_csv_dir(args.data)
        source = f"{args.data} ({len(panel.symbols)}종목, {panel.dates[0].date()} ~ {panel.dates[-1].date()})"
    if args.final_check:
        text = final_check(panel, spec)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text, encoding="utf-8")
        print(text)
        return
    trials = args.trials if args.trials is not None else (rb.ledger_trials() if args.robustness else None)
    text = render(evaluate(panel, spec, baseline=baseline, robustness=args.robustness, n_trials=trials), spec, source)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
