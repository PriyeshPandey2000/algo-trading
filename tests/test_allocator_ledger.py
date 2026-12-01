"""Position sizing / allocation (risk layer) and portfolio accounting (ledger)."""

from __future__ import annotations

import pandas as pd
import pytest
from execution.scenarios import scenario_cost_model

from india_algo.costs import CostModel, load_cost_schedule
from india_algo.portfolio import DuplicateFillError, Fill, Ledger, ReconciliationError
from india_algo.risk import RiskLimits, Snapshot, allocate
from india_algo.strategies import Candidate, ScriptedStrategy

D = pd.Timestamp("2024-03-01")
STRAT = ScriptedStrategy({}, {"A": 2.0, "B": 2.0, "C": 2.0}, {})


def snap(equity=1_000_000, cash=None, exposure=0.0, n_open=0, held=frozenset(), pending=None):
    return Snapshot(D, equity, equity - exposure if cash is None else cash, exposure, n_open, held, pending or {})


def lim(**kw):
    base = dict(risk_per_trade=0.005, max_positions=10, max_exposure_pct=1.0, max_position_pct=1.0,
                cash_buffer_pct=0.0, gap_buffer_pct=0.0, max_adv_participation=None)
    base.update(kw)
    return RiskLimits(**base)


def cand(sym, close=100.0, atr=2.0, score=1.0):
    return Candidate(sym, score, atr, close)


# ---- allocator --------------------------------------------------------------------------
def test_risk_based_quantity_by_hand():
    (it,), rej = allocate([cand("A")], snap(), lim(), STRAT, 0.0)
    assert it.qty == 1250 and it.binding == "RISK" and rej == []     # 1,000,000*0.5% / (2*2.0)


def test_quantity_is_whole_shares_rounded_down():
    (it,), _ = allocate([cand("A", atr=3.0)], snap(), lim(), STRAT, 0.0)
    assert it.qty == 833                                             # 5000/6 = 833.33 -> 833


@pytest.mark.parametrize("limits,expected", [
    (dict(max_position_pct=0.05), "MAX_POSITION_PCT"),               # 5% of 1M / 100 = 500
    (dict(max_adv_participation=0.05), "ADV_PARTICIPATION"),
])
def test_other_limits_can_bind(limits, expected):
    (it,), _ = allocate([cand("A")], snap(), lim(**limits), STRAT, 0.0, adv_lookup=lambda s: 1000.0)
    assert it.binding == expected and it.qty < 1250


def test_exposure_limit_and_cash_never_exceeded_no_leverage():
    s = snap(equity=100_000, cash=100_000)
    intents, rej = allocate([cand("A", atr=0.4), cand("B", atr=0.4), cand("C", atr=0.4)], s, lim(), STRAT, 0.00135)
    spent = sum(i.reserved_cash for i in intents)
    assert spent <= 100_000 + 1e-6                                   # never reserves more than cash
    assert [i.symbol for i in intents] == ["A", "B"] and rej[0].symbol == "C"     # rank order priority
    assert intents[0].binding == "RISK" and intents[1].binding == "CASH"
    assert rej[0].reason.startswith("ZERO_QTY")


def test_max_positions_counts_open_and_accepted_and_rejects_rest():
    intents, rej = allocate([cand("A"), cand("B"), cand("C")], snap(n_open=1), lim(max_positions=3), STRAT, 0.0)
    assert [i.symbol for i in intents] == ["A", "B"] and rej[0].reason == "MAX_POSITIONS"


def test_pending_orders_and_held_symbols_are_not_duplicated():
    intents, rej = allocate([cand("A"), cand("B")], snap(held=frozenset({"A"}), pending={"B": 1000.0}, n_open=1),
                            lim(), STRAT, 0.0)
    assert intents == [] and rej == []                               # duplicate entries prevented silently


def test_gap_and_buffers_reduce_quantity():
    a, _ = allocate([cand("A", atr=0.4)], snap(equity=100_000, cash=100_000), lim(), STRAT, 0.0)
    b, _ = allocate([cand("A", atr=0.4)], snap(equity=100_000, cash=100_000),
                    lim(gap_buffer_pct=0.02, cash_buffer_pct=0.01, risk_per_trade=0.05), STRAT, 0.0)
    assert a[0].qty == 625 and b[0].qty < 1000 and b[0].binding == "CASH"


def test_bad_stop_distance_rejected():
    s = ScriptedStrategy({}, {"A": 2.0}, {}, stop_mult=0.0)
    _, rej = allocate([cand("A")], snap(), lim(), s, 0.0)
    assert rej[0].reason == "BAD_STOP_DISTANCE"


def test_risk_limits_validation_blocks_leverage():
    for kw in (dict(max_exposure_pct=1.5), dict(risk_per_trade=0.2), dict(max_positions=0)):
        with pytest.raises(ValueError):
            RiskLimits(**kw)


# ---- ledger ------------------------------------------------------------------------------
def ledger(cash=1_000_000, slip=0.0, real=False):
    cm = CostModel(load_cost_schedule("config/costs/india_equity.yaml")) if real else scenario_cost_model()
    return Ledger(cash, cm, stop_slippage_bps=slip)


