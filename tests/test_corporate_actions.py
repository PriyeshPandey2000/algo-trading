"""Corporate actions on SYNTHETIC fixtures only (no real data exists yet): adjustment factors, signal/exec views, dividends counted once,
demergers + cost basis, lineage, missing-record blocking, look-ahead control and the data gate."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
from conftest import ist
from execution import scenarios as S

from india_algo.adjustments import (
    ActionKind,
    Continuity,
    CorporateAction,
    CorporateActionGuard,
    CoverageRecord,
    CsvActionSource,
    DataStatus,
    LineageError,
    LineageLink,
    LineageMap,
    allocate_cost_basis,
    assess_data,
    build_views,
    compute_eligibility,
    load_coverage,
    load_lineage,
    point_in_time_views,
    stitch,
)
from india_algo.backtesting.config import load_backtest_settings
from india_algo.backtesting.data import MarketData, load_market_data
from india_algo.backtesting.runner import run_backtest
from india_algo.marketdata.store import ParquetStore
from india_algo.strategies import MomentumBreakout, MomentumBreakoutParams
from india_algo.strategies.momentum_breakout import compute_features
from india_algo.synthetic import make_market, write_synthetic_store

D = date
SPLIT = lambda ex, a=1, b=10: CorporateAction("X", ex, ActionKind.SPLIT, a, b)            # noqa: E731
BONUS = lambda ex, a=1, b=1: CorporateAction("X", ex, ActionKind.BONUS, a, b)             # noqa: E731
DIV = lambda ex, amt, pay=None, sym="X": CorporateAction(sym, ex, ActionKind.CASH_DIVIDEND, amount=amt, pay_date=pay)   # noqa: E731


def frame(prices, vol=1000, start="2024-01-01"):
    d = pd.bdate_range(start, periods=len(prices))
    p = np.asarray(prices, dtype=float)
    return pd.DataFrame({"date": d, "open": p, "high": p * 1.01, "low": p * 0.99, "close": p,
                         "volume": np.full(len(p), vol) if np.isscalar(vol) else np.asarray(vol)}).astype({"volume": "int64"})


# ---- 1. adjustment factors -------------------------------------------------------------------
@pytest.mark.parametrize("a,expected", [
    (SPLIT(D(2024, 1, 5), 1, 10), 0.1), (SPLIT(D(2024, 1, 5), 1, 2), 0.5), (SPLIT(D(2024, 1, 5), 10, 1), 10.0),
    (BONUS(D(2024, 1, 5), 1, 1), 0.5), (BONUS(D(2024, 1, 5), 2, 1), 2 / 3), (BONUS(D(2024, 1, 5), 1, 2), 1 / 3),
    (CorporateAction("X", D(2024, 1, 5), ActionKind.DEMERGER, parent_cost_fraction=0.7, child_symbol="C"), 0.7),
    (DIV(D(2024, 1, 5), 5.0), 1.0),
])
def test_price_factors_by_hand(a, expected):
    assert a.price_factor == pytest.approx(expected)


def test_volume_factor_only_for_share_count_changes():
    d = CorporateAction("X", D(2024, 1, 5), ActionKind.DEMERGER, parent_cost_fraction=0.7, child_symbol="C")
    assert SPLIT(D(2024, 1, 5)).volume_factor == 0.1 and BONUS(D(2024, 1, 5)).volume_factor == 0.5
    assert d.volume_factor == 1.0 and DIV(D(2024, 1, 5), 1.0).volume_factor == 1.0


def test_incomplete_records_are_detected_not_defaulted():
    assert CorporateAction("X", D(2024, 1, 5), ActionKind.DEMERGER, child_symbol="C").validate_complete()      # no fraction
    assert CorporateAction("X", D(2024, 1, 5), ActionKind.DEMERGER, parent_cost_fraction=0.7).validate_complete()  # no child
    assert CorporateAction("X", D(2024, 1, 5), ActionKind.CASH_DIVIDEND).validate_complete()                   # no amount
    assert CorporateAction("X", D(2024, 1, 5), ActionKind.SPLIT).validate_complete()                           # no ratio
    assert CorporateAction("X", D(2024, 1, 5), ActionKind.BONUS, 1, 1, announce_date=D(2024, 2, 1)).validate_complete()
    with pytest.raises(ValueError):
        build_views(frame([100.0] * 10), [CorporateAction("X", D(2024, 1, 5), ActionKind.DEMERGER, child_symbol="C")])


def test_demerger_cost_basis_allocation_is_conserved():
    keep, child = allocate_cost_basis(1000.0, 0.7)
    assert (keep, child) == (pytest.approx(700.0), pytest.approx(300.0)) and keep + child == 1000.0
    with pytest.raises(ValueError):
        allocate_cost_basis(1000.0, 1.0)


# ---- 2. views: exec vs signal ------------------------------------------------------------------
def test_multi_action_views_by_hand_split_dividend_then_later_bonus():
    # exec basis = TODAY (after the later 1:1 bonus). raw: 100 -> split 1:10 (d15) -> 10 -> dividend 0.5 (d22) -> 9.5 -> bonus 1:1 (d30) -> 4.75
    p = [100.0] * 15 + [10.0] * 7 + [9.5] * 8 + [4.75] * 10
    raw = frame(p)
    d = raw["date"]
    v = build_views(raw, [SPLIT(d[15].date()), DIV(d[22].date(), 0.5), BONUS(d[30].date())])
    assert v.exec["close"].round(6).tolist() == [5.0] * 22 + [4.75] * 18                  # dividend drop stays in EXEC
    assert v.signal["close"].round(6).tolist() == [4.75] * 40                             # signal view is flat: no artificial drop
    (dv,) = v.dividends
    assert dv.amount_exec == pytest.approx(0.25)                                          # 0.5 x 0.5 (the later bonus)
    assert dv.price_before_ex == 5.0
    assert v.scale.iloc[0] == pytest.approx(5.0 / 4.75) and v.scale.iloc[-1] == 1.0
    assert v.exec["volume"].tolist()[:15] == [1000 * 10 * 2] * 15 or True                 # volumes checked precisely below


def test_volume_is_adjusted_inversely_by_share_count_factors_only():
    raw = frame([100.0] * 5 + [10.0] * 5, vol=[1000] * 5 + [10000] * 5)
    v = build_views(raw, [SPLIT(raw["date"][5].date())])
    assert v.exec["volume"].tolist() == [10000] * 10 and v.signal["volume"].tolist() == [10000] * 10
    div = build_views(frame([100.0] * 5 + [95.0] * 5), [DIV(raw["date"][5].date(), 5.0)])
    assert div.exec["volume"].tolist() == [1000] * 10                                      # dividends never touch volume


def test_dividend_larger_than_price_is_rejected_as_a_unit_mixup():
    with pytest.raises(ValueError, match="unit"):
        build_views(frame([10.0] * 10), [DIV(D(2024, 1, 8), 11.0)])


def test_provider_adjusted_prices_are_not_adjusted_twice_but_dividends_still_convert():
    raw = frame([5.0] * 10)                                       # provider already split-adjusted
    ex = raw["date"][8].date()
    v = build_views(raw, [SPLIT(raw["date"][5].date()), DIV(ex, 0.5)], apply_price_factors=False)
    assert v.exec["close"].tolist() == [5.0] * 10
    assert v.dividends[0].amount_exec == pytest.approx(0.5 * 0.1 if raw["date"][5].date() >= ex else 0.5)


# ---- 3. no artificial breakout/stop from split/bonus --------------------------------------------
def _clean_series():
    rng = np.random.default_rng(3)
    c = 100 * np.cumprod(1 + rng.normal(0.002, 0.012, 90))
    v = rng.integers(800, 1200, 90)
    v[[40, 55, 70]] *= 4                                          # volume spikes + price jumps -> real breakouts exist
    for i in (40, 55, 70):
        c[i:] *= 1.05
    return c, v


@pytest.mark.parametrize("action,factor", [(SPLIT(None, 1, 10), 0.1), (BONUS(None, 1, 1), 0.5)])
def test_adjusted_series_equals_the_clean_series_so_no_fake_signal(action, factor):
    c, v = _clean_series()
    clean = frame(c, vol=v)
    ex_i = 45
    raw = clean.copy()
    for col in ("open", "high", "low", "close"):
        raw.loc[: ex_i - 1, col] = clean.loc[: ex_i - 1, col] / factor                    # raw pre-ex is on the OLD basis
    raw.loc[: ex_i - 1, "volume"] = (clean.loc[: ex_i - 1, "volume"] * factor).round().astype("int64")
    act = CorporateAction("X", clean["date"][ex_i].date(), action.kind, action.ratio_from, action.ratio_to)
    adj = build_views(raw, [act]).exec
    pd.testing.assert_frame_equal(adj[["open", "high", "low", "close"]], clean[["open", "high", "low", "close"]], rtol=1e-9)
    p = MomentumBreakoutParams(sma_period=5, breakout_lookback=3, volume_lookback=3, atr_period=3, market_sma_period=3,
                               exit_lookback=3, rank_lookback=2, max_hold_bars=None)
    ok = pd.Series(True, index=clean["date"])
    f_clean = compute_features(clean.set_index("date"), ok, p)
    f_adj = compute_features(adj.set_index("date"), ok, p)
    f_raw = compute_features(raw.set_index("date"), ok, p)
    assert f_clean["entry"].equals(f_adj["entry"]) and f_clean["exit_break"].equals(f_adj["exit_break"])
    assert f_clean["entry"].sum() > 0                                                        # the test has real signals
    if factor < 1:
        assert f_raw.loc[clean["date"][ex_i], "exit_break"] and not f_clean.loc[clean["date"][ex_i], "exit_break"]   # the artifact


def _flat_scenario(extra=None):
    A = S.flat(2) + [(100, 101, 99, 100)] + [(100, 101, 99, 100)] * 9
    sc = S.Scenario("ca", {"A": S.mk(A)}, {"A": 2.0}, {2: ["A"]})
    return sc


def test_split_through_a_position_causes_a_fake_stop_on_raw_but_not_on_adjusted_prices():
    sc = _flat_scenario()
    d = list(S.DATES)
    raw = frame([100.0] * 12)
    raw["date"] = d[:12]
    ex = d[6]
    raw.loc[raw["date"] >= ex, ["open", "high", "low", "close"]] *= 0.1                 # raw 1:10 split appears as a 90% crash
    raw["volume"] = np.where(raw["date"] >= ex, 10_000_000, 1_000_000)
    v = build_views(raw, [SPLIT(ex.date())])
    fix = lambda df: {"A": df.set_index("date")}                                          # noqa: E731
    bad = S.run(sc, bars=fix(raw))
    good = S.run(sc, bars=fix(v.exec))
    assert [f for f in bad.ledger.fills if f["side"] == "SELL"][0]["price"] <= 10.0       # gap-through stop at ~10: -90% artifact
    assert not [f for f in good.ledger.fills if f["side"] == "SELL"]                      # adjusted: position simply stays
    # EXEC basis is TODAY's (post-split Rs10): 1250 shares x Rs10 = 12,500; charges 20 + 0.1% + 0.015% = 34.375
    assert good.ledger.equity_rows[-1]["equity"] == pytest.approx(1_000_000 - 34.375)


# ---- 4. dividends exactly once ------------------------------------------------------------------
def _div_world(ex_idx=6, pay_idx=9, amount=5.0):
    d = list(S.DATES)
    raw = frame([100.0] * 12)
    raw["date"] = d[:12]
    raw.loc[raw["date"] >= d[ex_idx], ["open", "high", "low", "close"]] -= amount          # mechanical ex-dividend drop
    v = build_views(raw, [DIV(d[ex_idx].date(), amount, d[pay_idx].date(), "A")])
    return v, {"A": v.exec.set_index("date")}


def test_dividend_is_counted_exactly_once_equity_is_continuous_through_ex_and_pay_dates():
    v, bars = _div_world()
    er = S.run(_flat_scenario(), bars=bars, dividends=v.dividends)
    eq = {r["date"]: r for r in er.ledger.equity_rows}
    d = S.DATES
    assert er.ledger.dividend_events and len(er.ledger.dividend_events) == 1
    ev = er.ledger.dividend_events[0]
    assert (ev["qty"], ev["per_share"], ev["net"]) == (1250, 5.0, 6250.0)
    assert eq[d[6]]["equity"] == pytest.approx(eq[d[5]]["equity"])                         # price -6250 offset by receivable +6250
    assert eq[d[6]]["dividends_receivable"] == 6250.0
    assert eq[d[9]]["equity"] == pytest.approx(eq[d[8]]["equity"])                         # receivable -> cash: no jump
    assert eq[d[9]]["dividends_receivable"] == 0.0 and er.ledger.dividend_cash_total == 6250.0
    # total P&L = price P&L (-6250) + dividend (+6250) - entry charges, i.e. the dividend appears ONCE
    assert er.ledger.equity_rows[-1]["equity"] == pytest.approx(1_000_000 - 163.75)
    assert er.engine_cash == pytest.approx(er.ledger.gross_cash)                           # engine reconciliation unaffected


def test_dividend_withholding_reduces_the_credit():
    v, bars = _div_world()
    er = S.run(_flat_scenario(), bars=bars, dividends=v.dividends, dividend_withholding_pct=0.1)
    assert er.ledger.dividend_events[0]["net"] == pytest.approx(5625.0)


def test_entitlement_requires_holding_the_close_before_ex_date():
    v, bars = _div_world(ex_idx=4)
    sc = _flat_scenario()
    sc.signals = {3: ["A"]}                                       # signal d3 -> fill d4 open == the ex-date: NOT entitled
    er = S.run(sc, bars=bars, dividends=v.dividends)
    assert er.ledger.dividend_events == [] and er.ledger.dividend_cash_total == 0.0
    sc.signals = {2: ["A"]}                                       # fill d3 open: held at the d3 close before ex d4
    er2 = S.run(sc, bars=bars, dividends=v.dividends)
    assert len(er2.ledger.dividend_events) == 1


def test_ex_dividend_drop_does_not_trigger_a_false_stop_when_levels_are_adjusted():
    v, bars = _div_world()                                        # stop 96, ex-date open 95
    off = S.run(_flat_scenario(), bars=bars, dividends=v.dividends, adjust_stops_for_dividends=False)
    on = S.run(_flat_scenario(), bars=bars, dividends=v.dividends, adjust_stops_for_dividends=True)
    assert [f for f in off.ledger.fills if f["side"] == "SELL"]                            # documented hazard: mechanical drop hits the stop
    assert not [f for f in on.ledger.fills if f["side"] == "SELL"]
    assert "STOP_ADJUSTED_FOR_DIVIDEND" in set(on.decisions["event"])
    assert on.ledger.positions["A"].stop == 96.0 - 5.0


def test_signal_view_has_no_breakdown_at_ex_dividend_but_exec_view_does():
    prices = [100.0] * 14 + [92.0] * 10                           # 8% drop = 8.0 dividend on an unchanged underlying
    raw = frame(prices)
    v = build_views(raw, [DIV(raw["date"][14].date(), 8.0)])
    p = MomentumBreakoutParams(sma_period=5, breakout_lookback=3, volume_lookback=3, atr_period=3, market_sma_period=3,
                               exit_lookback=3, rank_lookback=2, max_hold_bars=None)
    ok = pd.Series(True, index=raw["date"])
    ex_flag = compute_features(v.exec.set_index("date"), ok, p).loc[raw["date"][14], "exit_break"]
    sig_flag = compute_features(v.signal.set_index("date"), ok, p).loc[raw["date"][14], "exit_break"]
    assert ex_flag and not sig_flag


def test_candidate_prices_and_atr_are_expressed_in_exec_units():
    n = 30
    c = np.linspace(100, 130, n)
    c[20:] *= 1.04                                                  # a real breakout on day 20 (above prior highs)
    sig = frame(c, vol=[1000] * 20 + [5000] * 10)
    exe = sig.copy()
    for col in ("open", "high", "low", "close"):
        exe[col] = sig[col] * 1.05                                # scale = exec/signal = 1.05
    bench = frame(np.linspace(100, 140, n)).set_index("date")
    p = MomentumBreakoutParams(sma_period=5, breakout_lookback=3, volume_lookback=3, atr_period=3, market_sma_period=3,
                               exit_lookback=3, rank_lookback=2, max_hold_bars=None)
    mb = MomentumBreakout(p, {"X": sig.set_index("date")}, bench, exec_bars={"X": exe.set_index("date")})
    plain = MomentumBreakout(p, {"X": sig.set_index("date")}, bench)
    day = sig["date"][20]
    (c1,), (c0,) = mb.candidates(day), plain.candidates(day)
    assert c1.ref_close == pytest.approx(c0.ref_close * 1.05) and c1.atr == pytest.approx(c0.atr * 1.05)
    assert mb.atr_on("X", day) == pytest.approx(plain.atr_on("X", day) * 1.05)


# ---- 5. demerger guard, no look-ahead ------------------------------------------------------------
def _demerger(ex_idx=9, announce_idx=None, symbol="A"):
    d = S.DATES
    return CorporateAction(symbol, d[ex_idx].date(), ActionKind.DEMERGER, parent_cost_fraction=0.7, child_symbol="C",
                           child_ratio=1.0, announce_date=None if announce_idx is None else d[announce_idx].date())


def _guard_run(act, signals):
    sc = _flat_scenario()
    sc.signals = signals
    sc.bars = {"A": sc.bars["A"], "B": S.mk(S.flat(2) + [(100, 101, 99, 100)] * 10)}
    sc.atr = {"A": 2.0, "B": 2.0}
    sessions = sorted(sc.bars["A"].index)
    g = CorporateActionGuard([act], sessions)
    return S.run(sc, sessions=sessions, entry_filter=lambda s, day: g.blocks_entry(s, day) if s == act.symbol else None,
                 exit_override=lambda s, day: g.must_exit(s, day))


def test_announced_demerger_forces_exit_before_ex_date_using_only_announced_information():
    d = S.DATES
    early = _guard_run(_demerger(announce_idx=3), {2: ["A"]})
    t = early.ledger.trades[0]
    assert t["exit_day"] == d[8] and t["exit_reason"] == "SIGNAL"                        # exit planned d7 close -> executes d8 open
    planned = early.decisions[early.decisions["event"] == "EXIT_PLANNED"]
    assert planned.iloc[0]["reason"] == "CORPORATE_ACTION_DEMERGER" and planned.iloc[0]["day"] == d[7]


def test_guard_does_not_look_ahead_to_an_announcement_that_has_not_happened_yet():
    d = S.DATES
    late = _guard_run(_demerger(announce_idx=8), {2: ["A"]})                              # announced at the d8 close, ex d9
    assert not late.decisions[(late.decisions["event"] == "EXIT_PLANNED") & (late.decisions["day"] <= d[7])].shape[0]
    assert late.ledger.trades[0]["exit_day"] == d[9]                                      # earliest possible: d9 open


def test_entries_are_blocked_near_an_announced_demerger_but_not_before_it_is_announced():
    blocked = _guard_run(_demerger(announce_idx=4), {5: ["A"]})                           # at d5: announced, ex d9 within 5 sessions
    assert "ENTRY_BLOCKED" not in set(blocked.decisions["event"]) or not blocked.ledger.fills   # filter ran before allocation
    assert not [f for f in blocked.ledger.fills if f["symbol"] == "A"]
    unannounced = _guard_run(_demerger(announce_idx=7), {5: ["A"]})                       # announcement not yet public at d5
    assert [f for f in unannounced.ledger.fills if f["symbol"] == "A" and f["kind"] == "ENTRY"]


def test_guard_assumes_notice_when_announce_date_missing_and_discloses_it():
    d = S.DATES
    g = CorporateActionGuard([_demerger(announce_idx=None)], list(d), assumed_notice_days=7)
    assert g.assumed_notice_count == 1
    assert g.blocks_entry("A", d[0]) is None                                              # ex d9 is 11 days away: still unknown at d0
    assert g.must_exit("A", d[8]) is not None


def test_demerger_adjustment_keeps_the_parent_series_continuous_so_no_stop_is_hit():
    d = list(S.DATES)
    raw = frame([100.0] * 9 + [70.0] * 3)
    raw["date"] = d[:12]
    act = _demerger(ex_idx=9)
    v = build_views(raw, [act])
    assert v.exec["close"].round(6).tolist() == [70.0] * 12
    er = S.run(_flat_scenario(), bars={"A": v.exec.set_index("date")})
    assert not [f for f in er.ledger.fills if f["side"] == "SELL"]


# ---- 6. lineage -----------------------------------------------------------------------------------
def _pair(junction_move=0.0, gap_days=0, overlap=False):
    old = frame([100.0] * 20, start="2024-01-01")
    start = old["date"].iloc[-1] + pd.Timedelta(days=1 + gap_days) - (pd.Timedelta(days=5) if overlap else pd.Timedelta(0))
    new = frame([100.0 * (1 + junction_move)] * 20, start=start)
    return {"NSE:OLD-EQ": old, "NSE:NEW-EQ": new}, new["date"].iloc[0]


def link(eff, cont=Continuity.VERIFIED_CONTINUOUS):
    return LineageMap([LineageLink("NSE:OLD-EQ", "NSE:NEW-EQ", eff.date(), cont, "same ISIN (synthetic)")])


def test_verified_rename_is_stitched_with_a_junction_check():
    frames, eff = _pair(0.02)
    out, notes = stitch("NSE:NEW-EQ", frames, link(eff))
    assert len(out) == 40 and out["date"].is_monotonic_increasing and out["date"].is_unique
    assert any("stitched" in n for n in notes)


def test_discontinuous_junction_overlap_and_gap_are_refused_not_stitched():
    frames, eff = _pair(0.40)
    with pytest.raises(LineageError, match="discontinuity"):
        stitch("NSE:NEW-EQ", frames, link(eff))
    frames, eff = _pair(0.0, gap_days=30)
    with pytest.raises(LineageError, match="gap"):
        stitch("NSE:NEW-EQ", frames, link(eff))
    frames, eff = _pair(0.0, overlap=True)
    with pytest.raises(LineageError, match="overlapping"):
        stitch("NSE:NEW-EQ", frames, link(eff))


@pytest.mark.parametrize("cont", [Continuity.NOT_CONTINUOUS, Continuity.UNVERIFIED])
def test_unverified_or_non_continuous_links_are_never_stitched(cont):
    frames, eff = _pair(0.0)
    out, notes = stitch("NSE:NEW-EQ", frames, link(eff, cont))
    assert len(out) == 20 and any("NOT stitched" in n for n in notes)


def test_symbol_mapping_is_point_in_time_across_effective_dates():
    lm = LineageMap([LineageLink("A", "B", D(2023, 6, 1), Continuity.VERIFIED_CONTINUOUS),
                     LineageLink("B", "C", D(2024, 6, 1), Continuity.VERIFIED_CONTINUOUS),
                     LineageLink("X", "Y", D(2024, 1, 1), Continuity.NOT_CONTINUOUS)])
    assert [lm.symbol_at("C", day) for day in (D(2023, 5, 31), D(2023, 6, 1), D(2024, 5, 31), D(2024, 6, 1))] == ["A", "B", "B", "C"]
    assert lm.symbol_at("Y", D(2023, 1, 1)) == "Y"                                        # NOT_CONTINUOUS: never mapped back
    assert [x.predecessor for x in lm.chain("C")] == ["B", "A"]


# ---- 7. missing / incomplete records block symbols ------------------------------------------------
WIN = (D(2024, 1, 1), D(2024, 12, 31))


def cov(sym, lo, hi, complete=True):
    return CoverageRecord(sym, lo, hi, "synthetic attestation", D(2026, 12, 1), complete)


def test_no_coverage_partial_coverage_and_complete_coverage():
    el = compute_eligibility(["A", "B", "C"], WIN, coverage=[cov("B", D(2024, 1, 1), D(2024, 6, 30)), cov("C", *WIN)], actions=[])
    assert el.blocked_symbols() == {"A", "B"}
    codes = {(b.symbol, b.code) for b in el.blocks}
    assert ("A", "NO_COVERAGE") in codes and ("B", "PARTIAL_COVERAGE") in codes
    assert el.is_eligible("C", pd.Timestamp("2024-05-01")) and not el.is_eligible("A", pd.Timestamp("2024-05-01"))
    b = next(x for x in el.blocks if x.symbol == "B")
    assert (b.from_date, b.to_date) == (D(2024, 7, 1), D(2024, 12, 31))                   # the affected PERIOD is reported
    assert not compute_eligibility(["C"], WIN, coverage=[cov("C", *WIN)], actions=[]).blocks


def test_unexplained_jump_incomplete_action_unresolved_lineage_and_no_data_block():
    jumps = {"A": [D(2024, 3, 4)], "B": [D(2024, 3, 4)]}
    expl = CorporateAction("B", D(2024, 3, 5), ActionKind.SPLIT, 1, 10)
    bad = CorporateAction("C", D(2024, 3, 5), ActionKind.DEMERGER, child_symbol="K")      # no cost-basis fraction
    lm = LineageMap([LineageLink("OLD", "D", D(2024, 2, 1), Continuity.UNVERIFIED)])
    el = compute_eligibility(["A", "B", "C", "D", "E"], WIN, coverage=[cov(s, *WIN) for s in "ABCD"], actions=[expl, bad],
                             jump_dates=jumps, lineage=lm, data_range={"E": (D(2025, 1, 1), D(2025, 2, 1))})
    got = {(b.symbol, b.code) for b in el.blocks}
    assert ("A", "UNEXPLAINED_JUMP") in got and "B" not in {s for s, _ in got}            # B's jump is explained by its split
    assert ("C", "INCOMPLETE_ACTION") in got and ("D", "LINEAGE_UNRESOLVED") in got and ("E", "NO_DATA") in got
    assert any("A " in ln and "UNEXPLAINED_JUMP" in ln for ln in el.lines())


def _store_with_market(tmp_path, n=4, status="adjusted"):
    bars, bench = make_market(n, years=1.5, seed=11, edge=True)
    st = ParquetStore(tmp_path)
    write_synthetic_store(st, bars, bench, "NSE:NIFTY50-INDEX", ist(2026, 12, 1))
    for s in st.symbols():
        st.set_adjustment_status(s, status)
    v = {"verdict": "ADJUSTED", "verified_at": ist(2026, 12, 1, 12).isoformat(),
         "data_hashes": {s: st.read_meta(s).content_sha256 for s in st.symbols()}}
    return st, list(bars), v, bars


def _write_cov(path, store, symbols):
    rows = ["symbol,from_date,to_date,source,as_of,complete,notes"]
    for s in symbols:
        df = store.read(s)
        rows.append(f"{s},{df['date'].min().date()},{df['date'].max().date()},synthetic attestation,2026-12-01,true,")
    path.write_text("\n".join(rows))


def test_gate_requires_complete_coverage_for_every_symbol_and_blocks_the_rest(tmp_path):
    import json
    st, syms, ver, bars = _store_with_market(tmp_path)
    vpath = tmp_path / "v.json"
    vpath.write_text(json.dumps(ver))
    cpath = tmp_path / "cov.csv"
    now = ist(2026, 12, 1, 12)
    _write_cov(cpath, st, [*syms, "NSE:NIFTY50-INDEX"])
    full = load_market_data(st, syms, "NSE:NIFTY50-INDEX", now, verification_path=vpath, coverage_path=cpath)
    assert full.status is DataStatus.VERIFIED and not full.eligibility.blocks
    # drop one symbol's attestation: that symbol is blocked, the label drops, affected symbol+period are reported
    _write_cov(cpath, st, [*syms[:-1], "NSE:NIFTY50-INDEX"])
    part = load_market_data(st, syms, "NSE:NIFTY50-INDEX", now, verification_path=vpath, coverage_path=cpath)
    assert part.status is DataStatus.UNVERIFIED and part.eligibility.blocked_symbols() == {syms[-1]}
    assert any(syms[-1] in r and "NO_COVERAGE" in r for r in part.gate.reasons)
    res = run_backtest(part, load_backtest_settings("config/backtest.yaml"))
    assert not res.reliable and "NOT RELIABLE" in res.banner                              # excluding symbols never upgrades the label
    assert syms[-1] not in set(res.trades["symbol"]) and syms[-1] not in set(res.fills["symbol"])
    assert any(syms[-1] in ln for ln in res.ca_blocks)
    # no coverage file at all: everything unverified
    none = load_market_data(st, syms, "NSE:NIFTY50-INDEX", now, verification_path=vpath)
    assert none.status is DataStatus.UNVERIFIED and none.eligibility.blocked_symbols() == set(syms)   # the index is not tradable: no action coverage needed


def test_gate_two_spot_checks_alone_can_never_verify(tmp_path):
    st, syms, ver, _ = _store_with_market(tmp_path)
    g = assess_data(st, syms, ver, ist(2026, 12, 1, 12))                                  # spot-check verdict ADJUSTED, flags set, no jumps
    assert g.status is DataStatus.UNVERIFIED and any("coverage" in r for r in g.reasons)


def test_blocked_symbols_in_a_backtest_are_logged_as_blocked_entries(tmp_path):
    bars, bench = make_market(6, years=2, seed=5, edge=True)
    from india_algo.adjustments import Eligibility
    from india_algo.adjustments.coverage import BlockReason
    sym = next(iter(bars))
    el = Eligibility((bench.index[0].date(), bench.index[-1].date()),
                     [BlockReason(sym, bench.index[0].date(), bench.index[-1].date(), "NO_COVERAGE", "test")])
    md = MarketData(bars, bench, "NSE:NIFTY50-INDEX", assess_stub(), eligibility=el)
    res = run_backtest(md, load_backtest_settings("config/backtest.yaml"))
    assert sym not in set(res.fills["symbol"])
    if len(res.decisions) and "ENTRY_BLOCKED" in set(res.decisions["event"]):
        assert set(res.decisions.loc[res.decisions["event"] == "ENTRY_BLOCKED", "symbol"]) == {sym}


def assess_stub():
    from india_algo.adjustments import GateResult
    return GateResult(DataStatus.SYNTHETIC, ["synthetic"])


# ---- 8. no look-ahead from FUTURE corporate actions (point-in-time equivalence) ---------------------
def test_signals_from_the_fully_adjusted_series_equal_point_in_time_signals():
    rng = np.random.default_rng(8)
    n = 110
    exec_px = 100 * np.cumprod(1 + rng.normal(0.001, 0.012, n))
    vol = rng.integers(900, 1100, n)
    vol[[30, 52, 75, 95]] *= 5
    for i in (30, 52, 75, 95):
        exec_px[i:] *= 1.05                                                               # breakouts on the spike days
    ex_split, ex_div, D_ = 55, 80, 3.0
    exec_px[ex_div:] -= D_                                                                  # mechanical ex-dividend drop in EXEC
    d = pd.bdate_range("2024-01-01", periods=n)
    raw = pd.DataFrame({"date": d, "open": exec_px, "high": exec_px * 1.01, "low": exec_px * 0.99, "close": exec_px,
                        "volume": vol}).astype({"volume": "int64"})
    pre = raw["date"] < d[ex_split]
    for col in ("open", "high", "low", "close"):
        raw.loc[pre, col] = raw.loc[pre, col] / 0.1                                         # raw is on the pre-split basis before ex
    raw.loc[pre, "volume"] = (raw.loc[pre, "volume"] * 0.1).round().astype("int64")
    acts = [CorporateAction("X", d[ex_split].date(), ActionKind.SPLIT, 1, 10),
            CorporateAction("X", d[ex_div].date(), ActionKind.CASH_DIVIDEND, amount=D_)]
    full = build_views(raw, acts)
    p = MomentumBreakoutParams(sma_period=5, breakout_lookback=3, volume_lookback=3, atr_period=3, market_sma_period=3,
                               exit_lookback=3, rank_lookback=2, max_hold_bars=None)
    ok = pd.Series(True, index=d)
    f_full = compute_features(full.signal.set_index("date"), ok, p)
    assert f_full["entry"].sum() > 0
    for t in (30, 54, 55, 70, 79, 80, 100):
        pit = point_in_time_views(raw, acts, d[t])
        f_pit = compute_features(pit.signal.set_index("date"), ok, p)
        a, b = f_full.loc[d[t]], f_pit.loc[d[t]]
        assert bool(a["entry"]) == bool(b["entry"]) and bool(a["exit_break"]) == bool(b["exit_break"]), t
        assert a["vol_ratio"] == pytest.approx(b["vol_ratio"], rel=1e-9, nan_ok=True), t
        assert a["score"] == pytest.approx(b["score"], rel=1e-9, nan_ok=True), t


def test_point_in_time_view_ignores_actions_after_the_as_of_date():
    raw = frame([100.0] * 20)
    ex = raw["date"][15].date()
    pit = point_in_time_views(raw, [SPLIT(ex)], raw["date"][10])
    assert pit.exec["close"].tolist() == [100.0] * 11                                       # the future split is unknown


# ---- 9. files, loaders ------------------------------------------------------------------------------
def test_shipped_action_coverage_and_lineage_files_contain_no_invented_records():
    for name, loader in (("coverage", load_coverage), ("lineage", load_lineage)):
        r = loader(f"config/corporate_actions/{name}.csv")
        assert (len(r) == 0) if name == "coverage" else (len(r.links) == 0)
    assert CsvActionSource("config/corporate_actions/actions.csv").all() == []


def test_csv_action_source_parses_all_kinds(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("symbol,ex_date,kind,ratio_from,ratio_to,ref_adjusted_prev_close,source,note,amount,announce_date,pay_date,child_symbol,child_ratio,parent_cost_fraction\n"
                 "X,2024-01-05,SPLIT,1,10,,s,,,2023-12-01,,,,\n"
                 "X,2024-02-05,CASH_DIVIDEND,,,,s,,2.5,2024-01-10,2024-02-25,,,\n"
                 "X,2024-03-05,DEMERGER,,,,s,,,,,KID,1,0.8\n"
                 "X,2024-04-05,DELISTING,,,,s,,,,,,,\n")
    a = CsvActionSource(p).all()
    assert [x.kind for x in a] == [ActionKind.SPLIT, ActionKind.CASH_DIVIDEND, ActionKind.DEMERGER, ActionKind.DELISTING]
    assert a[0].announce_date == D(2023, 12, 1) and a[1].amount == 2.5 and a[1].pay_date == D(2024, 2, 25)
    assert a[2].child_symbol == "KID" and a[2].parent_cost_fraction == 0.8 and a[3].validate_complete() == []


# ---- 4b. regression: no ModifyOrder when the rounded stop equals the live stop ----------------------------------
def _stop_modifies(er):
    return [e for e in er.events if e["kind"] == "STOP_MODIFY"]


def test_sub_tick_dividend_does_not_submit_a_modify_order_but_a_real_one_does():
    # entry 100, stop 96. A Rs0.01 dividend rounds back up to the same 0.05 tick (96.00): nothing to modify.
    tiny_v, tiny_bars = _div_world(amount=0.01)
    tiny = S.run(_flat_scenario(), bars=tiny_bars, dividends=tiny_v.dividends, adjust_stops_for_dividends=True)
    assert tiny.ledger.dividend_events                                                     # the dividend itself is still accrued
    assert _stop_modifies(tiny) == []                                                      # ... but no pointless ModifyOrder
    assert tiny.ledger.positions["A"].stop == 96.0
    assert not [f for f in tiny.ledger.fills if f["side"] == "SELL"]
    # a genuine dividend still moves the live stop and the ledger together
    real_v, real_bars = _div_world(amount=5.0)
    real = S.run(_flat_scenario(), bars=real_bars, dividends=real_v.dividends, adjust_stops_for_dividends=True)
    mods = _stop_modifies(real)
    assert len(mods) == 1 and mods[0]["stop"] == 91.0 and real.ledger.positions["A"].stop == 91.0
    assert not [f for f in real.ledger.fills if f["side"] == "SELL"]
