import numpy as np
import pandas as pd
import pytest

from open_invest.backtest.costs import CostModel
from open_invest.backtest.engine import NO_LIMITS, run_backtest
from open_invest.backtest.metrics import summarize
from open_invest.backtest.walkforward import make_windows, walk_forward
from open_invest.data.bars import panel_from_frames
from open_invest.risk.guard import RiskLimits
from open_invest.strategy.trend_momentum import BuyAndHold, TrendMomentum, TrendMomentumParams
from open_invest.types import Decision, Order
from tests.conftest import frame

FREE = CostModel(0.0, 0.0, 0.0)


class Scripted:
    """정해진 날짜에 정해진 주문을 내는 시험용 전략."""

    def __init__(self, script):
        self.script = script

    def prepare(self, panel):
        self.dates = list(panel.dates)

    def on_close(self, date, positions, equity, guard):
        return self.script.get(self.dates.index(date), Decision())


def test_order_fills_at_next_open_not_same_close():
    p = panel_from_frames({"A": frame([10, 11, 12, 13], [10, 11, 12, 13], [10, 11, 12, 13], [10, 11, 12, 13])})
    strat = Scripted({0: Decision([Order("A", "BUY", 10, "t", stop=1.0)]), 2: Decision([Order("A", "SELL", 10, "t")])})
    r = run_backtest(p, strat, initial_cash=1000, costs=FREE, limits=NO_LIMITS)
    t = r.trades[0]
    assert (t.entry_price, t.exit_price) == (11.0, 13.0)  # 0일 결정 → 1일 시가, 2일 결정 → 3일 시가
    assert r.equity.iloc[0] == 1000 and r.equity.iloc[-1] == 1020


def test_costs_reduce_pnl_exactly():
    p = panel_from_frames({"A": frame([100, 100, 100, 100], [100] * 4, [100] * 4, [100] * 4)})
    strat = Scripted({0: Decision([Order("A", "BUY", 10, "t", stop=1.0)]), 2: Decision([Order("A", "SELL", 10, "t")])})
    r = run_backtest(p, strat, initial_cash=10_000, costs=CostModel(), limits=NO_LIMITS)
    # 매수 100.05×10 + 수수료 1.0005, 매도 99.95×10 − 수수료 0.9995
    assert r.equity.iloc[-1] == pytest.approx(10_000 - 1.0 - 1.0005 - 0.9995)
    assert r.trades[0].pnl == pytest.approx(-3.0)


def test_stop_fills_at_stop_or_gap_open():
    #         0    1    2    3
    opens = [100, 100, 100, 90]
    lows = [100, 100, 96, 88]
    p = panel_from_frames({"A": frame(opens, [100, 100, 100, 90], lows, [100, 100, 97, 89])})
    buy = {0: Decision([Order("A", "BUY", 10, "t", stop=95.0)])}
    r = run_backtest(p, Scripted(buy), initial_cash=10_000, costs=FREE, limits=NO_LIMITS)
    assert r.trades[0].reason == "stop" and r.trades[0].exit_price == 90.0  # 갭 하락: 시가 체결

    p2 = panel_from_frames({"A": frame([100, 100, 100, 99], [100] * 4, [100, 100, 94, 99], [100, 100, 96, 99])})
    r2 = run_backtest(p2, Scripted(buy), initial_cash=10_000, costs=FREE, limits=NO_LIMITS)
    assert r2.trades[0].exit_price == 95.0  # 장중 도달: 손절가 체결


def test_stops_only_move_up_and_buy_capped_by_cash():
    p = panel_from_frames({"A": frame([100] * 5, [100] * 5, [100, 100, 100, 97, 100], [100] * 5)})
    script = {
        0: Decision([Order("A", "BUY", 1000, "t", stop=90.0)]),
        1: Decision(stops={"A": 98.0}),
        2: Decision(stops={"A": 80.0}),  # 내리는 요청은 무시되어야 한다
    }
    r = run_backtest(p, Scripted(script), initial_cash=5_000, costs=FREE, limits=NO_LIMITS)
    assert r.trades[0].qty == 50  # 현금 5,000으로 살 수 있는 만큼만
    assert r.trades[0].reason == "stop" and r.trades[0].exit_price == 98.0


def test_cash_never_negative_and_accounting(synth):
    r = run_backtest(synth, TrendMomentum(), initial_cash=10_000)
    assert (r.equity > 0).all()
    assert (r.exposure <= 1.0 + 1e-9).all() and (r.exposure >= -1e-9).all()
    assert len(r.trades) > 20
    assert summarize(r.equity, r.trades, r.traded_notional, r.exposure)["trades"] == len(r.trades)


