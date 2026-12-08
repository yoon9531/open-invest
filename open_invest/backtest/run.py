"""백테스트 실행과 검증 리포트.

    python -m open_invest.backtest.run --data data/daily
    python -m open_invest.backtest.run --data data/daily --baseline-ref main
    python -m open_invest.backtest.run --synthetic
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from open_invest.backtest.engine import NO_LIMITS, run_backtest
from open_invest.backtest.metrics import TRADING_DAYS, summarize
from open_invest.backtest.walkforward import WalkForwardResult, walk_forward
from open_invest.data.bars import Panel, load_csv_dir
from open_invest.data.synthetic import make_synthetic_panel
from open_invest.strategy.registry import StrategySpec, load_spec, parse_spec
from open_invest.strategy.trend_momentum import BuyAndHold

DEFAULT_STRATEGY = "strategies/trend_momentum.yaml"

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


def evaluate(
    panel: Panel,
    spec: StrategySpec,
    holdout_days: int = TRADING_DAYS,
    baseline: StrategySpec | None = None,
) -> dict:
    """워크포워드 표본 외 성과, 비용 2배 시험, SPY 단순 보유를 같은 구간에서 비교한다.

    마지막 holdout_days는 최종 확인 기간으로 떼어 두고 여기서는 쓰지 않는다.
    baseline을 주면 변경 전 전략을 같은 구간, 같은 비용으로 돌려 함께 보여 준다.
    """
    if holdout_days:
        panel = panel.truncate(panel.dates[-holdout_days - 1])
    common = dict(warmup=TRADING_DAYS, train_days=3 * TRADING_DAYS, test_days=TRADING_DAYS)
    wf = walk_forward(panel, spec.build, spec.grid, costs=spec.costs, limits=spec.limits, **common)
    wf2 = walk_forward(panel, spec.build, spec.grid, costs=spec.costs.scaled(2), limits=spec.limits, **common)
    start, end = wf.equity.index[0], wf.equity.index[-1]
    bh = run_backtest(
        panel, BuyAndHold(spec.params.get("regime_symbol", "SPY")),
        costs=spec.costs, limits=NO_LIMITS, start=start, end=end,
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
    bh_year, prev = [], float(bh.equity.iloc[0])
    for w, _, _ in wf.selections:
        cur = float(bh.equity.loc[w.test_end])
        bh_year.append(cur / prev - 1.0)
        prev = cur
    return {
        "columns": cols, "checks": checks, "wf": wf, "wf_baseline": wf0,
        "bh_window_returns": bh_year, "period": (start, end), "passed": all(checks.values()),
    }


def render(result: dict, spec: StrategySpec, source: str) -> str:
    start, end = result["period"]
    wf, wf0 = result["wf"], result["wf_baseline"]
    out = [
        f"### 검증 리포트: {spec.name} v{spec.version}",
        "",
        f"- 데이터: {source}",
        f"- 표본 외 구간: {start.date()} ~ {end.date()} (시험 구간 {len(wf.selections)}개, 조정 3년 → 시험 1년)",
        f"- 구간당 시험한 후보 수: {wf.candidates_tried}",
        f"- 비용 가정: 왕복 {spec.costs.round_trip:.2%}",
        f"- 판정: {'통과' if result['passed'] else '미달'}",
        "",
        _table(result["columns"]),
        "",
        "#### 통과 기준",
        "",
    ]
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
    ap.add_argument("--out", help="리포트를 저장할 경로")
    args = ap.parse_args()

    spec = load_spec(args.strategy)
    baseline = _spec_at_ref(args.baseline_ref, args.strategy) if args.baseline_ref else None
    if args.synthetic:
        panel, source = make_synthetic_panel(), "합성 데이터. 실제 시장이 아니므로 성과 근거로 쓸 수 없음"
    else:
        panel = load_csv_dir(args.data)
        source = f"{args.data} ({len(panel.symbols)}종목, {panel.dates[0].date()} ~ {panel.dates[-1].date()})"
    text = render(evaluate(panel, spec, baseline=baseline), spec, source)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
