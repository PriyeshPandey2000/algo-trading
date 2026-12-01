"""Corporate-action interface, Nestle/Reliance verification logic and the data-integrity gate."""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest
from conftest import ist, make_daily

from india_algo.adjustments import (
    CsvActionSource,
    DataStatus,
    adjust_daily,
    assess_data,
    banner_for,
    save_verification,
    verify_all,
    verify_event,
)
from india_algo.adjustments.actions import ActionKind, CorporateAction
from india_algo.adjustments.coverage import Eligibility
from india_algo.marketdata.store import ParquetStore

NESTLE = CorporateAction("NSE:NESTLEIND-EQ", date(2024, 1, 5), ActionKind.SPLIT, 1, 10)
RELI = CorporateAction("NSE:RELIANCE-EQ", date(2024, 10, 28), ActionKind.BONUS, 1, 1, ref_adjusted_prev_close=1327.85)


def series(ex: str, pre=2500.0, post_ratio=1.0, n=70, vol=1000):
    """Flat-ish series with a close-ratio step at the ex-date: post_ratio=1 -> continuous (adjusted), 0.1 -> raw split."""
    d = pd.bdate_range(pd.Timestamp(ex) - pd.Timedelta(days=60), periods=n)
    px = [pre if x < pd.Timestamp(ex) else pre * post_ratio for x in d]
    df = pd.DataFrame({"date": d, "open": px, "high": [p * 1.01 for p in px], "low": [p * 0.99 for p in px],
                       "close": px, "volume": vol})
    return df.astype({"volume": "int64"})


def test_price_factors():
    assert NESTLE.price_factor == 0.1 and RELI.price_factor == 0.5
    assert CorporateAction("X", date(2024, 1, 1), ActionKind.BONUS, 1, 2).price_factor == pytest.approx(1 / 3)
    with pytest.raises(ValueError):
        _ = CorporateAction("X", date(2024, 1, 1), ActionKind.SPLIT, 0, 2).price_factor


def test_adjust_daily_back_adjusts_prices_and_volume_and_refuses_double_adjust():
    raw = series("2024-01-05", pre=2500.0, post_ratio=0.1)
    adj = adjust_daily(raw, [NESTLE])
    before, after = adj[adj["date"] < "2024-01-05"], adj[adj["date"] >= "2024-01-05"]
    assert before["close"].iloc[-1] == pytest.approx(250.0) and after["close"].iloc[0] == pytest.approx(250.0)
    assert before["volume"].iloc[0] == 10_000 and after["volume"].iloc[0] == 1000    # volume divided by factor
    assert raw["close"].iloc[0] == 2500.0                                            # input untouched
    ratio = adj["close"] / adj["close"].shift(1)
    assert ratio.dropna().between(0.99, 1.01).all()                                  # continuous returns
    with pytest.raises(ValueError, match="double-adjust"):
        adjust_daily(adj, [NESTLE], already_adjusted=True)


def test_verify_event_adjusted_unadjusted_inconclusive_nodata():
    adj = verify_event(series("2024-01-05", post_ratio=1.01), NESTLE)
    raw = verify_event(series("2024-01-05", post_ratio=0.1), NESTLE)
    odd = verify_event(series("2024-01-05", post_ratio=0.5), NESTLE)
    assert (adj.verdict, raw.verdict, odd.verdict) == ("ADJUSTED", "UNADJUSTED", "INCONCLUSIVE")
    assert verify_event(None, NESTLE).verdict == "NO_DATA"
    assert verify_event(series("2023-01-05")[:10], NESTLE).verdict == "NO_DATA"       # history does not span ex-date


def test_reliance_independent_reference_close():
    adjusted = series("2024-10-28", pre=1327.85, post_ratio=1.0)
    raw = series("2024-10-28", pre=2655.70, post_ratio=0.5)
    ea, er = verify_event(adjusted, RELI), verify_event(raw, RELI)
    assert ea.verdict == "ADJUSTED" and "ADJUSTED" in ea.ref_check
    assert er.verdict == "UNADJUSTED" and "raw" in er.ref_check


def test_overall_verdicts(tmp_path):
    st = ParquetStore(tmp_path)
    now = ist(2026, 12, 1)
    assert verify_all(st, [NESTLE, RELI], now).verdict == "NO_DATA"
    st.write(NESTLE.symbol, series("2024-01-05", post_ratio=1.0), now)
    assert verify_all(st, [NESTLE, RELI], now).verdict == "INCONCLUSIVE"                  # Reliance missing
    st.write(RELI.symbol, series("2024-10-28", pre=1327.85, post_ratio=1.0), now)
    assert verify_all(st, [NESTLE, RELI], now).verdict == "ADJUSTED"
    st.write(RELI.symbol, series("2024-10-28", pre=2655.7, post_ratio=0.5), now)
    assert verify_all(st, [NESTLE, RELI], now).verdict == "INCONSISTENT"
    st.write(NESTLE.symbol, series("2024-01-05", post_ratio=0.1), now)
    assert verify_all(st, [NESTLE, RELI], now).verdict == "UNADJUSTED"


def test_csv_source_reads_shipped_events():
    acts = CsvActionSource("config/corporate_actions/verification_events.csv").all()
    assert [(a.symbol, a.kind.value) for a in acts] == [("NSE:NESTLEIND-EQ", "SPLIT"), ("NSE:RELIANCE-EQ", "BONUS")]
    assert acts[1].ref_adjusted_prev_close == 1327.85 and all(a.source for a in acts)


# ---- gate --------------------------------------------------------------------------------
NOW = datetime(2026, 12, 1, 12, tzinfo=ist(2026, 12, 1).tzinfo)