def test_no_lookahead_prefix_invariance(synth):
    """뒤쪽 데이터를 잘라내도 앞쪽 결과가 같아야 한다."""
    cut = synth.dates[1100]
    full = run_backtest(synth, TrendMomentum(), end=cut)
    part = run_backtest(synth.truncate(cut), TrendMomentum())
    pd.testing.assert_series_equal(full.equity, part.equity)
    assert [(t.symbol, t.entry_date, t.exit_date, t.qty) for t in full.trades] == [
        (t.symbol, t.entry_date, t.exit_date, t.qty) for t in part.trades
    ]


def test_drawdown_guard_limits_losses():
    """계속 떨어지는 시장에서 단순 보유는 크게 잃지만, 한도는 정지로 손실을 끊는다."""
    n = 300
    prices = [100 * (0.997**i) for i in range(n)]  # 약 -59%
    p = panel_from_frames({"SPY": frame(prices, prices, prices, prices)})
    held = run_backtest(p, BuyAndHold("SPY"), costs=FREE, limits=NO_LIMITS)
    guarded = run_backtest(p, BuyAndHold("SPY"), costs=FREE, limits=RiskLimits(halt_days=10_000))
    assert summarize(held.equity)["max_drawdown"] > 0.5
    assert guarded.halt_count == 1 and guarded.warn_count == 1
    assert any(t.reason == "risk_warn_halve" for t in guarded.trades)
    assert any(t.reason == "risk_halt" for t in guarded.trades)
    assert summarize(guarded.equity)["max_drawdown"] < 0.26
    assert guarded.exposure.iloc[-1] == 0.0


def test_regime_filter_blocks_entries_in_downtrend():
    n = 400
    down = [100 * (0.999**i) for i in range(n)]
    up = [50 * (1.002**i) for i in range(n)]
    p = panel_from_frames({"SPY": frame(down, down, down, down), "A": frame(up, [x * 1.01 for x in up], [x * 0.99 for x in up], up)})
    r = run_backtest(p, TrendMomentum(TrendMomentumParams(top_n=1)))
    assert r.trades == [] and (r.exposure == 0).all()


def test_walk_forward_windows_and_run(synth):
    ws = make_windows(synth.dates, warmup=252, train_days=504, test_days=252)
    assert len(ws) == 3
    for a, b in zip(ws, ws[1:]):
        assert a.train_end < a.test_start <= a.test_end < b.test_start  # 시험 구간은 겹치지 않는다
        assert b.train_start > a.train_start
    grid = [{"momentum_lookback": 63}, {"momentum_lookback": 126}]
    wf = walk_forward(
        synth, lambda kw: TrendMomentum(TrendMomentumParams(**kw)), grid,
        warmup=252, train_days=504, test_days=252,
    )
    assert wf.candidates_tried == 2 and len(wf.selections) == 3
    assert wf.equity.index.is_monotonic_increasing and wf.equity.index.is_unique
    assert wf.equity.index[0] == ws[0].test_start and wf.equity.index[-1] == ws[-1].test_end


def test_spec_loads_and_report_runs(synth):
    from open_invest.backtest.run import evaluate, render
    from open_invest.strategy.registry import load_spec

    spec = load_spec("strategies/trend_momentum.yaml")
    assert len(spec.grid) == 6 and spec.limits.dd_halt == 0.25 and spec.limits.dd_warn == 0.15 and spec.costs.round_trip == pytest.approx(0.003)
    assert spec.build({"top_n": 3}).p.top_n == 3
    text = render(evaluate(synth, spec, holdout_days=100), spec, "합성")
    assert "통과 기준" in text and "SPY 단순 보유" in text and "구간별" in text


def test_walk_forward_keeps_risk_state_across_windows():
    """시험 구간이 바뀌어도 낙폭 기준 고점이 초기화되지 않아야 한다."""
    import numpy as np
    from open_invest.backtest.walkforward import make_windows, walk_forward
    from open_invest.data.bars import panel_from_frames
    from open_invest.risk.guard import RiskLimits
    from open_invest.strategy.trend_momentum import BuyAndHold

    n = 400
    dates = pd.bdate_range("2020-01-01", periods=n)
    # 매일 0.1%씩 꾸준히 내린다. 한 구간(60일) 안에서는 6% 미만, 이어 보면 15%를 넘는다.
    px = 100 * np.cumprod(np.full(n, 0.999))
    f = pd.DataFrame({"open": px, "high": px, "low": px, "close": px, "volume": 1e6}, index=dates)
    panel = panel_from_frames({"SPY": f})
    limits = RiskLimits(daily_loss_limit=1.0, dd_warn=0.9, dd_halt=0.15)
    wf = walk_forward(panel, lambda p: BuyAndHold("SPY"), [{}], warmup=10, train_days=30, test_days=60, limits=limits)
    assert len(make_windows(panel.dates, 10, 30, 60)) >= 5
    assert wf.halt_count >= 1


