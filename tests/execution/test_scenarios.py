"""Scenario expectations (hand-computed) through the real strategy -> allocator -> Nautilus -> ledger stack."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from execution import scenarios as S

SC = S.build()


@pytest.mark.parametrize("name", [k for k, v in SC.items() if v.expected or k == "S8b"])
def test_fills_match_hand_computed_expectations(name):
    sc = SC[name]
    er = S.run(sc)
    assert S.trades_view(er) == sc.expected


@pytest.mark.parametrize("name", [k for k, v in SC.items() if v.expected])
def test_daily_equity_matches_independent_oracle(name):
    sc, cost = SC[name], S.scenario_cost_model()
    er = S.run(sc, cost=cost)
    got = pd.Series({r["date"]: r["equity"] for r in er.ledger.equity_rows})
    exp = S.oracle_equity(sc, cost)
    assert len(got) == len(S.DATES)                       # every session marked, incl. the final one
    assert (got - exp).abs().max() < 0.01


def test_s1_risk_sizing_trailing_stop_and_costs_by_hand():
    er = S.run(SC["S1"])
    t = er.ledger.trades[0]
    # qty = floor(1,000,000 * 0.5% / (2*ATR 2.0)) = 1250; stop 101-4=97 -> trails to 100 (hc 106 - 3*2)
    assert t["qty"] == 1250 and t["initial_stop"] == 97.0 and t["final_stop"] == 100.0
    assert t["exit_price_engine"] == 100.0 and t["gross_pnl"] == pytest.approx(-1250.0)
    # entry 126,250: 20 + 0.1%*126250 + 0.015%*126250 ; exit 125,000: 20 + 0.1%*125000
    assert t["entry_charges"] == pytest.approx(20 + 126.25 + 18.94, abs=0.011)
    assert t["exit_charges"] == pytest.approx(20 + 125.0)
    assert t["net_pnl"] == pytest.approx(-1250 - t["total_charges"])
    assert er.ledger.cash == pytest.approx(1_000_000 + t["net_pnl"])


def test_s2_all_three_filled_in_ample_cash_and_stops_resting():
    er = S.run(SC["S2"])
    assert {f["symbol"] for f in er.ledger.fills} == {"A", "B", "C"}
    assert set(er.ledger.positions) == {"A", "B", "C"}


def test_s3_rank_priority_and_cash_limited_quantity_without_denial():
    sc = SC["S3"]
    er = S.run(sc)
    fills = {f["symbol"]: f for f in er.ledger.fills}
    assert set(fills) == {"A", "B"}                       # C (lowest rank) gets nothing
    assert fills["A"]["qty"] == 625                       # risk-bound: floor(100k*0.5%/0.8)
    cost = S.scenario_cost_model()
    rate = cost.buy_cost_rate(S.DATES[2].date())          # (20 + 0.1% + 0.015%)/100000 = 0.00135
    # allocator at close: B cash room = 100000 - A reserved(625*100*(1+rate))
    alloc_b = math.floor((100_000 - 625 * 100 * (1 + rate)) / (100 * (1 + rate)))
    # at the open: A's fill is already booked, then B re-checks cash with the 1.5% exec buffer
    a_charges = cost.leg(S.DATES[3].date(), "BUY", 625, 100.0, "delivery").total
    avail = 100_000 - 625 * 100 - a_charges
    open_b = math.floor(avail / (100 * 1.015 * (1 + rate)))
    assert fills["B"]["qty"] == min(alloc_b, open_b) and fills["B"]["qty"] > 0
    assert er.ledger.cash >= 0
    assert "ENTRY_QTY_REDUCED_AT_OPEN" in set(er.decisions["event"])
    assert not er.decisions[er.decisions["symbol"] == "C"]["event"].isin(["ENTRY_FILLED"]).any()


def test_s8_missing_candle_stale_mark_and_stop_next_available_session():
    er = S.run(SC["S8"])
    t = [t for t in er.ledger.trades if t["symbol"] == "B"][0]
    assert t["exit_day"] == S.DATES[6] and t["exit_price_engine"] == 96.0
    rows = {r["date"]: r for r in er.ledger.equity_rows}
    assert rows[S.DATES[5]]["stale_marks"] == 1          # B had no d5 bar: carried at last close
    assert er.ledger.stale_mark_count == 1


def test_s8b_order_expires_when_next_session_has_no_candle_and_never_fills_later():
    er = S.run(SC["S8b"])
    assert er.ledger.fills == []
    ev = er.decisions
    assert "ENTRY_EXPIRED_NO_SESSION" in set(ev["event"])


def test_open_spread_slippage_applies_to_entry_and_is_reconciled():
    er = S.run(SC["S1"], assumptions=S.zero_slip(open_half_spread_bps=5.0))
    entry = [f for f in er.ledger.fills if f["kind"] == "ENTRY"][0]
    assert entry["price"] == 101.05                       # 101*(1+5bps)=101.0505 -> nearest 0.05
    t = er.ledger.trades[0]
    assert t["entry_ref_price"] == 101.0 and t["initial_stop"] == 97.05


def test_stop_slippage_is_a_separate_ledger_line():
    er = S.run(SC["S1"], assumptions=S.zero_slip(stop_slippage_bps=10.0))
    t = er.ledger.trades[0]
    assert t["exit_price_engine"] == 100.0 and t["exit_price_effective"] == pytest.approx(99.9)
    assert t["stop_slippage"] == pytest.approx(125.0)
    assert er.ledger.stop_slippage_total == pytest.approx(125.0)
    # engine cash == gross cash (reconciliation passed inside the run); our cash is lower by slippage+charges
    assert er.engine_cash == pytest.approx(er.ledger.gross_cash)
    assert er.ledger.cash == pytest.approx(er.ledger.gross_cash - er.ledger.total_charges.total - 125.0)


def test_final_reconciliation_values():
    er = S.run(SC["S2"])
    assert er.engine_cash == pytest.approx(er.ledger.gross_cash)
    assert er.order_count == 6                            # 3 entries + 3 protective stops
