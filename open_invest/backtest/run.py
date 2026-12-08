"""백테스트 실행과 검증 리포트.

    python -m open_invest.backtest.run --data data/daily --strategy strategies/v1.yaml
    python -m open_invest.backtest.run --synthetic --strategy strategies/v1.yaml
"""

from __future__ import annotations

import argparse
from pathlib import Path

from open_invest.backtest.engine import NO_LIMITS, run_backtest
from open_invest.backtest.metrics import TRADING_DAYS, summarize
from open_invest.backtest.walkforward import walk_forward
from open_invest.data.bars import Panel, load_csv_dir
from open_invest.data.synthetic import make_synthetic_panel
from open_invest.strategy.registry import StrategySpec, load_spec
from open_invest.strategy.trend_momentum import BuyAndHold

ROWS = [
    ("CAGR", "cagr", "pct"),
    ("변동성", "volatility", "pct"),
    ("샤프 지수", "sharpe", "num"),
    ("최대 낙폭", "max_drawdown", "pct"),
    ("칼마 지수", "calmar", "num"),
    ("평균 노출도", "avg_exposure", "pct"),
    ("연 회전율", "turnover", "num"),
    ("연 거래 수", "trades_per_year", "num"),
    ("승률", "win_rate", "pct"),
    ("손익비", "payoff", "num"),
]


def _fmt(v, kind):
    if v is None:
        return "-"
    return f"{v * 100:.1f}%" if kind == "pct" else f"{v:.2f}"


def _table(columns: dict[str, dict]) -> str:
    names = list(columns)
    lines = ["| 지표 | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for label, key, kind in ROWS:
        lines.append(f"| {label} | " + " | ".join(_fmt(columns[n].get(key), kind) for n in names) + " |")
    return "\n".join(lines)


def evaluate(panel: Panel, spec: StrategySpec, holdout_days: int = TRADING_DAYS) -> dict:
    """워크포워드 표본 외 성과, 비용 2배 시험, SPY 단순 보유를 같은 구간에서 비교한다.

    마지막 holdout_days는 최종 확인 기간으로 떼어 두고 여기서는 쓰지 않는다.
    """
    if holdout_days:
        panel = panel.truncate(panel.dates[-holdout_days - 1])
    common = dict(warmup=TRADING_DAYS, train_days=3 * TRADING_DAYS, test_days=TRADING_DAYS, limits=spec.limits)
    wf = walk_forward(panel, spec.build, spec.grid, costs=spec.costs, **common)
    wf2 = walk_forward(panel, spec.build, spec.grid, costs=spec.costs.scaled(2), **common)
    start, end = wf.equity.index[0], wf.equity.index[-1]
    bh = run_backtest(panel, BuyAndHold(spec.params.get("regime_symbol", "SPY")), costs=spec.costs, limits=NO_LIMITS, start=start, end=end)
    cols = {
        "전략(표본 외)": summarize(wf.equity, wf.trades, wf.traded_notional),
        "전략(비용 2배)": summarize(wf2.equity, wf2.trades, wf2.traded_notional),
        "SPY 단순 보유": summarize(bh.equity, bh.trades, bh.traded_notional, bh.exposure),
    }
    s, s2, b = cols["전략(표본 외)"], cols["전략(비용 2배)"], cols["SPY 단순 보유"]
    checks = {
        f"최대 낙폭 {spec.limits.dd_halt:.0%} 이내": s["max_drawdown"] <= spec.limits.dd_halt,
        "샤프 지수가 SPY 보유 이상": s["sharpe"] >= b["sharpe"],
        "비용 2배에서도 수익 양수": s2["total_return"] > 0,
        "거래 수 100건 이상": s.get("trades", 0) >= 100,
    }
    return {"columns": cols, "checks": checks, "wf": wf, "period": (start, end)}


def render(result: dict, spec: StrategySpec, source: str) -> str:
    start, end = result["period"]
    wf = result["wf"]
    out = [
        f"# 검증 리포트: {spec.name} v{spec.version}",
        "",
        f"- 데이터: {source}",
        f"- 표본 외 구간: {start.date()} ~ {end.date()} (시험 구간 {len(wf.selections)}개)",
        f"- 주기당 시험한 후보 수: {wf.candidates_tried}",
        f"- 비용 가정: 왕복 {spec.costs.round_trip:.2%}",
        "",
        _table(result["columns"]),
        "",
        "## 통과 기준",
        "",
    ]
    out += [f"- [{'x' if ok else ' '}] {name}" for name, ok in result["checks"].items()]
    out += ["", "## 구간별로 고른 파라미터", ""]
    out += [f"- {w.test_start.date()} ~ {w.test_end.date()}: {params}" for w, params, _ in wf.selections]
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="전략 검증 리포트 생성")
    ap.add_argument("--strategy", default="strategies/v1.yaml")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", help="종목별 일봉 CSV 폴더")
    src.add_argument("--synthetic", action="store_true", help="합성 데이터(엔진 점검용)")
    ap.add_argument("--out", help="리포트를 저장할 경로")
    args = ap.parse_args()

    spec = load_spec(args.strategy)
    if args.synthetic:
        panel, source = make_synthetic_panel(), "합성 데이터. 실제 시장이 아니므로 성과 근거로 쓸 수 없음"
    else:
        panel = load_csv_dir(args.data)
        source = f"{args.data} ({len(panel.symbols)}종목)"
    text = render(evaluate(panel, spec), spec, source)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