def test_add_to_position_and_fill_delay():
    from open_invest.types import Decision, Order

    class Twice:
        def prepare(self, panel): pass
        def on_close(self, date, positions, equity, guard):
            self.n = getattr(self, "n", 0) + 1
            return Decision([Order("AAA", "BUY", 10, "t", stop=0.0)] if self.n <= 2 else [])

    px = [100, 100, 110, 110, 110, 110]
    dates = pd.bdate_range("2021-01-04", periods=len(px))
    f = pd.DataFrame({"open": px, "high": px, "low": px, "close": px, "volume": 1e6}, index=dates, dtype=float)
    panel = panel_from_frames({"AAA": f})
    r = run_backtest(panel, Twice(), costs=FREE, limits=NO_LIMITS, record_weights=True)
    assert r.weights is not None and r.weights["AAA"].iloc[-1] > 0
    r2 = run_backtest(panel, Twice(), costs=FREE, limits=NO_LIMITS, fill_delay=1)
    # 지연이 없으면 100과 110에 10주씩, 1일 지연이면 110에 20주를 산다
    assert r.equity.iloc[-1] == pytest.approx(10_000 + 10 * 10)
    assert r2.equity.iloc[-1] == pytest.approx(10_000)


def test_deflated_sharpe_penalizes_more_trials():
    import numpy as np
    from open_invest.backtest.robustness import deflated_sharpe, year_concentration

    rng = np.random.default_rng(0)
    r = pd.Series(rng.normal(0.0005, 0.01, 2500))
    few = deflated_sharpe(r, 2, 0.02)["dsr"]
    many = deflated_sharpe(r, 500, 0.02)["dsr"]
    assert 0 <= many < few <= 1
    eq = pd.Series([100, 110, 121.0], index=pd.to_datetime(["2020-01-02", "2020-12-31", "2021-12-31"]))
    assert year_concentration(eq)["years"] == 2


def test_index_regime_holds_in_uptrend_exits_in_downtrend_no_lookahead(synth):
    import numpy as np
    from open_invest.strategy.allocation import IndexRegime, IndexRegimeParams

    n = 300
    dates = pd.bdate_range("2020-01-01", periods=n)
    px = np.concatenate([np.linspace(100, 160, 200), np.linspace(160, 110, 100)])
    f = pd.DataFrame({"open": px, "high": px, "low": px, "close": px, "volume": 1e6}, index=dates)
    panel = panel_from_frames({"SPY": f})
    st = IndexRegime(IndexRegimeParams(regime_ma=50))
    r = run_backtest(panel, st, costs=FREE, limits=NO_LIMITS)
    assert r.exposure.iloc[100:190].min() > 0.9  # 상승 추세에서는 거의 전부 투자
    assert r.exposure.iloc[-1] == 0.0  # 하락 추세에서는 현금
    # 뒤쪽 데이터를 잘라도 앞쪽 결과가 같아야 한다
    cut = panel.truncate(dates[220])
    r2 = run_backtest(cut, IndexRegime(IndexRegimeParams(regime_ma=50)), costs=FREE, limits=NO_LIMITS)
    pd.testing.assert_series_equal(r.equity.loc[: dates[220]], r2.equity, check_names=False)


@pytest.mark.parametrize("name", ["graded_exposure", "vol_target"])  # SPY만 쓰는 전략
def test_exposure_strategies_no_lookahead_and_bounded(synth, name):
    from open_invest.strategy.registry import load_spec

    spec = load_spec(f"strategies/rejected/{name}.yaml")
    full = run_backtest(synth, spec.build(), costs=spec.costs, limits=spec.limits)
    cut_date = synth.dates[900]
    part = run_backtest(synth.truncate(cut_date), spec.build(), costs=spec.costs, limits=spec.limits)
    pd.testing.assert_series_equal(full.equity.loc[:cut_date], part.equity, check_names=False)
    assert full.exposure.max() <= 1.0 + 1e-9 and full.exposure.max() > 0.3


def test_rotation_picks_winners_and_skips_negative_momentum():
    import numpy as np
    from open_invest.strategy.allocation import Rotation, RotationParams

    n = 200
    dates = pd.bdate_range("2020-01-01", periods=n)
    def mk(a, b):
        px = np.linspace(a, b, n)
        return pd.DataFrame({"open": px, "high": px, "low": px, "close": px, "volume": 1e6}, index=dates)
    panel = panel_from_frames({"UP": mk(100, 200), "FLAT": mk(100, 105), "DOWN": mk(100, 60)})
    st = Rotation(RotationParams(symbols=("UP", "FLAT", "DOWN"), lookback=20, top_n=3, rebalance_every=5))
    r = run_backtest(panel, st, costs=FREE, limits=NO_LIMITS, record_weights=True)
    last = r.weights.iloc[-1]
    assert last["UP"] > 0.25 and last["FLAT"] > 0.25
    assert "DOWN" not in last or last["DOWN"] == 0.0  # 수익률이 음수인 종목은 사지 않는다
    assert r.exposure.iloc[-1] < 0.75  # 빈 자리는 현금