def stocked(tmp_path, status="unverified"):
    st = ParquetStore(tmp_path)
    for s in ("NSE:AAA-EQ", "NSE:BBB-EQ"):
        st.write(s, make_daily(n=40), NOW, adjustment_status=status)
    return st, ["NSE:AAA-EQ", "NSE:BBB-EQ"]


def test_gate_synthetic_and_mixed(tmp_path):
    st, syms = stocked(tmp_path, "synthetic")
    assert assess_data(st, syms, None, NOW).status is DataStatus.SYNTHETIC
    st.set_adjustment_status("NSE:BBB-EQ", "unverified")
    assert assess_data(st, syms, None, NOW).status is DataStatus.UNRELIABLE


def test_gate_default_for_real_data_is_unverified(tmp_path):
    st, syms = stocked(tmp_path)
    g = assess_data(st, syms, None, NOW)
    assert g.status is DataStatus.UNVERIFIED and not g.reliable
    assert "NOT RELIABLE" in banner_for(g.status)


def test_gate_unadjusted_verdict_is_unreliable(tmp_path):
    st, syms = stocked(tmp_path)
    v = {"verdict": "UNADJUSTED", "verified_at": NOW.isoformat(), "data_hashes": {}}
    g = assess_data(st, syms, v, NOW)
    assert g.status is DataStatus.UNRELIABLE and "NOT RELIABLE" in banner_for(g.status)


def test_gate_verified_requires_fresh_verification_flags_and_hash_match(tmp_path):
    st, syms = stocked(tmp_path, "adjusted")
    v = {"verdict": "ADJUSTED", "verified_at": NOW.isoformat(),
         "data_hashes": {s: st.read_meta(s).content_sha256 for s in syms}}
    g = assess_data(st, syms, v, NOW, eligibility=Eligibility((date(2024, 1, 1), date(2024, 12, 31))))
    assert g.status is DataStatus.VERIFIED and g.reliable
    stale = dict(v, verified_at=(NOW.replace(year=2026, month=9)).isoformat())
    assert assess_data(st, syms, stale, NOW).status is DataStatus.UNVERIFIED
    changed = dict(v, data_hashes={syms[0]: "deadbeef"})
    assert assess_data(st, syms, changed, NOW).status is DataStatus.UNVERIFIED
    st.set_adjustment_status(syms[0], "unverified")
    assert assess_data(st, syms, v, NOW).status is DataStatus.UNVERIFIED


def test_gate_unexplained_jump_blocks_verified_but_explained_jump_does_not(tmp_path):
    st = ParquetStore(tmp_path)
    df = make_daily(n=60)
    df.loc[30:, ["open", "high", "low", "close"]] *= 0.1                     # raw split visible mid-series
    st.write("NSE:AAA-EQ", df, NOW, adjustment_status="adjusted")
    v = {"verdict": "ADJUSTED", "verified_at": NOW.isoformat(), "data_hashes": {}}
    g = assess_data(st, ["NSE:AAA-EQ"], v, NOW)
    assert g.status is DataStatus.UNVERIFIED and any("unexplained" in r for r in g.reasons)
    ex = df.loc[30, "date"].date()
    act = CorporateAction("NSE:AAA-EQ", ex, ActionKind.SPLIT, 1, 10)
    assert assess_data(st, ["NSE:AAA-EQ"], v, NOW, actions=[act], eligibility=Eligibility((ex, ex))).status is DataStatus.VERIFIED


def test_save_and_load_verification_roundtrip(tmp_path):
    from india_algo.adjustments import load_verification
    st = ParquetStore(tmp_path)
    rep = verify_all(st, [NESTLE], NOW)
    save_verification(rep, tmp_path / "v.json")
    assert load_verification(tmp_path / "v.json")["verdict"] == "NO_DATA"
    assert load_verification(tmp_path / "none.json") is None


def test_banner_names_the_actual_provider_and_says_coverage_and_adjustments_are_unverified():
    b = banner_for(DataStatus.UNVERIFIED, "tejhq")
    assert "provider: tejhq" in b and "FYERS" not in b
    assert "coverage is NOT attested" in b and "price adjustments are NOT verified" in b and "NOT RELIABLE" in b
    assert "provider" not in banner_for(DataStatus.SYNTHETIC, "tejhq")                    # synthetic data has no provider
    assert "provider: x" in banner_for(DataStatus.UNRELIABLE, "x") and "provider: x" in banner_for(DataStatus.VERIFIED, "x")
    assert "UNVERIFIED DATA:" in banner_for(DataStatus.UNVERIFIED)                         # still works without a provider


def test_result_banner_carries_the_stored_provider(tmp_path):
    from india_algo.backtesting.config import load_backtest_settings
    from india_algo.backtesting.data import load_market_data
    from india_algo.backtesting.runner import run_backtest
    from india_algo.synthetic import make_market, write_synthetic_store
    bars, bench = make_market(8, years=2.5, seed=4, edge=True)
    store = ParquetStore(tmp_path, provider="tejhq")
    write_synthetic_store(store, bars, bench, "NSE:NIFTY50-INDEX", NOW)
    for s in store.symbols():
        store.set_adjustment_status(s, "unverified")
    md = load_market_data(store, list(bars), "NSE:NIFTY50-INDEX", NOW, verification_path=tmp_path / "none.json")
    r = run_backtest(md, load_backtest_settings("config/backtest.yaml"))
    assert md.provider == "tejhq" and r.manifest["data_provider"] == "tejhq"
    assert "provider: tejhq" in r.banner and "FYERS" not in r.banner and not r.reliable