def fill(side, qty, px, day, kind, tid, sym="A"):
    return Fill(sym, side, qty, px, pd.Timestamp(day), 1, kind, tid, ref_price=px)


def test_cash_flow_by_hand_scenario_costs():
    L = ledger()
    L.apply_fill(fill("BUY", 100, 1000.0, "2024-03-01", "ENTRY", "t1"), atr=20, stop=960)
    # cost 100,000 + (20 + 0.1% + 0.015%) = 100,000 + 135
    assert L.cash == pytest.approx(1_000_000 - 100_135) and L.gross_cash == 900_000
    L.mark(pd.Timestamp("2024-03-01"), {"A": 1010.0})
    L.apply_fill(fill("SELL", 100, 1100.0, "2024-03-05", "EXIT_SIGNAL", "t2"))
    t = L.trades[0]
    assert t["gross_pnl"] == 10_000 and t["total_charges"] == pytest.approx(135 + 20 + 110)
    assert t["net_pnl"] == pytest.approx(10_000 - 265) and L.cash == pytest.approx(1_000_000 + t["net_pnl"])
    assert L.gross_cash == 1_010_000 and t["product"] == "delivery"


def test_same_day_round_trip_is_reclassified_intraday_with_real_schedule():
    L = ledger(real=True)
    L.apply_fill(fill("BUY", 1000, 100.0, "2026-12-01", "ENTRY", "t1"), atr=2, stop=96)
    delivery_buy = L.positions["A"].entry_charges.total
    L.apply_fill(fill("SELL", 1000, 101.0, "2026-12-01", "EXIT_STOP", "t2"))
    t = L.trades[0]
    assert t["product"] == "intraday"
    assert t["entry_charges"] < delivery_buy                         # no STT on the buy leg, 0.003% stamp
    assert t["chg_dp"] == 0.0                                        # no DP charge on an intraday round trip
    assert L.cash == pytest.approx(1_000_000 + t["net_pnl"])


def test_stop_slippage_is_separate_and_reduces_cash_not_gross():
    L = ledger(slip=10.0)
    L.apply_fill(fill("BUY", 100, 100.0, "2024-03-01", "ENTRY", "t1"), atr=2, stop=96)
    L.apply_fill(fill("SELL", 100, 96.0, "2024-03-04", "EXIT_STOP", "t2"))
    t = L.trades[0]
    assert t["exit_price_effective"] == pytest.approx(95.904) and t["stop_slippage"] == pytest.approx(9.6)
    assert L.gross_cash == 1_000_000 - 400


def test_duplicates_partials_shorts_and_leverage_rejected():
    L = ledger(cash=10_000)
    L.apply_fill(fill("BUY", 10, 100.0, "2024-03-01", "ENTRY", "t1"), atr=2, stop=96)
    with pytest.raises(DuplicateFillError):
        L.apply_fill(fill("BUY", 10, 100.0, "2024-03-01", "ENTRY", "t1"))
    with pytest.raises(ReconciliationError, match="duplicate entry"):
        L.apply_fill(fill("BUY", 1, 100.0, "2024-03-01", "ENTRY", "t2"))
    with pytest.raises(ReconciliationError, match="partial"):
        L.apply_fill(fill("SELL", 5, 100.0, "2024-03-02", "EXIT_SIGNAL", "t3"))
    with pytest.raises(ReconciliationError, match="no ledger position"):
        L.apply_fill(fill("SELL", 5, 100.0, "2024-03-02", "EXIT_SIGNAL", "t4", sym="Z"))
    with pytest.raises(ReconciliationError, match="LEVERAGE"):
        L.apply_fill(fill("BUY", 1000, 100.0, "2024-03-02", "ENTRY", "t5", sym="B"), atr=2, stop=96)


def test_mark_to_market_stale_marks_and_bars_held():
    L = ledger()
    L.apply_fill(fill("BUY", 10, 100.0, "2024-03-01", "ENTRY", "t1"), atr=2, stop=96)
    r1 = L.mark(pd.Timestamp("2024-03-01"), {"A": 103.0})
    r2 = L.mark(pd.Timestamp("2024-03-04"), {})                      # no bar -> stale mark at 103
    assert r1["positions_value"] == 1030 and r2["positions_value"] == 1030 and r2["stale_marks"] == 1
    p = L.positions["A"]
    assert p.bars_held == 2 and p.highest_close == 103.0
    assert L.liquidation_cost_estimate(pd.Timestamp("2024-03-04")) > 0


def test_reconcile_detects_cash_and_position_differences():
    L = ledger()
    L.apply_fill(fill("BUY", 10, 100.0, "2024-03-01", "ENTRY", "t1"), atr=2, stop=96)
    L.reconcile(L.gross_cash, {"A": 10})
    with pytest.raises(ReconciliationError, match="gross cash"):
        L.reconcile(L.gross_cash + 5, {"A": 10})
    with pytest.raises(ReconciliationError, match="positions"):
        L.reconcile(L.gross_cash, {"A": 11})