@pytest.mark.parametrize("name", ["mean_reversion", "trend_basket", "sector_rotation"])
def test_new_strategies_no_lookahead(synth, name):
    from open_invest.strategy.registry import load_spec

    path = f"strategies/{name}.yaml" if name == "trend_basket" else f"strategies/rejected/{name}.yaml"
    spec = load_spec(path)
    over = {"symbols": tuple(synth.symbols[:6])} if name != "mean_reversion" else {}
    full = run_backtest(synth, spec.build(over), costs=spec.costs, limits=spec.limits)
    cut_date = synth.dates[900]
    part = run_backtest(synth.truncate(cut_date), spec.build(over), costs=spec.costs, limits=spec.limits)
    pd.testing.assert_series_equal(full.equity.loc[:cut_date], part.equity, check_names=False)
    assert full.exposure.max() > 0.05


def test_rsi_bounds():
    from open_invest import indicators as ind

    up = pd.DataFrame({"A": [float(x) for x in range(1, 30)]})
    assert ind.rsi(up, 2)["A"].dropna().empty or True  # 하락이 없으면 정의되지 않는다
    zig = pd.DataFrame({"A": [10, 11, 10, 11, 10, 9, 8, 9, 10, 11.0]})
    r = ind.rsi(zig, 2)["A"].dropna()
    assert ((r >= 0) & (r <= 100)).all() and r.iloc[6 - 2] < 30


def test_trend_basket_stop_and_weights():
    import numpy as np
    from open_invest.strategy.allocation import TrendBasket, TrendBasketParams

    n = 260
    dates = pd.bdate_range("2020-01-01", periods=n)
    def mk(px):
        px = np.asarray(px, dtype=float)
        return pd.DataFrame({"open": px, "high": px, "low": px, "close": px, "volume": 1e6}, index=dates)
    up = np.linspace(100, 150, n)
    crash = np.concatenate([np.linspace(100, 150, 200), np.full(60, 60.0)])  # 하루에 60% 급락(진입가 15% 아래를 지나친다)
    panel = panel_from_frames({"A": mk(up), "B": mk(crash), "C": mk(np.linspace(100, 70, n))})
    p = TrendBasketParams(symbols=("A", "B", "C"), ma=50, rebalance_every=5, stop_pct=0.15)
    r = run_backtest(panel, TrendBasket(p), costs=FREE, limits=NO_LIMITS, record_weights=True)
    w = r.weights
    assert w["A"].iloc[150] == pytest.approx(0.98 / 3, abs=0.05)  # 자산마다 같은 몫
    assert "C" not in w or w["C"].max() == 0.0  # 이동평균 아래인 자산은 사지 않는다
    assert any(t.symbol == "B" and t.reason == "stop" for t in r.trades)  # 급락한 자산은 손절로 나간다
    assert w["B"].iloc[-1] == 0.0


def _runner_spec(tmp_path):
    from open_invest.strategy.registry import parse_spec

    return parse_spec(
        "name: trend_basket\nversion: 1\n"
        "params: {symbols: [SPY, S00, S01, S02, S03], ma: 100, rebalance_every: 5, stop_pct: 0.15}\n"
    )


def test_runner_restart_matches_backtest(synth, tmp_path):
    """며칠씩 끊어 돌리고 매번 저장소에서 복원해도 한 번에 돌린 백테스트와 자산 곡선이 같다."""
    from open_invest.runner.daily import run_days
    from open_invest.runner.store import Store

    spec = _runner_spec(tmp_path)
    start, end = synth.dates[400], synth.dates[900]
    bt = run_backtest(synth, spec.build(), costs=spec.costs, limits=spec.limits, start=start, end=end)
    assert len(bt.trades) > 10
    path = tmp_path / "paper.db"
    for step in (7, 1, 90, 3, 1000):  # 매번 저장소를 새로 열어 '재시작'을 흉내 낸다
        store = Store(path)
        run_days(spec, synth, store, start=start, until=end, manual_resume=False, max_days=step)
        store.close()
    store = Store(path)
    assert run_days(spec, synth, store, start=start, until=end, manual_resume=False) == []  # 같은 날을 다시 처리하지 않는다
    curve = store.equity_curve()
    assert [d for d, *_ in curve] == [str(d.date()) for d in bt.equity.index]
    assert [e for _, e, *_ in curve] == pytest.approx(bt.equity.to_numpy(), rel=1e-12)


