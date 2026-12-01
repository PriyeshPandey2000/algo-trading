"""symbols, store, validation, universe, downloader."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from conftest import ist, make_daily

from india_algo.brokers.base import AuthError, RateLimitError, SymbolError
from india_algo.brokers.fyers.symbols import SymbolMaster
from india_algo.config import load_settings
from india_algo.marketdata.downloader import HistoryDownloader, Outcome, find_restatement
from india_algo.marketdata.store import ParquetStore, frame_hash
from india_algo.marketdata.universe import build_universe
from india_algo.marketdata.validation import validate_daily

ROOT = Path(__file__).resolve().parents[1]


# ---- symbol master --------------------------------------------------------------------
def _master_csv(tmp_path) -> Path:
    rows = []
    for i in range(600):
        t = f"NSE:SYM{i}-EQ"
        rows.append(f"10100000{i},SYM{i},0,1,0.05,INE{i:09d},0915-1530|1815-1915:,2026-11-30,,{t},10,10,{i},SYM{i},{i},-1.0,XX,10100000{i},None,1,2.0")
    rows.append("1,NIFTY 50,10,0,0.05,,0915-1530|1815-1915:,2026-11-30,,NSE:NIFTY50-INDEX,10,10,26000,NIFTY,26000,-1.0,XX,1,None,0,0.0")
    rows.append("2,SOMEBE,0,1,0.05,INE1,0915-1530|1815-1915:,2026-11-30,,NSE:BEONLY-BE,10,10,5,BEONLY,5,-1.0,XX,2,None,0,0.0")
    rows.append("3,BAJAJ,0,1,0.05,INE2,0915-1530|1815-1915:,2026-11-30,,NSE:BAJAJ-AUTO-EQ,10,10,6,BAJAJ-AUTO,6,-1.0,XX,3,None,0,0.0")
    p = tmp_path / "NSE_CM.csv"
    p.write_text("\n".join(rows))
    return p


def test_symbol_master_parse_and_validate(tmp_path):
    m = SymbolMaster.from_csv(_master_csv(tmp_path))
    chk = m.validate(["NSE:SYM1-EQ", "NSE:NIFTY50-INDEX", "NSE:BAJAJ-AUTO-EQ", "NSE:BEONLY-BE",
                      "NSE:NOPE-EQ"])
    assert chk.ok == ["NSE:SYM1-EQ", "NSE:NIFTY50-INDEX", "NSE:BAJAJ-AUTO-EQ"]
    assert chk.wrong_series == ["NSE:BEONLY-BE"] and chk.not_found == ["NSE:NOPE-EQ"]
    assert not chk.all_ok


def test_symbol_master_rejects_truncated_file(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("1,A,0,1,0.05,I,s,d,,NSE:A-EQ,10,10,1,A,1,-1,XX,1,None,0,0")
    with pytest.raises(ValueError, match="format changed"):
        SymbolMaster.from_csv(p)


# ---- store ----------------------------------------------------------------------------
def test_store_roundtrip_meta_and_hash(tmp_path):
    st = ParquetStore(tmp_path)
    df = make_daily(n=20)
    meta = st.write("NSE:M&M-EQ", df, ist(2026, 12, 1, 16))  # '&' must be filename-safe
    assert meta.adjustment_status == "unverified" and meta.rows == 20
    back = st.read("NSE:M&M-EQ")
    pd.testing.assert_frame_equal(back, df)
    assert meta.content_sha256 == frame_hash(back)
    assert st.symbols() == ["NSE:M&M-EQ"]
    # adjustment_status persists across rewrite unless explicitly changed
    st.write("NSE:M&M-EQ", df, ist(2026, 12, 2, 16), adjustment_status="adjusted")
    assert st.write("NSE:M&M-EQ", df, ist(2026, 12, 3, 16)).adjustment_status == "adjusted"


def test_store_rejects_bad_input(tmp_path):
    st = ParquetStore(tmp_path)
    with pytest.raises(ValueError):
        st.write("X", make_daily(n=5).iloc[0:0], ist(2026, 12, 1))
    with pytest.raises(ValueError, match="sorted"):
        st.write("X", make_daily(n=5).iloc[::-1], ist(2026, 12, 1))
    with pytest.raises(ValueError, match="timezone"):
        st.write("X", make_daily(n=5), ist(2026, 12, 1).replace(tzinfo=None))


def test_store_archive_moves_files(tmp_path):
    st = ParquetStore(tmp_path)
    st.write("NSE:A-EQ", make_daily(n=5), ist(2026, 12, 1))
    dest = st.archive("NSE:A-EQ", "restated")
    assert dest and dest.exists() and not st.exists("NSE:A-EQ")
    assert st.read_meta("NSE:A-EQ") is None


# ---- validation -----------------------------------------------------------------------
def test_clean_data_has_no_issues():
    rep = validate_daily(make_daily(n=50), "X")
    assert rep.ok and rep.issues == []


def test_detects_duplicates_nan_nonpositive_ohlc():
    df = make_daily(n=10)
    df = pd.concat([df, df.iloc[[3]]], ignore_index=True)
    df.loc[2, "close"] = float("nan")
    df.loc[4, "low"] = -1.0
    df.loc[5, "high"] = df.loc[5, "low"] * 0.5
    rep = validate_daily(df, "X")
    assert {"DUPLICATE_DATES", "UNSORTED", "NAN_VALUES", "NON_POSITIVE_PRICE",
            "OHLC_INCONSISTENT"} <= rep.codes()
    assert not rep.ok


def test_flags_unadjusted_split_with_ratio():
    df = make_daily(n=30)
    df.loc[15:, ["open", "high", "low", "close"]] *= 0.1  # unadjusted 1:10 split
    rep = validate_daily(df, "X")
    issue = next(i for i in rep.issues if i.code == "POSSIBLE_UNADJUSTED_ACTION")
    assert "1:10 split" in issue.message and rep.ok  # warning, not error


def test_missing_sessions_vs_reference():
    full = make_daily(n=100)
    ref = pd.DatetimeIndex(full["date"])
    gap = full.drop(index=[10, 11, 12])
    rep = validate_daily(gap, "X", reference_dates=ref, max_missing_ratio=0.02)
    assert "MISSING_SESSIONS" in rep.codes() and not rep.ok  # 3% > 2% => ERROR
    one = full.drop(index=[10])
    rep2 = validate_daily(one, "X", reference_dates=ref, max_missing_ratio=0.02)
    assert rep2.ok and "MISSING_SESSIONS" in rep2.codes()  # 1% => WARNING only


def test_zero_volume_warned_for_stock_not_index():
    df = make_daily(n=10)
    df.loc[3, "volume"] = 0
    assert "ZERO_VOLUME" in validate_daily(df, "X").codes()
    assert "ZERO_VOLUME" not in validate_daily(df, "I", is_index=True).codes()


def test_stale_series_warned():
    rep = validate_daily(make_daily("2024-01-01", 10), "X", expected_last=pd.Timestamp("2026-12-01"))
    assert "STALE" in rep.codes()


# ---- universe -------------------------------------------------------------------------
def test_shipped_universe_is_nifty100_snapshot_nifty50_plus_next50():
    s = load_settings(ROOT / "config/settings.yaml")
    u = build_universe(s.universe, ROOT)
    assert len(u.symbols) == 100 and len(set(u.symbols)) == 100            # no overlap between the two lists
    assert "NSE:BAJAJ-AUTO-EQ" in u.symbols and "NSE:M&M-EQ" in u.symbols and "NSE:PIDILITIND-EQ" in u.symbols
    assert u.benchmark not in u.symbols and u.all_symbols[0] == u.benchmark
    assert u.pit_safe is False and "survivorship" in u.warning.lower()


def test_universe_dedupes_and_extra_symbols(tmp_path):
    f = tmp_path / "c.csv"
    f.write_text("Company Name,Industry,Symbol,Series,ISIN Code\nA,x,AAA,EQ,I1\nA,x,AAA,EQ,I1\n")
    s = load_settings(ROOT / "config/settings.yaml")
    cfg = s.universe.model_copy(update={"constituent_files": [f], "extra_symbols": ["NSE:BBB-EQ"]})
    assert build_universe(cfg).symbols == ("NSE:AAA-EQ", "NSE:BBB-EQ")


# ---- downloader -----------------------------------------------------------------------
class FakeProvider:
    name = "fake"

    def __init__(self, series: dict[str, pd.DataFrame]):
        self.series = series
        self.calls: list[tuple[str, date, date]] = []
        self.raise_for: dict[str, Exception] = {}

    def fetch_daily(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        if symbol in self.raise_for:
            raise self.raise_for[symbol]
        df = self.series[symbol]
        m = (df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))
        return df[m].reset_index(drop=True)


NOW = ist(2026, 12, 1, 17, 0)  # Tuesday after close -> latest final session = 2026-12-01
CFG = load_settings(ROOT / "config/settings.yaml").data


def series(n_days=400, scale=1.0):
    n = len(pd.bdate_range("2025-04-01", "2026-12-01"))
    df = make_daily("2025-04-01", n, seed=1)
    df[["open", "high", "low", "close"]] *= scale
    return df


def test_first_download_then_fresh_skip_makes_no_calls(tmp_path):
    prov = FakeProvider({"NSE:A-EQ": series()})
    dl = HistoryDownloader(prov, ParquetStore(tmp_path), CFG, now=lambda: NOW)
    r1 = dl.sync("NSE:A-EQ")
    assert r1.outcome is Outcome.DOWNLOADED and r1.rows > 100
    n = len(prov.calls)
    r2 = dl.sync("NSE:A-EQ")
    assert r2.outcome is Outcome.SKIPPED_FRESH and len(prov.calls) == n  # no duplicate request


def test_incremental_update_appends_only_new_rows(tmp_path):
    full = series()
    prov = FakeProvider({"NSE:A-EQ": full.iloc[:-5]})
    st = ParquetStore(tmp_path)
    HistoryDownloader(prov, st, CFG, now=lambda: ist(2026, 11, 24, 17)).sync("NSE:A-EQ")
    before = len(st.read("NSE:A-EQ"))
    prov.series["NSE:A-EQ"] = full
    prov.calls.clear()
    r = HistoryDownloader(prov, st, CFG, now=lambda: NOW).sync("NSE:A-EQ")
    assert r.outcome is Outcome.UPDATED and len(st.read("NSE:A-EQ")) > before
    start = prov.calls[0][1]
    assert (date(2026, 12, 1) - start).days <= CFG.overlap_days + 10  # fetched only overlap window
    assert st.read("NSE:A-EQ")["date"].is_unique


def test_restated_history_detected_archived_and_refetched(tmp_path):
    full = series()
    prov = FakeProvider({"NSE:A-EQ": full.iloc[:-5]})
    st = ParquetStore(tmp_path)
    HistoryDownloader(prov, st, CFG, now=lambda: ist(2026, 11, 24, 17)).sync("NSE:A-EQ")
    # corporate action: provider now returns whole history re-based (e.g. 1:2 split adjustment)
    prov.series["NSE:A-EQ"] = full.assign(close=full["close"] / 2, open=full["open"] / 2,
                                          high=full["high"] / 2, low=full["low"] / 2)
    r = HistoryDownloader(prov, st, CFG, now=lambda: NOW).sync("NSE:A-EQ")
    assert r.outcome is Outcome.RESTATED_REFETCHED
    stored = st.read("NSE:A-EQ")
    assert stored["close"].iloc[0] == pytest.approx(full["close"].iloc[0] / 2)  # one price basis
    assert list((tmp_path / "_archive").rglob("*.parquet"))  # old basis archived, not merged


def test_find_restatement_tolerance():
    a = make_daily(n=10)
    b = a.copy()
    b["close"] *= 1.001
    assert find_restatement(a, b, 0.002)[0] is False
    b["close"] *= 1.01
    assert find_restatement(a, b, 0.002)[0] is True
    assert find_restatement(a, make_daily("2030-01-01", 5), 0.002) == (False, 0, 0.0)


def test_sync_all_continues_on_symbol_error_and_aborts_on_auth(tmp_path):
    bench = series()
    prov = FakeProvider({"NSE:NIFTY50-INDEX": bench, "NSE:A-EQ": series(), "NSE:B-EQ": series(),
                         "NSE:C-EQ": series()})
    prov.raise_for["NSE:A-EQ"] = SymbolError("bad", -300)
    dl = HistoryDownloader(prov, ParquetStore(tmp_path), CFG, now=lambda: NOW)
    s = dl.sync_all("NSE:NIFTY50-INDEX", ["NSE:A-EQ", "NSE:B-EQ"])
    assert s.aborted is None
    assert [r.outcome for r in s.results] == [Outcome.DOWNLOADED, Outcome.FAILED, Outcome.DOWNLOADED]
    # benchmark synced first and used as reference calendar (no spurious missing-session issue)
    assert "MISSING_SESSIONS" not in s.results[2].report.codes()

    prov.raise_for["NSE:B-EQ"] = AuthError("expired", -8)
    dl2 = HistoryDownloader(prov, ParquetStore(tmp_path / "2"), CFG, now=lambda: NOW)
    s2 = dl2.sync_all("NSE:NIFTY50-INDEX", ["NSE:B-EQ", "NSE:C-EQ"])
    assert s2.aborted and "AuthError" in s2.aborted
    assert all(r.symbol != "NSE:C-EQ" for r in s2.results)  # stopped, did not continue


def test_rate_limit_aborts_run(tmp_path):
    prov = FakeProvider({"NSE:NIFTY50-INDEX": series(), "NSE:A-EQ": series()})
    prov.raise_for["NSE:A-EQ"] = RateLimitError("429", -429)
    s = HistoryDownloader(prov, ParquetStore(tmp_path), CFG, now=lambda: NOW).sync_all(
        "NSE:NIFTY50-INDEX", ["NSE:A-EQ"])
    assert s.aborted and "RateLimitError" in s.aborted


def test_no_data_symbol(tmp_path):
    prov = FakeProvider({"NSE:A-EQ": series().iloc[0:0]})
    r = HistoryDownloader(prov, ParquetStore(tmp_path), CFG, now=lambda: NOW).sync("NSE:A-EQ")
    assert r.outcome is Outcome.NO_DATA


def test_longer_horizon_triggers_backfill_but_late_listing_does_not(tmp_path):
    prov = FakeProvider({"NSE:A-EQ": series()})  # data only starts 2025-04 (recent listing)
    st = ParquetStore(tmp_path)
    dl = HistoryDownloader(prov, st, CFG, now=lambda: ist(2026, 11, 24, 17))
    dl.sync("NSE:A-EQ", years=2)
    prov.calls.clear()
    r = HistoryDownloader(prov, st, CFG, now=lambda: NOW).sync("NSE:A-EQ", years=2)
    assert r.outcome is Outcome.UPDATED
    assert (date(2026, 12, 1) - prov.calls[0][1]).days < 30  # incremental, not a refetch of 2y
    prov.calls.clear()
    HistoryDownloader(prov, st, CFG, now=lambda: ist(2026, 12, 2, 17)).sync("NSE:A-EQ", years=5)
    assert (date(2026, 12, 2) - prov.calls[0][1]).days > 1700  # horizon grew => backfill
