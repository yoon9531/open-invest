"""적용 중인 전략을 사람이 읽는 글로 풀어 쓴다(대시보드의 전략 탭용).

숫자는 모두 전략 파일(YAML)에서 읽으므로, 전략 버전이 바뀌면 설명도 따라 바뀐다.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml

from open_invest.strategy.registry import StrategySpec


VALIDATION_DIR = Path(__file__).resolve().parents[2] / "docs" / "research" / "validation"


def load_validation(spec: StrategySpec, root: Path | str = VALIDATION_DIR) -> dict | None:
    """이 전략 버전의 과거 검증 요약(비율만). 버전이 맞는 파일이 없으면 None."""
    path = Path(root) / f"{spec.name}-v{spec.version}.yaml"
    if not path.exists():
        return None
    v = yaml.safe_load(path.read_text(encoding="utf-8"))
    return v if v.get("strategy") == spec.name and str(v.get("version")) == str(spec.version) else None


def _pct(x: float, digits: int = 0) -> str:
    return f"{x * 100:.{digits}f}%"


def _limits(spec: StrategySpec) -> dict:
    lim = spec.limits
    return {"title": "위험 한도", "items": [
        f"하루 손실이 {_pct(lim.daily_loss_limit)} 이상이면 다음 날 새로 사지 않는다.",
        f"계좌가 고점에서 {_pct(lim.dd_warn)} 내려오면 경고: 보유를 절반으로 줄이고 {lim.warn_block_days}거래일 동안 새로 사지 않는다. "
        f"낙폭이 {lim.warn_release * 100:g}% 안으로 회복되면 풀린다.",
        f"고점에서 {_pct(lim.dd_halt)} 내려오면 정지: 전부 팔고 멈춘다. 다시 켜는 것은 사람이 사유를 적어야만 된다.",
        "이 한도는 전략 규칙보다 먼저 적용되며, 바꾸려면 성윤님 승인이 필요하다.",
    ]}


def _costs(spec: StrategySpec) -> dict:
    c = spec.costs
    one_way = c.commission_rate + (c.half_spread_bps + c.slippage_bps) / 10_000
    return {"title": "비용 가정", "items": [
        f"한 번 사거나 팔 때 수수료 {_pct(c.commission_rate, 2)}, 스프레드 절반 {c.half_spread_bps:g}bp, 슬리피지 {c.slippage_bps:g}bp를 불리한 쪽으로 뺀다"
        f"(편도 약 {_pct(one_way, 2)}, 왕복 약 {_pct(one_way * 2, 2)}).",
        "가정값이다. 실제 요율과 환전 수수료는 토스 연동 단계에서 확인해 바꾼다.",
    ]}


def explain(spec: StrategySpec, panel=None, last_date: str | None = None, validation: dict | None = None) -> dict:
    """{"summary", "sections": [{"title", "items"}], "signals": [...], "next": {...}, "validation": {...} | None}."""
    p = spec.params
    if spec.name != "trend_basket":  # 다른 전략은 설정값을 그대로 보여 준다
        return {"summary": f"{spec.name} v{spec.version}", "signals": [], "next": None, "validation": validation, "sections": [
            {"title": "설정값", "items": [f"{k}: {v}" for k, v in p.items()]}, _limits(spec), _costs(spec)]}

    syms, ma, every = list(p["symbols"]), int(p.get("ma", 200)), int(p.get("rebalance_every", 21))
    slot, band, stop, buffer = p.get("max_weight", 0.98) / len(syms), p.get("band", 0.03), p.get("stop_pct", 0.0), p.get("buffer", 0.0)
    weights = p.get("weights")
    if weights:
        slot = max(weights.values())  # 손절 한 번에 잃는 몫은 가장 큰 종목 기준으로 보여 준다
        share = "종목마다 정해 둔 몫을 배정한다: " + ", ".join(f"{s} {_pct(weights.get(s, 0.0))}" for s in syms) + "."
    else:
        share = f"종목마다 계좌의 {_pct(slot, 1)}씩 같은 몫을 배정한다."
    sections = [
        {"title": "무엇을 담나", "items": [
            f"미리 정한 {len(syms)}개 ETF만 본다: {', '.join(syms)}. 주식, 국채, 금으로 나눠 한 자산군에 쏠리지 않게 했다.",
            share + " 조건이 안 맞는 종목의 몫은 달러 현금으로 둔다.",
        ]},
        {"title": "언제 사고파나", "items": [
            f"{every}거래일(약 한 달)마다 그날 종가로 점검한다. 그 사이에는 손절과 위험 한도 말고는 건드리지 않는다.",
            f"종가가 최근 {ma}거래일 평균" + (f"보다 {_pct(buffer)} 넘게 위" if buffer else " 위") + "에 있으면 오름세로 보고 담는다. 아래에 있으면 전부 팔아 현금으로 둔다.",
            "주문은 점검한 다음 거래일 시가에 체결된 것으로 본다.",
            f"이미 들고 있는 종목은 비중이 목표에서 {_pct(band)}p 넘게 벌어졌을 때만 맞춘다(잦은 매매를 줄이려는 것).",
        ] + ([f"살 때 매수가보다 {_pct(stop)} 낮은 가격에 손절가를 걸어 둔다. 그 아래로 내려가면 점검일을 기다리지 않고 판다. "
              f"한 종목이 손절되면 계좌의 " + ("최대 " if weights else "") + f"약 {_pct(slot * stop, 1)}를 잃는다."] if stop else [])},
        {"title": "왜 이런 규칙인가", "items": [
            "크게 떨어지는 구간은 대개 긴 평균 아래에서 이어진다. 그 구간을 피해 큰 손실을 줄이는 것이 목표다.",
            "대신 오르기 시작한 뒤에야 사고, 꺾인 뒤에야 팔기 때문에 꼭지와 바닥은 놓친다. 계속 오르는 장에서는 SPY만 들고 있는 것보다 뒤진다.",
            "오르내림이 잦은 횡보장에서는 사고팔기를 반복해 작은 손실이 쌓일 수 있다.",
        ]},
        _limits(spec), _costs(spec),
        {"title": "알아 둘 점", "items": [
            "지금은 가상 계좌 단계다. 실제 주문은 나가지 않는다.",
            "전략을 바꾸려면 과거 자료로 다시 검증해 통과 기준을 모두 넘어야 한다. 통과하면 버전이 올라가고 사건 기록에 남는다.",
            "과거 성과가 앞으로의 수익을 보장하지 않는다.",
        ]},
    ]
    signals, nxt = [], None
    if panel is not None and last_date:
        close, day = panel.close.ffill(), pd.Timestamp(last_date)
        if day in close.index:
            i = close.index.get_loc(day)
            left = (every - i % every) % every
            nxt = {"days": int(left), "every": every}
            for s in syms:
                if s not in close.columns:
                    continue
                c = close[s].iloc[: i + 1]
                avg = c.rolling(ma, min_periods=ma).mean().iloc[-1]
                if pd.notna(avg) and avg > 0:
                    gap = float(c.iloc[-1] / avg - 1)
                    signals.append({"symbol": s, "gap": gap, "on": bool(gap > buffer)})
    return {
        "summary": f"주식·국채·금 ETF {len(syms)}개에 " + ("정해 둔 비중" if weights else "같은 비중") + f"을 배정하고, 각 자산이 {ma}일 평균 위에 있을 때만 담는 추세 추종 전략이다. "
                   "오름세인 자산만 들고, 꺾인 자산의 몫은 현금으로 돌려 큰 하락을 피한다.",
        "ma": ma, "sections": sections, "signals": signals, "next": nxt, "validation": validation,
    }