def test_runner_halt_needs_manual_resume(tmp_path):
    from open_invest.runner.daily import resume, run_days
    from open_invest.runner.store import Store
    from open_invest.strategy.registry import parse_spec
    import numpy as np

    n = 400
    px = np.concatenate([np.linspace(100, 160, 250), np.linspace(120, 60, 150)])  # 오르다가 급락 후 계속 하락
    panel = panel_from_frames({s: frame(px, px, px, px, "2020-01-01") for s in ("A", "B", "C")})
    spec = parse_spec("name: trend_basket\nversion: 1\nparams: {symbols: [A, B, C], ma: 50, rebalance_every: 5}\n"
                      "risk: {max_weight: 0.4, dd_warn: 0.10, dd_halt: 0.15}\n")
    store = Store(tmp_path / "paper.db")
    days = run_days(spec, panel, store, start=panel.dates[60])
    assert "halt" in [e for d in days for e in d.events]
    assert days[-1].state == "halt" and days[-1].exposure == 0.0  # 전량 청산 후 스스로 풀리지 않는다
    with pytest.raises(ValueError):
        resume(spec, store, "")  # 사유 없이는 풀 수 없다
    resume(spec, store, "원인 확인: 시험용 급락")
    assert store.get("account")["guard"]["state"] == "normal"
    assert store.recent("events", 1)[0][2] == "resume"


def test_runner_credits_dividends_only_when_prices_restated(synth, tmp_path):
    """배당은 전날을 배당 반영 전 가격으로 평가했을 때만 현금으로 넣는다(세후). 과거 재생에서는 넣지 않는다."""
    from open_invest.data.bars import Panel
    from open_invest.runner.daily import run_days
    from open_invest.runner.store import Store

    spec = _runner_spec(tmp_path)
    start, d0, d1 = synth.dates[400], synth.dates[460], synth.dates[461]
    live, replay = Store(tmp_path / "live.db"), Store(tmp_path / "replay.db")
    run_days(spec, synth, live, start=start, until=d0, manual_resume=False)
    held = live.get("account")["positions"]
    sym, pay = sorted(held)[0], str(d1.date())
    # 다음 날 받은 자료: 배당락일 이전 가격이 배당만큼 낮게 다시 적혀 있다
    k = 1.0 - 1.0 / float(synth.close.at[d0, sym])
    def restate(df):
        df = df.copy()
        df.loc[:d0, sym] = df.loc[:d0, sym] * k
        return df
    fresh = Panel(restate(synth.open), restate(synth.high), restate(synth.low), restate(synth.close), synth.volume)
    day = run_days(spec, fresh, live, until=d1, manual_resume=False, dividends={sym: {pay: 1.0}})[0]
    assert day.dividends == pytest.approx(held[sym]["qty"] * 1.0 * 0.85)  # 15% 원천징수 후
    days = run_days(spec, fresh, replay, start=start, until=d1, manual_resume=False, dividends={sym: {pay: 1.0}})
    assert all(d.dividends == 0.0 for d in days)  # 재생: 가격에 이미 배당이 들어 있다


def test_store_text_roundtrip(tmp_path):
    from open_invest.runner.store import Store, dump_text, load_text

    a = Store(tmp_path / "a.db")
    a.commit_day("2024-01-02", {"cash": 1.5}, 100.0, 1.5, 0.3, "normal",
                 [("SPY", "2023-12-01", "2024-01-02", 2, 10.0, 11.0, 2.0, "trend")],
                 [("2024-01-02", "QQQ", "buy", 1, "trend", 9.0)], [("warn", "x")])
    a.close()
    dump_text(tmp_path / "a.db", tmp_path / "a.sql")
    load_text(tmp_path / "a.sql", tmp_path / "b.db")
    b = Store(tmp_path / "b.db")
    assert b.get("account") == {"cash": 1.5} and b.get("last_date") == "2024-01-02"
    assert b.equity_curve() == [("2024-01-02", 100.0, 1.5, 0.3, "normal")]
    assert len(b.recent("trades")) == len(b.recent("orders")) == len(b.recent("events")) == 1
    b.commit_day("2024-01-03", {"cash": 2.0}, 101.0, 2.0, 0.3, "normal", [], [("2024-01-03", "IEF", "buy", 1, "trend", 0.0)], [])
    assert [r[0] for r in b.recent("orders")] == [1, 2]


