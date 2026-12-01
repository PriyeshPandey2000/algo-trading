"""Chronological splits, OOS guard, walk-forward, sensitivity, cost stress, regimes."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from conftest import ist, make_daily

from india_algo.adjustments import DataStatus, GateResult
from india_algo.backtesting.config import load_backtest_settings
from india_algo.backtesting.data import MarketData
from india_algo.costs import load_cost_schedule
from india_algo.marketdata.store import ParquetStore
from india_algo.research.oos_guard import OOSContaminationError, OOSGuard
from india_algo.research.protocol import run_protocol, write_protocol_report
from india_algo.research.splits import chronological_split, rolling_folds
from india_algo.research.walkforward import (
    Runner,
    bootstrap_expectancy_ci,
    cost_stress,
    parameter_grid,
    regime_breakdown,
    scale_schedule,
    sensitivity,
    walk_forward,
    with_params,
)
from india_algo.synthetic import make_market

SESS = list(pd.bdate_range("2020-01-01", periods=1000))
BASE = load_backtest_settings("config/backtest.yaml")


# ---- splits ------------------------------------------------------------------------------
def test_chronological_split_is_contiguous_ordered_and_disjoint():
    w = chronological_split(SESS, 0.5, 0.25)
    assert w["train"].start == SESS[0] and w["oos"].end == SESS[-1]
    assert w["train"].end < w["validation"].start <= w["validation"].end < w["oos"].start
    idx = {d: i for i, d in enumerate(SESS)}
    assert idx[w["validation"].start] == idx[w["train"].end] + 1 and idx[w["oos"].start] == idx[w["validation"].end] + 1
    with pytest.raises(ValueError):
        chronological_split(SESS, 0.8, 0.3)
    with pytest.raises(ValueError):
        chronological_split(SESS[:5])


@pytest.mark.parametrize("anchored", [False, True])
def test_rolling_folds_test_windows_never_overlap_and_follow_training(anchored):
    folds = rolling_folds(SESS, 300, 100, anchored=anchored, embargo=5)
    assert len(folds) == 6                                                     # starts 0,100,...,500
    for f in folds:
        assert f.train.end < f.test.start
        assert SESS.index(f.test.start) - SESS.index(f.train.end) == 6          # embargo of 5 sessions
    for a, b in zip(folds, folds[1:], strict=False):
        assert a.test.end < b.test.start
        if anchored:
            assert a.train.start == b.train.start == SESS[0]
    with pytest.raises(ValueError):
        rolling_folds(SESS[:50], 300, 100)


# ---- OOS guard ---------------------------------------------------------------------------
def test_oos_guard_allows_one_parameter_set_and_flags_second_look(tmp_path):
    g = OOSGuard(tmp_path / "led.json")
    t1 = g.register("w", "data", "p1", now=ist(2026, 12, 1))
    assert t1.first_evaluation and not t1.contaminated
    assert not g.register("w", "data", "p1", now=ist(2026, 12, 2)).contaminated          # same params again: fine
    with pytest.raises(OOSContaminationError):
        g.register("w", "data", "p2", now=ist(2026, 12, 3))
    t3 = g.register("w", "data", "p2", now=ist(2026, 12, 3), acknowledge_contamination=True)
    assert t3.contaminated
    assert g.register("other-window", "data", "p3", now=ist(2026, 12, 4)).first_evaluation


# ---- parameters --------------------------------------------------------------------------
def test_with_params_dotted_paths_and_unknown_keys():
    s = with_params(BASE, {"strategy.stop_atr_mult": 3.5, "risk.max_positions": 4})
    assert s.strategy.stop_atr_mult == 3.5 and s.risk.max_positions == 4
    assert BASE.strategy.stop_atr_mult == 2.0                                   # original unchanged (frozen)
    with pytest.raises(KeyError):
        with_params(BASE, {"strategy.nonsense": 1})
    with pytest.raises(ValueError):
        with_params(BASE, {"risk.max_exposure_pct": 2.0})                       # leverage rejected on update too


def test_parameter_grid_cartesian():
    g = parameter_grid({"a": [1, 2], "b": [3, 4, 5]})
    assert len(g) == 6 and {"a": 2, "b": 5} in g


def test_scale_schedule_scales_amounts_not_tax_rate():
    sch = load_cost_schedule("config/costs/india_equity.yaml")
    x2 = scale_schedule(sch, 2.0)
    assert x2.components["brokerage"].periods[0].values["flat_per_order"] == 40.0
    assert x2.components["stt"].periods[0].values["delivery_buy"] == 0.002
    assert x2.components["gst"].periods[0].values["rate"] == 0.18               # tax rate unchanged
    assert x2.components["dp"].periods[0].values["gst_applies"] == 1.0
    z = scale_schedule(sch, 0.0)
    assert z.components["brokerage"].periods[0].values["flat_per_order"] == 0.0


def test_bootstrap_ci_straddles_zero_for_noise_and_excludes_it_for_edge():
    rng = np.random.default_rng(0)
    noise = pd.DataFrame({"net_pnl": rng.normal(0, 100, 60)})
    edge = pd.DataFrame({"net_pnl": rng.normal(300, 50, 60)})
    assert not bootstrap_expectancy_ci(noise)["ci_excludes_zero"]
    assert bootstrap_expectancy_ci(edge)["ci_excludes_zero"]
    assert bootstrap_expectancy_ci(noise.head(3))["ci"] is None


# ---- walk-forward / stress / protocol on a small synthetic market -------------------------
@pytest.fixture(scope="module")
def runner():
    bars, bench = make_market(10, years=4.5, seed=3, edge=True)
    md = MarketData(bars, bench, "NSE:NIFTY50-INDEX", GateResult(DataStatus.SYNTHETIC, ["t"]))
    return Runner(md)


def test_walk_forward_structure_chaining_and_honest_warnings(runner):
    ss = runner.md.sessions()
    folds = rolling_folds(ss, 420, 126)[:2]
    wf = walk_forward(runner, BASE, {"strategy.stop_atr_mult": [1.5, 2.5]}, folds, min_trades=3)
    assert len(wf.table) == 2 and set(wf.param_frequency) == {"strategy.stop_atr_mult"}
    for fr in wf.folds:
        assert fr.fold.train.end < fr.fold.test.start                           # parameters never see the test window
        assert fr.test.metrics["start"] >= fr.fold.test.start.date().isoformat()
    assert wf.oos_equity.index.is_monotonic_increasing and len(wf.oos_equity) == sum(len(f.test.equity) for f in wf.folds)
    assert any("fewer than 5 folds" in w for w in wf.warnings)
    assert any("starts flat" in w for w in wf.warnings)


def test_sensitivity_returns_one_row_per_value(runner):
    w = chronological_split(runner.md.sessions())["train"]
    df = runner.__class__(runner.md)
    out = sensitivity(df, BASE, "strategy.stop_atr_mult", [1.5, 2.0, 3.0], w)
    assert list(out["strategy.stop_atr_mult"]) == [1.5, 2.0, 3.0] and len(out) == 3


def test_cost_stress_ordering_zero_friction_is_best_and_worse_costs_hurt(runner):
    w = chronological_split(runner.md.sessions())["train"]
    st = cost_stress(runner, BASE, w).set_index("variant")
    assert st.loc["zero_friction", "charges_inr"] == 0.0
    r = st["total_return_pct"]
    assert r["zero_friction"] >= r["base"] >= r["charges_x2"]
    assert r["base"] >= r["charges_x2_slippage_x3"]
    assert st.loc["charges_x2", "charges_inr"] > st.loc["base", "charges_inr"]


def test_regime_breakdown_partitions_sessions(runner):
    w = chronological_split(runner.md.sessions())["train"]
    res = runner.run(BASE, w)
    rb = regime_breakdown(res, runner.md.benchmark["close"], sma=100)
    assert rb["sessions"].sum() == len(res.equity) - 1                          # every return day classified once
    assert set(rb["regime"]) <= {"benchmark_above_sma", "benchmark_below_sma", "warmup"}


def test_protocol_single_oos_look_and_second_look_raises(runner, tmp_path):
    grid = {"strategy.stop_atr_mult": [2.0, 3.0]}
    guard = OOSGuard(tmp_path / "oos.json")
    pr = run_protocol(runner, BASE, grid, guard=guard, now=ist(2026, 12, 1), min_trades=3,
                      wf_train_sessions=300, wf_test_sessions=100)
    assert pr.windows["train"].end < pr.windows["validation"].start < pr.windows["oos"].start
    assert pr.oos_result.metrics["start"] >= pr.windows["oos"].start.date().isoformat()
    assert not pr.oos_contaminated
    assert any("SYNTHETIC" in line or "UNVERIFIED" in line or "Data status" in line for line in pr.verdict_lines)
    assert any("survivorship" in line.lower() for line in pr.verdict_lines)
    p = write_protocol_report(pr, tmp_path / "out", runner.md.benchmark["close"])
    assert p.exists() and (tmp_path / "out/oos/report.html").exists() and (tmp_path / "out/walk_forward_folds.csv").exists()
    # a different grid => different chosen params would be a second OOS look
    pr2_grid = {"strategy.stop_atr_mult": [3.0]}
    if pr.chosen != {"strategy.stop_atr_mult": 3.0}:
        with pytest.raises(OOSContaminationError):
            run_protocol(runner, BASE, pr2_grid, guard=guard, now=ist(2026, 12, 2), min_trades=3,
                         wf_train_sessions=300, wf_test_sessions=100)


# ---- store helper ------------------------------------------------------------------------
def test_set_adjustment_status_keeps_data_hash(tmp_path):
    st = ParquetStore(tmp_path)
    m0 = st.write("NSE:A-EQ", make_daily(n=10), ist(2026, 12, 1))
    m1 = st.set_adjustment_status("NSE:A-EQ", "adjusted", "checked")
    assert m1.adjustment_status == "adjusted" and m1.content_sha256 == m0.content_sha256
    assert st.read_meta("NSE:A-EQ").notes == "checked"
    with pytest.raises(FileNotFoundError):
        st.set_adjustment_status("NSE:NOPE-EQ", "adjusted")


def test_synthetic_generator_is_deterministic_valid_and_tick_aligned():
    a, ba = make_market(3, years=1, seed=4)
    b, bb = make_market(3, years=1, seed=4)
    pd.testing.assert_frame_equal(a["NSE:SYN000-EQ"], b["NSE:SYN000-EQ"])
    df = a["NSE:SYN001-EQ"]
    assert (df["high"] >= df[["open", "close"]].max(axis=1)).all() and (df["low"] <= df[["open", "close"]].min(axis=1)).all()
    assert ((df["close"] / 0.05).round(6) % 1 == 0).all()
    null, _ = make_market(3, years=1, seed=4, edge=False)
    edge, _ = make_market(3, years=1, seed=4, edge=True)
    assert not edge["NSE:SYN000-EQ"].equals(null["NSE:SYN000-EQ"])
