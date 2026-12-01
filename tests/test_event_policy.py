"""Conservative demerger event policy: windows, indicator reset, no position across an event, eligibility after warm-up.

Synthetic fixtures only (fabricated data; nothing here is market data)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
from conftest import ist
from execution import scenarios as S

from india_algo.adjustments import DataStatus
from india_algo.adjustments.actions import ActionKind, CorporateAction
from india_algo.adjustments.coverage import CoverageRecord, compute_eligibility
from india_algo.adjustments.event_policy import EventPolicy
from india_algo.adjustments.guard import CorporateActionGuard
from india_algo.backtesting.config import BacktestSettings, EventPolicyConfig, load_backtest_settings
from india_algo.backtesting.data import build_corporate_action_layer, load_market_data
from india_algo.backtesting.runner import build_event_policy, run_backtest
from india_algo.marketdata.store import ParquetStore
from india_algo.strategies.momentum_breakout import MomentumBreakout, MomentumBreakoutParams
from india_algo.synthetic import make_market, write_synthetic_store

BENCH = "NSE:NIFTY50-INDEX"
SESS = list(pd.bdate_range("2024-01-01", periods=150))


def demerger(symbol="NSE:A-EQ", idx=60, fraction=None, sessions=SESS):
    return CorporateAction(
        symbol,
        sessions[idx].date(),
        ActionKind.DEMERGER,
        parent_cost_fraction=fraction,
        child_symbol="NSE:C-EQ" if fraction else None,
    )


# ---- 1. event windows -------------------------------------------------------------------------------------------
def test_window_covers_before_event_until_fresh_warmup_and_nothing_else():
    pol = EventPolicy([demerger(idx=60)], SESS, entry_block_before_sessions=5, warmup_sessions=50)
    (w,) = pol.windows
    assert w.block_from == SESS[55] and w.reset_date == SESS[60] and w.first_signal_day == SESS[109]
    assert pol.blocks_entry("NSE:A-EQ", SESS[54]) is None  # clean pre-event period stays usable
    assert pol.blocks_entry("NSE:A-EQ", SESS[55]) and pol.blocks_entry("NSE:A-EQ", SESS[60])
    assert pol.blocks_entry("NSE:A-EQ", SESS[108])  # 49th post-event session: still warming up
    assert pol.blocks_entry("NSE:A-EQ", SESS[109]) is None  # 50th session (signal session included): allowed
    assert pol.blocks_entry("NSE:OTHER-EQ", SESS[60]) is None  # only the affected symbol
    assert pol.reset_dates() == {"NSE:A-EQ": [SESS[60]]}


def test_complete_and_incomplete_demergers_are_both_events_and_other_kinds_are_not():
    acts = [
        demerger("NSE:A-EQ", 40, fraction=0.7),
        demerger("NSE:B-EQ", 70),
        CorporateAction("NSE:C-EQ", SESS[50].date(), ActionKind.SPLIT, 1, 10),
    ]
    pol = EventPolicy(acts, SESS)
    assert {w.symbol for w in pol.windows} == {"NSE:A-EQ", "NSE:B-EQ"}


def test_event_on_a_holiday_resets_at_the_next_session_and_event_after_data_has_only_a_pre_block():
    sat = CorporateAction("NSE:A-EQ", date(2024, 3, 2), ActionKind.DEMERGER)  # a Saturday
    (w,) = EventPolicy([sat], SESS).windows
    assert w.reset_date == pd.Timestamp("2024-03-04")
    late = CorporateAction("NSE:A-EQ", (SESS[-1] + pd.Timedelta(days=10)).date(), ActionKind.DEMERGER)
    (w2,) = EventPolicy([late], SESS, entry_block_before_sessions=5).windows
    assert w2.reset_date is None and w2.block_from == SESS[-5] and w2.first_signal_day is None
    assert EventPolicy([late], SESS).blocks_entry("NSE:A-EQ", SESS[-1])


def test_two_events_on_one_symbol_each_get_their_own_window():
    pol = EventPolicy([demerger(idx=30), demerger(idx=100)], SESS, warmup_sessions=20)
    assert [w.reset_date for w in pol.windows] == [SESS[30], SESS[100]]
    assert pol.blocks_entry("NSE:A-EQ", SESS[60]) is None  # between the two: clean again
    assert pol.blocks_entry("NSE:A-EQ", SESS[100])


def test_invalid_settings_rejected():
    with pytest.raises(ValueError):
        EventPolicy([], SESS, warmup_sessions=0)
    with pytest.raises(ValueError):
        EventPolicy(
            [], SESS, entry_block_before_sessions=0
        )  # the signal of the session before the event would fill at its open
    with pytest.raises(ValueError):
        EventPolicyConfig(entry_block_before_sessions=0)


# ---- independent boundary review: brute-force oracle straight from the definitions ---------------------------------
@pytest.mark.parametrize("before", [1, 2, 5])
@pytest.mark.parametrize("warmup", [1, 2, 7, 50])
@pytest.mark.parametrize("i0", [0, 3, 60, 148])
def test_window_boundaries_match_a_brute_force_oracle(before, warmup, i0):
    """Definitions: excluded signal days = the `before` sessions preceding the event session, plus every post-event session
    until the post-event session count (signal session included) reaches `warmup`."""
    pol = EventPolicy([demerger(idx=i0)], SESS, entry_block_before_sessions=before, warmup_sessions=warmup)
    for j, day in enumerate(SESS):
        pre = i0 - before <= j <= i0 - 1
        post_count = j - i0 + 1  # 1 on the event session itself
        warming = 1 <= post_count < warmup
        assert (pol.blocks_entry("NSE:A-EQ", day) is not None) == (pre or warming), (j, i0, before, warmup)
    (w,) = pol.windows
    assert (w.first_signal_day == SESS[i0 + warmup - 1]) if i0 + warmup - 1 < len(SESS) else w.first_signal_day is None


@pytest.mark.parametrize("w", [1, 3, 8, 15])
def test_strategy_and_policy_agree_on_the_first_signal_session(w):
    n, k = 80, 30
    a = trending(n)
    free = MomentumBreakout(P, {"X": a}, rising_bench(n), reset_dates={"X": [a.index[k]]}, reset_warmup=1)
    held = MomentumBreakout(P, {"X": a}, rising_bench(n), reset_dates={"X": [a.index[k]]}, reset_warmup=w)
    pos = {d: i for i, d in enumerate(a.index)}
    free_days = [d for d in a.index if free.candidates(d)]
    held_days = [d for d in a.index if held.candidates(d)]
    assert held_days == [
        d for d in free_days if pos[d] < k or pos[d] >= k + w - 1
    ]  # exactly the first w-1 post-event days go
    pol = EventPolicy([demerger("X", k, sessions=list(a.index))], list(a.index), warmup_sessions=w)
    assert not [d for d in held_days if pol.blocks_entry("X", d) and pos[d] >= k]  # never signals where policy blocks


def test_a_signal_the_session_before_the_event_is_blocked_even_with_the_minimum_window():
    pol = EventPolicy([demerger(idx=60)], SESS, entry_block_before_sessions=1, warmup_sessions=1)
    assert pol.blocks_entry("NSE:A-EQ", SESS[59])  # would fill at the event open with a pre-event ATR/stop basis
    assert pol.blocks_entry("NSE:A-EQ", SESS[58]) is None and pol.blocks_entry("NSE:A-EQ", SESS[60]) is None


# ---- 2. indicator reset ---------------------------------------------------------------------------------------------
P = MomentumBreakoutParams(
    sma_period=5,
    breakout_lookback=3,
    volume_lookback=3,
    atr_period=3,
    market_sma_period=3,
    exit_lookback=3,
    rank_lookback=2,
    max_hold_bars=None,
)


def trending(n=60, start=100.0, growth=1.02, vol=1000, spike_every=4):
    c = start * growth ** np.arange(n)
    v = np.where(np.arange(n) % spike_every == 0, vol * 5, vol)
    return pd.DataFrame(
        {"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": v.astype("int64")},
        index=pd.bdate_range("2024-01-01", periods=n),
    )


def rising_bench(n=60):
    return pd.DataFrame({"close": np.linspace(100, 200, n)}, index=pd.bdate_range("2024-01-01", periods=n))


def test_indicators_restart_at_the_event_and_nothing_before_it_leaks_in():
    n, k = 70, 30
    a = trending(n)
    a.iloc[k:, :4] *= 0.4  # demerger-style price step at the event (raw history)
    ev = a.index[k]
    mb = MomentumBreakout(P, {"X": a}, rising_bench(n), reset_dates={"X": [ev]}, reset_warmup=10)
    post_only = MomentumBreakout(P, {"X": a.iloc[k:]}, rising_bench(n))
    fa, fb = mb.features["X"].iloc[k:], post_only.features["X"]
    cols = ["sma", "atr", "prior_high", "prior_low", "prior_vol", "vol_ratio", "score"]
    pd.testing.assert_frame_equal(fa[cols], fb[cols])  # identical to a series that starts at the event
    plain = MomentumBreakout(P, {"X": a}, rising_bench(n))
    assert not np.allclose(
        plain.features["X"].iloc[k : k + 4]["sma"].fillna(-1), fa.iloc[:4]["sma"].fillna(-1)
    )  # control: no reset leaks
    assert fa["sma"].iloc[: P.sma_period - 1].isna().all()  # SMA warm-up restarted


def test_pre_event_segment_is_unchanged_by_the_policy():
    n, k = 70, 40
    a = trending(n)
    base = MomentumBreakout(P, {"X": a}, rising_bench(n)).features["X"]
    cut = MomentumBreakout(P, {"X": a}, rising_bench(n), reset_dates={"X": [a.index[k]]}, reset_warmup=10).features["X"]
    pd.testing.assert_frame_equal(base.iloc[:k], cut.iloc[:k])


def test_no_entry_signal_until_fresh_warmup_then_eligible_again():
    n, k, w = 80, 30, 25
    a = trending(n)  # breakout + volume spike every 4th session
    ev = a.index[k]
    free = MomentumBreakout(P, {"X": a}, rising_bench(n), reset_dates={"X": [ev]}, reset_warmup=1)
    held = MomentumBreakout(P, {"X": a}, rising_bench(n), reset_dates={"X": [ev]}, reset_warmup=w)
    free_days = [d for d in a.index[k:] if free.candidates(d)]
    assert free_days and free_days[0] < a.index[k + w - 1]  # without the warm-up a signal would come earlier
    held_days = [d for d in a.index[k:] if held.candidates(d)]
    assert held_days and held_days[0] >= a.index[k + w - 1]  # none inside the warm-up
    assert all(d >= a.index[k + w - 1] for d in held_days)
    assert not [d for d in a.index[:k] if held.candidates(d) != free.candidates(d)]  # pre-event identical


def test_policy_blocks_agree_with_strategy_first_signal_day():
    pol = EventPolicy([demerger("X", 30, sessions=list(trending(80).index))], list(trending(80).index), warmup_sessions=25)
    a = trending(80)
    mb = MomentumBreakout(P, {"X": a}, rising_bench(80), reset_dates=pol.reset_dates(), reset_warmup=pol.warmup)
    days = [d for d in a.index[30:] if mb.candidates(d)]
    assert days and days[0] >= pol.windows[0].first_signal_day
    assert pol.blocks_entry("X", pol.windows[0].first_signal_day) is None


# ---- 3. no position across an event (engine level) ----------------------------------------------------------------------
def _flat_scenario():
    return S.build()["tight_flat"] if "tight_flat" in S.build() else next(iter(S.build().values()))


def test_forced_exit_before_event_and_proof_helper_detects_a_crossing():
    d = S.DATES
    act = CorporateAction("A", d[9].date(), ActionKind.DEMERGER)
    sc = _flat_scenario()
    sc.signals = {2: ["A"]}
    sc.bars = {"A": sc.bars["A"], "B": S.mk(S.flat(2) + [(100, 101, 99, 100)] * 10)}
    sc.atr = {"A": 2.0, "B": 2.0}
    sessions = sorted(sc.bars["A"].index)
    g = CorporateActionGuard([act], sessions)
    pol = EventPolicy([act], sessions, entry_block_before_sessions=2, warmup_sessions=3)
    er = S.run(
        sc,
        sessions=sessions,
        entry_filter=lambda s, day: pol.blocks_entry(s, day) or g.blocks_entry(s, day),
        exit_override=lambda s, day: g.must_exit(s, day),
    )
    trades = pd.DataFrame(er.ledger.trades)
    assert len(trades) == 1 and trades.iloc[0]["exit_day"] < d[9]
    assert pol.verify_no_position_across(trades) == []
    crossing = trades.assign(exit_day=d[10])
    assert pol.verify_no_position_across(crossing)  # a held-through trade is reported
    still_open = pd.DataFrame([{"symbol": "A", "entry_day": d[5]}])
    assert pol.verify_no_position_across(trades.iloc[0:0], still_open)


def test_entry_inside_the_excluded_window_is_not_taken():
    d = S.DATES
    act = CorporateAction("A", d[9].date(), ActionKind.DEMERGER)
    sc = _flat_scenario()
    sc.signals = {5: ["A"]}  # signal at d5, inside [d7-2.. ) window below
    sc.bars = {"A": sc.bars["A"], "B": S.mk(S.flat(2) + [(100, 101, 99, 100)] * 10)}
    sc.atr = {"A": 2.0, "B": 2.0}
    sessions = sorted(sc.bars["A"].index)
    pol = EventPolicy([act], sessions, entry_block_before_sessions=5, warmup_sessions=3)
    er = S.run(sc, sessions=sessions, entry_filter=lambda s, day: pol.blocks_entry(s, day))
    assert not [f for f in er.ledger.fills if f["symbol"] == "A"]
    blocked = er.decisions[er.decisions["event"] == "ENTRY_BLOCKED"]
    assert len(blocked) == 1 and blocked.iloc[0]["reason"].startswith("EVENT_POLICY DEMERGER")


# ---- 4. eligibility / loader semantics -----------------------------------------------------------------------------------
def test_research_eligibility_waives_attestation_only_and_keeps_other_blocks():
    w = (date(2024, 1, 1), date(2024, 12, 31))
    strict = compute_eligibility(["NSE:A-EQ"], w, coverage=[], actions=[])
    assert strict.blocks and strict.blocks[0].code == "NO_COVERAGE"
    rs = compute_eligibility(["NSE:A-EQ"], w, coverage=[], actions=[], require_coverage=False)
    assert not rs.blocks
    jump = compute_eligibility(
        ["NSE:A-EQ"],
        w,
        coverage=[],
        actions=[],
        jump_dates={"NSE:A-EQ": [date(2024, 5, 1)]},
        require_coverage=False,
        contamination_days=30,
    )
    assert [b.code for b in jump.blocks] == ["UNEXPLAINED_JUMP"]
    dm = demerger("NSE:A-EQ", 60)
    ign = compute_eligibility(
        ["NSE:A-EQ"],
        w,
        coverage=[CoverageRecord("NSE:A-EQ", *w, "s", date(2026, 12, 1))],
        actions=[dm],
        ignore_incomplete_kinds=(ActionKind.DEMERGER,),
    )
    assert not ign.blocks  # the event policy owns demergers
    own = compute_eligibility(
        ["NSE:A-EQ"], w, coverage=[CoverageRecord("NSE:A-EQ", *w, "s", date(2026, 12, 1))], actions=[dm]
    )
    assert own.blocks and own.blocks[0].code == "INCOMPLETE_ACTION"


def test_missing_sessions_block_only_the_gap_period_plus_contamination():
    cal = [d.date() for d in SESS]
    have = [d for i, d in enumerate(cal) if not 40 <= i < 50]  # a 10-session hole
    w = (cal[0], cal[-1])
    el = compute_eligibility(
        ["NSE:A-EQ"],
        w,
        coverage=[],
        actions=[],
        require_coverage=False,
        contamination_days=30,
        calendar=cal,
        symbol_dates={"NSE:A-EQ": have},
    )
    (b,) = el.blocks
    assert b.code == "DATA_GAP" and b.from_date == cal[40] - pd.Timedelta(days=1).to_pytimedelta()
    assert el.is_eligible("NSE:A-EQ", pd.Timestamp(cal[10])) and not el.is_eligible("NSE:A-EQ", pd.Timestamp(cal[45]))
    assert el.is_eligible("NSE:A-EQ", pd.Timestamp(cal[120]))  # clean again afterwards


def test_layer_never_applies_a_demerger_factor_in_event_policy_mode_and_strict_eligibility_is_unchanged():
    dates = pd.bdate_range("2024-01-01", periods=60)
    raw = pd.DataFrame(
        {"date": dates, "open": 100.0, "high": 101.0, "low": 99.0, "close": [100.0] * 30 + [60.0] * 30, "volume": 1000}
    )
    sym = "NSE:A-EQ"
    act = CorporateAction(
        sym, dates[30].date(), ActionKind.DEMERGER, child_symbol="NSE:C-EQ", child_ratio=1.0, parent_cost_fraction=0.6
    )
    w = (dates[0].date(), dates[-1].date())
    cal = [d.date() for d in dates]
    old = build_corporate_action_layer({sym: raw}, [act], provider_adjusted=set(), coverage=[], lineage=None, window=w)
    assert old.exec_bars[sym]["close"].iloc[0] == pytest.approx(60.0)  # legacy behaviour: cost fraction applied
    new = build_corporate_action_layer(
        {sym: raw},
        [act],
        provider_adjusted=set(),
        coverage=[],
        lineage=None,
        window=w,
        research_contamination_days=100,
        calendar=cal,
    )
    assert new.exec_bars[sym]["close"].iloc[0] == pytest.approx(100.0)  # raw history untouched
    assert any("not price-adjusted" in n for n in new.notes)
    assert new.eligibility.blocks and {b.code for b in new.eligibility.blocks} == {
        "NO_COVERAGE"
    }  # what the gate sees: strict
    assert new.research_eligibility is not None and not new.research_eligibility.blocks


# ---- 5. end to end: gate stays UNVERIFIED, trades happen, nothing crosses the event, everything is reported ----------------------
@pytest.fixture(scope="module")
def synth():
    return make_market(12, years=3.5, seed=3, edge=True)


def _store(tmp_path, synth):
    bars, bench = synth
    store = ParquetStore(tmp_path)
    write_synthetic_store(store, bars, bench, BENCH, ist(2026, 12, 1))
    for s in store.symbols():
        store.set_adjustment_status(s, "unverified")  # pretend real data
    return store, list(bars)


def _feed(path, rows):
    cols = [
        "symbol",
        "ex_date",
        "kind",
        "ratio_from",
        "ratio_to",
        "ref_adjusted_prev_close",
        "source",
        "note",
        "amount",
        "announce_date",
        "pay_date",
        "child_symbol",
        "child_ratio",
        "parent_cost_fraction",
    ]
    pd.DataFrame(rows, columns=cols).to_csv(path, index=False)
    return path


def _settings(enabled=True, **kw):
    base = load_backtest_settings("config/backtest.yaml")
    ep = EventPolicyConfig(enabled=enabled, **kw)
    return base.model_copy(update={"corporate_actions": base.corporate_actions.model_copy(update={"event_policy": ep})})


def test_event_policy_end_to_end(tmp_path, synth):
    store, syms = _store(tmp_path, synth)
    empty_feed = _feed(tmp_path / "none.csv", [])
    kw = dict(verification_path=tmp_path / "none.json", universe_warning="test", corporate_actions_path=empty_feed)
    strict_md = load_market_data(store, syms, BENCH, ist(2026, 12, 1), **kw)
    strict = run_backtest(strict_md, _settings(enabled=False))
    assert (
        strict_md.status is DataStatus.UNVERIFIED and len(strict.trades) == 0
    )  # strict eligibility: attestation absent => no trades

    md = load_market_data(store, syms, BENCH, ist(2026, 12, 1), research_contamination_days=100, **kw)
    assert md.status is DataStatus.UNVERIFIED and md.research_eligibility is not None  # the gate is untouched
    assert md.gate.reasons == strict_md.gate.reasons                                 # ... identical reasons, not just label
    base = run_backtest(md, _settings())
    assert len(base.trades) > 10 and base.data_status is DataStatus.UNVERIFIED and not base.reliable
    assert "UNVERIFIED" in base.banner or "NOT RELIABLE" in base.banner
    assert base.manifest["event_policy"]["n_events"] == 0

    # put a demerger well inside an existing long trade of one symbol (event 10 sessions after entry, trade lasts >= 15 sessions)
    sessions = md.sessions()
    pos = {d: i for i, d in enumerate(sessions)}
    t = base.trades.assign(
        n=[
            pos[pd.Timestamp(x)] - pos[pd.Timestamp(e)]
            for e, x in zip(base.trades["entry_day"], base.trades["exit_day"], strict=False)
        ]
    )
    row = t[t["n"] >= 15].iloc[0]
    sym = row["symbol"]
    ev = sessions[pos[pd.Timestamp(row["entry_day"])] + 10]
    feed = _feed(tmp_path / "feed.csv", [[sym, ev.date().isoformat(), "DEMERGER", *[""] * 11]])
    md2 = load_market_data(
        store, syms, BENCH, ist(2026, 12, 1), research_contamination_days=100, **{**kw, "corporate_actions_path": feed}
    )
    st = _settings()
    pol = build_event_policy(st, md2)
    r = run_backtest(md2, st)

    assert r.data_status is DataStatus.UNVERIFIED and not r.reliable  # still strict, never upgraded
    assert pol.verify_no_position_across(r.trades, r.open_positions) == []  # nothing crosses the event
    mine = r.trades[r.trades["symbol"] == sym]
    assert not ((pd.to_datetime(mine["entry_day"]) < ev) & (pd.to_datetime(mine["exit_day"]) >= ev)).any()
    w = pol.windows[0]
    after = mine[pd.to_datetime(mine["signal_day"]) >= w.block_from]
    assert (pd.to_datetime(after["signal_day"]) >= w.first_signal_day).all()  # nothing inside the excluded window
    rep = r.event_report
    assert list(rep["windows"]["symbol"]) == [sym] and rep["windows"].iloc[0]["event_date"] == ev.date()
    assert (
        len(rep["forced_exits"]) == 1 and (rep["forced_exits"]["symbol"] == sym).all()
    )  # the open position was cut before the event
    cut = mine[pd.to_datetime(mine["entry_day"]) == pd.Timestamp(row["entry_day"])]
    assert len(cut) == 1 and pd.Timestamp(cut.iloc[0]["exit_day"]) < ev
    ex = rep["excluded_entries"]
    assert set(ex["source"]) <= {"event_policy", "eligibility", "ca_guard"}
    assert (ex[ex["source"] == "event_policy"]["reason"].str.startswith("EVENT_POLICY DEMERGER")).all()
    assert (ex[ex["source"] == "eligibility"]["reason"].str.startswith("BLOCKED")).all()
    assert r.manifest["event_policy"]["excluded_entries_by_source"] == ex["source"].value_counts().to_dict()
    assert md2.status is md.status is DataStatus.UNVERIFIED
    others = r.trades[r.trades["symbol"] != sym]
    assert len(others) > 0  # only the affected symbol/period is excluded
    assert r.manifest["event_policy"]["n_events"] == 1 and r.manifest["event_policy"]["positions_held_through_event"] == 0

    out = tmp_path / "rep"
    from india_algo.reports import write_report

    write_report(r, out, "t", synth[1]["close"])
    assert (
        (out / "event_windows.csv").exists()
        and (out / "event_excluded_entries.csv").exists()
        and (out / "event_forced_exits.csv").exists()
    )


def test_enabling_the_policy_without_research_data_fails_loudly(synth):
    bars, bench = synth
    from india_algo.adjustments import GateResult
    from india_algo.backtesting.data import MarketData

    md = MarketData(bars, bench, BENCH, GateResult(DataStatus.UNVERIFIED, ["t"]))
    with pytest.raises(ValueError, match="research_contamination_days"):
        run_backtest(md, _settings())
    assert isinstance(BacktestSettings(), BacktestSettings) and not BacktestSettings().corporate_actions.event_policy.enabled