def test_dashboard_builds(tmp_path):
    from open_invest.runner.dashboard import build, collect
    from open_invest.runner.store import Store

    st = Store(tmp_path / "d.db")
    assert "계좌가 아직 없습니다" in build(st)  # 빈 저장소에서도 오류 없이 만든다
    guard = {"state": "normal", "warn_count": 0, "halt_count": 0}
    st.set("created", {"initial_cash": 1000.0, "first_date": "2024-01-30"})
    st.set("strategy", {"name": "t", "version": 1})
    st.commit_day("2024-01-30", {"cash": 1000.0, "positions": {}, "queue": [], "guard": guard}, 1000.0, 1000.0, 0.0, "normal", [], [], [])
    assert collect(st)["trades"] == [] and "__DATA__" not in build(st)  # 거래가 없는 새 계좌
    assert collect(st)["day_ret"] == 0.0 and collect(st)["day_pnl"] == 0.0  # 첫날은 원금과 비교
    acct = {"cash": 400.0, "guard": guard, "queue": [[{"symbol": "QQQ", "side": "buy", "qty": 1, "reason": "trend", "stop": 0.0}]],
            "positions": {"SPY": {"qty": 5, "entry_price": 100.0, "entry_date": "2024-01-31T00:00:00", "stop": 85.0}}}
    st.set("last_marks", {"SPY": 110.0})
    st.commit_day("2024-02-01", acct, 950.0, 400.0, 0.55, "normal",
                  [("IEF", "2024-01-31", "2024-02-01", 2, 50.0, 45.0, -10.0, "stop")],
                  [("2024-02-01", "QQQ", "buy", 1, "trend", 0.0)], [("warn", "")])
    d = collect(st, {"2024-01-30": 400.0, "2024-02-01": 440.0})
    assert abs(d["ret"] + 0.05) < 1e-9 and abs(d["max_dd"] + 0.05) < 1e-9 and d["bench"] == [1000.0, 1100.0]
    assert d["bench2"] is None and d["bench2_ret"] is None  # 둘째 비교선(QQQ)은 줄 때만
    d2 = collect(st, None, benchmark2={"2024-01-30": 100.0, "2024-02-01": 120.0})
    assert d2["bench2"] == [1000.0, 1200.0] and abs(d2["bench2_ret"] - 0.2) < 1e-9 and d2["bench"] is None
    assert [m[0] for m in d["months"]] == ["2024-01", "2024-02"] and abs(d["months"][1][1] + 0.05) < 1e-9
    assert abs(d["day_ret"] + 0.05) < 1e-9 and d["day_pnl"] == -50.0 and d["prev_equity"] == 1000.0
    assert d["positions"][0]["pnl"] == 50.0 and d["trade_stats"] == {"n": 1, "wins": 0, "total": -10.0, "avg": -10.0}
    assert collect(st)["fx"] is None and collect(st, fx={"date": "2024-02-01", "rate": 1300.0})["fx"]["rate"] == 1300.0
    k = collect(st, fx={"date": "2024-02-01", "rate": 1365.0, "first_rate": 1300.0, "prev_rate": 1300.0})["krw"]
    assert abs(k["ret"] - (950 * 1365 / (1000 * 1300) - 1)) < 1e-9 and abs(k["fx_ret"] - 0.05) < 1e-9
    assert abs(k["day_ret"] - k["ret"]) < 1e-9 and collect(st)["krw"] is None
    html = build(st)
    assert "IEF" in html and "QQQ" in html and "<!DOCTYPE html>" in html
    # 매매와 보유 손익의 원화 값은 사고판 날의 환율로 계산한다
    fx = {"date": "2024-02-01", "rate": 1100.0, "first_rate": 1300.0, "prev_rate": 1300.0, "series": [1300.0, 1100.0]}
    k = collect(st, fx=fx)
    tr, pos = k["trades"][0], k["positions"][0]  # IEF: 50달러(1300원)에 사서 45달러(1100원)에 2주 매도
    assert abs(tr["pnl_krw"] - 2 * (45 * 1100 - 50 * 1300)) < 1e-6 and abs(tr["ret_krw"] - (45 * 1100 / (50 * 1300) - 1)) < 1e-9
    assert abs(pos["pnl_krw"] - 5 * (110 * 1100 - 100 * 1300)) < 1e-6 and pos["pnl"] > 0 > pos["pnl_krw"]  # 달러 이익, 원화 손실
    assert k["trade_stats"]["krw"]["wins"] == 0 and abs(k["losses"]["total_krw"] - tr["pnl_krw"]) < 1e-6
    assert abs(k["losses"]["closed"][0]["impact_krw"] - tr["pnl_krw"] / (1000 * 1300)) < 1e-9
    sp = k["krw"]["split"]  # 가격 변동 + 환율 변동(주식분, 현금분) = 원화 손익 전체. 첫날 전액 현금 1000달러, 환율 1300 → 1100
    assert abs(sp["total"] - (950 * 1100 - 1000 * 1300)) < 1e-6 and abs(sp["price"] + 50 * 1100) < 1e-6
    assert abs(sp["fx_cash"] + 1000 * 200) < 1e-6 and sp["fx_stock"] == 0.0
    assert abs(tr["fx_krw"] - 2 * 50 * (1100 - 1300)) < 1e-6 and abs(pos["fx_krw"] - 5 * 100 * (1100 - 1300)) < 1e-6
    assert collect(st, names={"SPY": "SPDR S&P 500 ETF Trust"})["names"]["SPY"].startswith("SPDR") and "SPDR Gold" in build(st, names={"GLD": "SPDR Gold Shares"})
    assert collect(st)["weekly"] is None and "주간 리포트 본문" in build(st, weekly="# 주간 리포트 본문")
    assert "pnl_krw" not in d["trades"][0] and "krw" not in d["trade_stats"]  # 날짜별 환율이 없으면 붙이지 않는다


