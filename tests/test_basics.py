import numpy as np
import pandas as pd
import pytest

from open_invest import indicators as ind
from open_invest.backtest.costs import CostModel
from open_invest.backtest.metrics import max_drawdown, summarize
from open_invest.data.bars import load_csv_dir, panel_from_frames
from open_invest.risk.guard import RiskGuard, RiskLimits, RiskState, position_size
from tests.conftest import flat_frame, frame


def test_sma_and_roc():
    df = pd.DataFrame({"A": [1.0, 2, 3, 4, 5]})
    assert ind.sma(df, 3)["A"].tolist()[2:] == [2.0, 3.0, 4.0]
    assert np.isnan(ind.sma(df, 3)["A"].iloc[1])
    assert ind.roc(df, 2)["A"].iloc[4] == pytest.approx(5 / 3 - 1)


def test_atr_includes_gap():
    # 둘째 날: 전일 종가 10에서 고가 13까지 → 실제 변동폭 3 (당일 고저 차 1보다 큼)
    f = frame([10, 12], [10, 13], [10, 12], [10, 12.5])
    p = panel_from_frames({"A": f})
    assert ind.atr(p.high, p.low, p.close, 1)["A"].iloc[1] == pytest.approx(3.0)


def test_cost_model_is_adverse_and_round_trip():
    c = CostModel(commission_rate=0.001, half_spread_bps=2, slippage_bps=3)
    assert c.fill_price("BUY", 100) == pytest.approx(100.05)
    assert c.fill_price("SELL", 100) == pytest.approx(99.95)
    assert c.commission(10_000) == pytest.approx(10)
    assert c.round_trip == pytest.approx(0.003)
    assert c.scaled(2).round_trip == pytest.approx(0.006)


def test_position_size_matches_documented_example():
    # 개념 문서의 예: 계좌 10,000, 건당 위험 1%, 진입 100, 손절 94 → 16주
    lim = RiskLimits(risk_per_trade=0.01, max_weight=1.0)
    assert position_size(10_000, 100, 94, lim) == 16
    assert position_size(10_000, 100, 94, lim, scale=0.5) == 8


def test_position_size_weight_cap_and_invalid():
    lim = RiskLimits(risk_per_trade=0.01, max_weight=0.10)
    assert position_size(10_000, 100, 99.5, lim) == 10  # 비중 상한 10% → 10주
    assert position_size(10_000, 100, 100, lim) == 0
    assert position_size(10_000, 100, 105, lim) == 0


def test_guard_warn_then_halt_then_resume():
    lim = RiskLimits(warn_block_days=2, halt_days=3)
    g = RiskGuard(lim, 100.0)
    assert g.update(101.0) == [] and g.entries_allowed and g.scale == 1.0
    # 고점 101에서 15% 이상 하락 → 경고(하루 손실 한도도 함께 걸린다)
    assert "warn" in g.update(85.0)
    assert g.state is RiskState.WARN and g.must_halve and not g.entries_allowed and g.scale == 0.5
    g.update(85.5)
    assert not g.entries_allowed  # 진입 차단 기간
    g.update(86.0)
    assert g.entries_allowed  # 차단 기간이 끝나면 절반 크기로 진입 가능
    assert "halt" in g.update(75.0)  # 25% 이상 → 정지
    assert g.state is RiskState.HALT and g.must_liquidate and g.scale == 0.0
    g.update(75.0)
    g.update(75.0)
    assert "halt_end" in g.update(75.0)
    assert g.state is RiskState.NORMAL and g.peak == 75.0 and g.halt_count == 1


def test_guard_warn_releases_on_recovery_and_daily_limit():
    g = RiskGuard(RiskLimits(), 100.0)
    g.update(84.0)
    assert g.state is RiskState.WARN
    assert "warn_end" in g.update(96.0)  # 낙폭 4% → 해제
    assert g.state is RiskState.NORMAL
    assert "daily_loss_limit" in g.update(93.5)  # 하루 -2.6%
    assert not g.entries_allowed
    g.update(93.6)
    assert g.entries_allowed


def test_metrics_known_values():
    eq = pd.Series([100.0, 120, 90, 110], index=pd.bdate_range("2024-01-01", periods=4))
    assert max_drawdown(eq) == pytest.approx(0.25)
    s = summarize(eq)
    assert s["total_return"] == pytest.approx(0.10)
    flat = pd.Series([100.0] * 253, index=pd.bdate_range("2024-01-01", periods=253))
    flat.iloc[-1] = 110.0
    assert summarize(flat)["cagr"] == pytest.approx(0.10)


def test_load_csv_dir(tmp_path):
    f = flat_frame([1, 2, 3])
    f.rename_axis("Date").reset_index().rename(columns=str.title).to_csv(tmp_path / "abc.csv", index=False)
    p = load_csv_dir(tmp_path)
    assert p.symbols == ["ABC"] and p.close["ABC"].tolist() == [1.0, 2.0, 3.0]
    (tmp_path / "bad.csv").write_text("date,open\n2024-01-01,1\n")
    with pytest.raises(ValueError):
        load_csv_dir(tmp_path)