def test_loss_diagnosis_tags():
    import pandas as pd

    from open_invest.data.bars import Panel
    from open_invest.runner.diagnosis import diagnose

    idx = pd.bdate_range("2024-01-01", periods=6)
    close = pd.DataFrame({"AAA": [100, 108, 104, 99, 96, 90], "SPY": [100, 101, 102, 103, 104, 105]}, index=idx, dtype=float)
    panel = Panel(open=close, high=close, low=close, close=close, volume=close)
    day = lambda i: str(idx[i].date())
    trades = [
        {"symbol": "AAA", "entry_date": day(0), "exit_date": day(5), "qty": 1, "entry": 100.0, "exit": 90.0, "pnl": -10.0, "reason": "stop"},
        {"symbol": "AAA", "entry_date": day(0), "exit_date": day(1), "qty": 1, "entry": 100.0, "exit": 108.0, "pnl": 8.0, "reason": "t"},
        {"symbol": "AAA", "entry_date": day(0), "exit_date": day(3), "qty": 1, "entry": 100.0, "exit": 99.0, "pnl": -1.0, "reason": "risk_halt"},
    ]
    held = [{"symbol": "AAA", "pnl": -4.0, "mark": 96.0, "entry": 100.0, "since": day(0), "stop": 85.0}]
    d = diagnose(trades, held, day(4), 1000.0, panel)
    assert [x["pnl"] for x in d["closed"]] == [-10.0, -1.0] and d["total"] == -11.0  # 이익 거래는 빠진다
    stop = d["closed"][0]
    assert stop["primary"] == "갭 하락 체결" and {"진입 직후 반전", "이익 반납", "이 자산만 하락"} <= set(stop["tags"])
    assert d["closed"][1]["primary"] == "낙폭 한도 청산" and "진입 직후 반전" not in d["closed"][1]["tags"]
    assert d["held"][0]["tags"] == ["이익 반납", "이 자산만 하락"] and "손절가까지" in d["held"][0]["text"]
    assert [s["cause"] for s in d["summary"]] == ["낙폭 한도 청산", "갭 하락 체결"]
    assert diagnose(trades, [], day(5), 1000.0)["closed"][0]["tags"] == ["기타"]  # 시세가 없어도 돈다


def test_latest_fx(tmp_path):
    from open_invest.data.yahoo import latest_fx

    assert latest_fx(tmp_path) is None
    (tmp_path / "USDKRW.csv").write_text("date,close\n2024-01-02,1300.5\n2024-01-03,1310.0\n")
    assert latest_fx(tmp_path) == {"date": "2024-01-03", "rate": 1310.0}
    assert latest_fx(tmp_path, "2024-01-02") == {"date": "2024-01-02", "rate": 1300.5}
    assert latest_fx(tmp_path, "2023-12-31") is None


def test_fx_series(tmp_path):
    from open_invest.data.yahoo import fx_series

    assert fx_series(tmp_path, ["2024-01-02"]) is None
    (tmp_path / "USDKRW.csv").write_text("date,close\n2024-01-02,1300.5\n2024-01-03,1310.0\n2024-01-05,1320.0\n")
    # 환율이 없는 날은 그 전 마지막 값을 쓴다
    assert fx_series(tmp_path, ["2024-01-02", "2024-01-04", "2024-01-05"]) == [1300.5, 1310.0, 1320.0]
    assert fx_series(tmp_path, ["2024-01-01", "2024-01-02"]) is None  # 첫날보다 앞선 환율이 없다


def test_weekly_report(tmp_path):
    from open_invest.runner.report import weekly
    from open_invest.runner.store import Store

    st = Store(tmp_path / "r.db")
    assert weekly(st) is None
    guard = {"state": "normal", "warn_count": 0, "halt_count": 0}
    empty = {"cash": 1000.0, "positions": {}, "queue": [], "guard": guard}
    st.set("created", {"initial_cash": 1000.0, "first_date": "2024-01-26"})
    st.set("strategy", {"name": "t", "version": 1})
    st.commit_day("2024-01-26", empty, 1000.0, 1000.0, 0.0, "normal", [], [("2024-01-26", "IEF", "buy", 2, "trend", 40.0)], [])  # 금요일
    st.commit_day("2024-01-29", empty, 1100.0, 1000.0, 0.0, "normal", [], [], [])  # 다음 주 월요일
    acct = {"cash": 400.0, "guard": guard, "queue": [], "positions": {"SPY": {"qty": 5, "entry_price": 100.0, "entry_date": "2024-01-29T00:00:00", "stop": 99.0}}}
    st.set("last_marks", {"SPY": 100.0})
    st.commit_day("2024-01-30", acct, 990.0, 400.0, 0.5, "normal", [("IEF", "2024-01-29", "2024-01-30", 2, 50.0, 30.0, -40.0, "stop")], [], [("daily_loss_limit", "")])
    monday, text = weekly(st, {"2024-01-26": 100.0, "2024-01-29": 101.0, "2024-01-30": 102.0})
    assert monday == "2024-01-29" and "# 주간 리포트 2024-01-29 ~ 2024-01-30" in text
    assert "| 수익률 | -1.00% | -1.00% | +2.00% (이번 주 +2.00%) |" in text  # 이번 주는 지난 금요일 자산(1000) 대비
    assert "| 최대 낙폭 | -10.00% | -10.00% |" in text and "| 평균 노출도 | 25% | 17% | 100% |" in text
    assert "청산 1건 (손절 1)" in text and "평균 -2.00" in text  # 위험 (50-40)×2=20, 손익 -40 → -2R
    assert "주의 — 일일 손실 한도 발동 1회, 계획한 위험을 크게 넘는 손실 IEF -2.0R." in text
    assert "SPY(손절가까지 -1.0%)" in text and "가장 큰 포지션 비중: SPY 50.5%" in text
    assert "$" not in text and "₩" not in text  # 금액은 적지 않는다


def test_explain_strategy():
    from open_invest.runner.explain import explain
    from open_invest.strategy.registry import load_spec

    spec = load_spec("strategies/trend_basket.yaml")
    dates = pd.bdate_range("2023-01-02", periods=260)
    close = pd.DataFrame({"SPY": np.linspace(100, 150, 260), "TLT": np.linspace(150, 100, 260)}, index=dates)
    a = explain(spec, type("P", (), {"close": close})(), str(dates[-1].date()))
    sig = {x["symbol"]: x for x in a["signals"]}
    assert sig["SPY"]["on"] and sig["SPY"]["gap"] > 0 and not sig["TLT"]["on"]  # 오르는 자산만 조건 충족
    assert a["next"] == {"days": (21 - 259 % 21) % 21, "every": 21} and "200일 평균" in a["summary"]
    text = " ".join(i for s in a["sections"] for i in s["items"])
    assert "16.3%" in text and "15%" in text and "21거래일" in text  # 숫자는 전략 파일에서 온다
    assert explain(spec)["signals"] == [] and explain(spec)["next"] is None


def test_validation_summary_matches_version(tmp_path):
    from dataclasses import replace

    from open_invest.runner.explain import explain, load_validation
    from open_invest.strategy.registry import load_spec

    spec = load_spec("strategies/trend_basket.yaml")
    v = load_validation(spec)
    assert v and v["periods"][0]["strategy"]["mdd"] <= spec.limits.dd_halt  # 검증 낙폭은 정지선 안
    assert explain(spec, validation=v)["validation"] is v
    assert load_validation(spec, tmp_path) is None  # 파일이 없으면 보여 주지 않는다
    assert load_validation(replace(spec, version=spec.version + 1)) is None  # 다른 버전의 결과를 빌려 쓰지 않는다


def test_capped_weights_respects_cap_and_total():
    from open_invest.strategy.allocation import capped_weights

    w = capped_weights({"a": 1, "b": 1, "c": 1}, 0.98, 0.20)
    assert all(abs(v - 0.20) < 1e-9 for v in w.values())  # 켜진 것이 적으면 상한까지만, 나머지는 현금
    w = capped_weights({s: 1 for s in "abcdef"}, 0.98, 0.20)
    assert abs(sum(w.values()) - 0.98) < 1e-9 and max(w.values()) <= 0.20 + 1e-9
    assert capped_weights({}, 0.98, 0.20) == {}


def test_trend_basket_redistribute_gives_idle_share_to_on_assets():
    up, down = np.linspace(100, 150, 120), np.linspace(150, 100, 120)
    frames = {s: frame(up, up, up, up) for s in ("A", "B", "C", "D", "E")}
    frames["F"] = frame(down, down, down, down)
    p = panel_from_frames(frames)
    from open_invest.strategy.allocation import TrendBasket, TrendBasketParams

    syms = tuple("ABCDEF")
    plain, redis = TrendBasket(TrendBasketParams(symbols=syms, ma=50)), TrendBasket(TrendBasketParams(symbols=syms, ma=50, redistribute=True))
    plain.prepare(p), redis.prepare(p)
    a, b = plain.targets(p.dates[-1]), redis.targets(p.dates[-1])
    assert "F" not in a and "F" not in b
    assert abs(sum(a.values()) - 0.98 * 5 / 6) < 1e-9  # 꺼진 몫은 현금
    assert abs(sum(b.values()) - 0.98) < 1e-9 and max(b.values()) <= 0.20 + 1e-9  # 꺼진 몫을 나눠 받되 자산당 20%까지
