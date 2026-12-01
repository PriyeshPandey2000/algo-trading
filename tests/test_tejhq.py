"""TejHQ adapter, official-NSE parsers/compare, audit functions and related pipeline changes. Synthetic fixtures ONLY."""

from __future__ import annotations

import hashlib
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest
from conftest import make_daily

from india_algo.adjustments import DataStatus, assess_data
from india_algo.adjustments.actions import ActionKind, CorporateAction
from india_algo.adjustments.coverage import CoverageRecord, Eligibility, compute_eligibility
from india_algo.backtesting.data import build_corporate_action_layer
from india_algo.marketdata.bhavcopy_compare import compare_day
from india_algo.marketdata.nse_bhavcopy import parse_official
from india_algo.marketdata.nse_index import build_index_frame, parse_index_file
from india_algo.marketdata.store import ParquetStore
from india_algo.timeutil import IST
from india_algo.vendors.tejhq import (
    TejhqDataset,
    TejhqHistoricalProvider,
    split_fyers_symbol,
    to_corporate_actions,
    to_fyers_symbol,
)
from india_algo.vendors.tejhq.audit import (
    bonus_convention_votes,
    check_actions,
    collect_problems,
    derive_coverage,
    large_moves,
    series_gaps,
    session_audit,
    ticker_reuse,
    unexplained_moves,
    unmodelled_effects,
)

NOW = datetime(2026, 12, 1, 12, tzinfo=IST)


def px_frame(dates, closes) -> pd.DataFrame:
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {"date": pd.DatetimeIndex(dates), "open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1000}
    ).astype({"volume": "int64"})


# ---- symbols -------------------------------------------------------------------------------------
def test_symbol_mapping_roundtrip():
    assert split_fyers_symbol("NSE:BAJAJ-AUTO-EQ") == ("BAJAJ-AUTO", "EQ")
    assert split_fyers_symbol("NSE:M&M-EQ") == ("M&M", "EQ")
    assert to_fyers_symbol("RELIANCE") == "NSE:RELIANCE-EQ"
    with pytest.raises(ValueError):
        split_fyers_symbol("BSE:X-EQ")


# ---- dataset + provider ----------------------------------------------------------------------------
def write_vendor_tree(root, rows: pd.DataFrame, actions: pd.DataFrame | None = None):
    for year, g in rows.groupby(rows["date"].dt.year):
        d = root / f"nse/year={year}"
        d.mkdir(parents=True, exist_ok=True)
        g.to_parquet(d / f"nse_{year}.parquet", index=False)
    if actions is not None:
        (root / "actions").mkdir(exist_ok=True)
        actions.to_parquet(root / "actions/nse_2024.parquet", index=False)
    (root / "REVISION.txt").write_text("abc123\n")


def raw_rows(symbol, closes, start="2024-01-01", series="EQ", isin="INE000A01010"):
    f = px_frame(pd.bdate_range(start, periods=len(closes)), closes)
    f.insert(1, "symbol", symbol)
    f.insert(2, "series", series)
    f["isin"] = isin
    return f


def test_dataset_reads_filters_and_verifies_manifest(tmp_path):
    rows = pd.concat([raw_rows("AAA", [10, 11, 12]), raw_rows("BBB", [5, 5, 5]), raw_rows("AAA", [1, 1, 1], series="BE")])
    write_vendor_tree(tmp_path, rows)
    ds = TejhqDataset(tmp_path)
    assert ds.revision == "abc123"
    got = ds.raw(["AAA"])
    assert set(got["symbol"]) == {"AAA"} and set(got["series"]) == {"EQ"} and len(got) == 3
    assert len(ds.raw(series=("EQ", "BE"))) == 9
    f = tmp_path / "REVISION.txt"
    (tmp_path / "SHA256SUMS.txt").write_text(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  ./REVISION.txt\n")
    assert ds.verify() == []
    f.write_text("tampered")
    assert TejhqDataset(tmp_path).verify() == ["hash mismatch REVISION.txt"]


def test_provider_returns_raw_unadjusted_prices(tmp_path):
    write_vendor_tree(tmp_path, raw_rows("AAA", [100, 100, 10, 10]))  # a 1:10 'split' left visible: provider must NOT adjust
    p = TejhqHistoricalProvider(TejhqDataset(tmp_path))
    out = p.fetch_daily("NSE:AAA-EQ", date(2024, 1, 1), date(2024, 12, 31))
    assert list(out["close"]) == [100, 100, 10, 10] and out["volume"].dtype == "int64"
    assert p.fetch_daily("NSE:NONE-EQ", date(2024, 1, 1), date(2024, 12, 31)).empty
    assert len(p.fetch_daily("NSE:AAA-EQ", date(2024, 1, 3), date(2024, 1, 3))) == 1


# ---- action conversion -------------------------------------------------------------------------------
def actions_df(rows):
    cols = [
        "symbol",
        "ex_date",
        "type",
        "ratio_num",
        "ratio_den",
        "cash_amount",
        "face_value_from",
        "face_value_to",
        "raw_subject",
    ]
    df = pd.DataFrame(rows, columns=cols)
    df["ex_date"] = pd.to_datetime(df["ex_date"])
    return df


def test_conversion_conventions_and_honesty():
    df = actions_df(
        [
            ("AAA", "2024-01-05", "split", None, None, None, 10.0, 1.0, "split"),
            ("BBB", "2024-02-01", "bonus", 2.0, 1.0, None, None, None, "bonus 2:1"),
            ("CCC", "2024-03-01", "dividend", None, None, 5.5, None, None, "div"),
            ("DDD", "2024-04-01", "demerger", None, None, None, None, None, "demerger"),
            ("EEE", "2024-05-01", "rights", None, None, None, None, None, "rights"),
            ("FFF", "2024-05-02", "agm", None, None, None, None, None, "agm"),
            ("GGG", "2024-06-01", "bonus", None, None, None, None, None, "bonus no ratio"),
        ]
    )
    c = to_corporate_actions(df)
    by = {a.symbol: a for a in c.modelled}
    assert by["NSE:AAA-EQ"].price_factor == pytest.approx(0.1)
    assert by["NSE:BBB-EQ"].price_factor == pytest.approx(1 / 3)  # 2 bonus per 1 held -> 1/(1+2)
    assert by["NSE:CCC-EQ"].amount == 5.5
    assert {a.symbol for a in c.incomplete} == {"NSE:DDD-EQ", "NSE:GGG-EQ"}
    assert [u.symbol for u in c.unmodelled] == ["NSE:EEE-EQ"]
    assert "NSE:FFF-EQ" not in by  # agm ignored


def test_preference_share_bonus_is_not_an_equity_bonus():
    df = actions_df([("TVS", "2025-08-25", "bonus", None, None, None, None, None, "Scheme Of Arrangement - Bonus Ncrps 4:1")])
    c = to_corporate_actions(df)
    assert not c.modelled and not c.incomplete
    assert [(u.symbol, u.kind) for u in c.unmodelled] == [("NSE:TVS-EQ", "bonus_preference")]


def test_conversion_applies_rename_to_canonical_ticker():
    df = actions_df([("OLD", "2024-01-05", "dividend", None, None, 1.0, None, None, "d")])
    assert to_corporate_actions(df, {"OLD": "NEW"}).modelled[0].symbol == "NSE:NEW-EQ"


# ---- audit functions ---------------------------------------------------------------------------------
def test_check_actions_combines_same_day_split_and_bonus():
    dates = pd.bdate_range("2024-01-01", periods=40)
    closes = [1000.0] * 20 + [100.0] * 20  # 1:2 split AND 1:1 bonus -> factor 0.25 ... but observed 0.1
    ex = dates[20].date()
    sym = "NSE:AAA-EQ"
    split = CorporateAction(sym, ex, ActionKind.SPLIT, 1, 5)
    bonus = CorporateAction(sym, ex, ActionKind.BONUS, 1, 1)
    res = check_actions({sym: px_frame(dates, closes)}, [split, bonus])
    assert len(res) == 1 and res[0].kind == "BONUS+SPLIT" and res[0].verdict == "CONSISTENT"  # 1/5 * 1/2 = 0.1
    wrong = check_actions({sym: px_frame(dates, closes)}, [CorporateAction(sym, ex, ActionKind.SPLIT, 1, 5)])
    assert wrong[0].verdict == "INCONSISTENT"


def test_check_actions_incomplete_not_checked():
    sym = "NSE:AAA-EQ"
    res = check_actions(
        {sym: make_daily(n=30).assign(symbol=sym)}, [CorporateAction(sym, date(2024, 1, 10), ActionKind.BONUS, 0, 0)]
    )
    assert res[0].verdict == "NOT_CHECKED"


def test_bonus_convention_votes_prefers_bonus_over_held():
    dates = pd.bdate_range("2024-01-01", periods=40)
    f = px_frame(dates, [300.0] * 20 + [100.0] * 20)  # 2 bonus per 1 held: price /3
    b = pd.DataFrame([{"symbol": "AAA", "ex_date": dates[20], "ratio_num": 2.0, "ratio_den": 1.0}])
    assert bonus_convention_votes({"NSE:AAA-EQ": f}, b) == {"num_is_bonus_den_is_held": 1, "reverse": 0}
    assert bonus_convention_votes({"NSE:AAA-EQ": px_frame(dates, [150.0] * 20 + [100.0] * 20)}, b)["reverse"] == 1


def test_large_and_unexplained_moves_keep_columns_and_filter():
    dates = pd.bdate_range("2024-01-01", periods=30)
    closes = [100.0] * 10 + [60.0] * 10 + [100.0] * 10  # -40% at idx10, +67% at idx20
    mv = large_moves({"NSE:AAA-EQ": px_frame(dates, closes)}, 0.15)
    assert list(mv.columns) == ["symbol", "date", "move", "gap_days"] and len(mv) == 2
    un = unexplained_moves(mv, {"NSE:AAA-EQ": [dates[10]]})
    assert len(un) == 1 and un.iloc[0]["date"] == dates[20].date()
    assert list(un.columns) == list(mv.columns)
    assert unexplained_moves(mv, {}).shape[0] == 2
    assert unexplained_moves(mv.iloc[0:0], {}).empty


def test_unmodelled_effects_flags_visible_moves_only():
    from india_algo.vendors.tejhq.actions import UnmodelledAction

    dates = pd.bdate_range("2024-01-01", periods=30)
    f = {"NSE:AAA-EQ": px_frame(dates, [100.0] * 15 + [80.0] * 15), "NSE:BBB-EQ": px_frame(dates, [100.0] * 30)}
    out = unmodelled_effects(
        f,
        [
            UnmodelledAction("NSE:AAA-EQ", dates[15], "rights", "r"),
            UnmodelledAction("NSE:BBB-EQ", dates[15], "buyback", "b"),
            UnmodelledAction("NSE:ZZZ-EQ", dates[15], "other", "z"),
        ],
    )
    assert list(out["visible_effect"]) == [True, False, False]


def test_session_audit_counts_missing_and_extra():
    cal = pd.bdate_range("2024-01-01", periods=10)
    df = px_frame(cal.delete(4), np.arange(9) + 10.0)
    r = session_audit({"X": df}, cal).iloc[0]
    assert r["missing"] == 1 and r["calendar_sessions"] == 10 and r["extra_not_in_calendar"] == 0
    r2 = session_audit({"X": px_frame([*cal, pd.Timestamp("2024-01-13")], np.arange(11) + 10.0)}, cal).iloc[0]
    assert r2["extra_not_in_calendar"] == 1


def test_ticker_reuse_flags_isin_change_after_long_gap():
    a = raw_rows("AAA", [1] * 5, "2020-01-01", isin="INE1")
    b = raw_rows("AAA", [1] * 5, "2021-01-01", isin="INE2")
    c = raw_rows("BBB", [1] * 5, "2020-01-01", isin="INE3")
    d = raw_rows("BBB", [1] * 5, "2020-01-08", isin="INE4")  # contiguous rename: not suspicious
    out = ticker_reuse(pd.concat([a, b, c, d]))
    assert list(out["symbol"]) == ["AAA"]


def test_derive_coverage_leaves_contamination_gap_around_problem():
    from india_algo.vendors.tejhq.audit import Problem

    w = (date(2024, 1, 1), date(2024, 12, 31))
    recs = derive_coverage(
        ["NSE:A-EQ", "NSE:B-EQ"],
        w,
        [Problem("NSE:A-EQ", date(2024, 6, 1), "UNEXPLAINED_MOVE", "x")],
        "src",
        date(2026, 12, 1),
        30,
    )
    a = [r for r in recs if r.symbol == "NSE:A-EQ"]
    assert (a[0].from_date, a[0].to_date) == (date(2024, 1, 1), date(2024, 5, 31))
    assert (a[1].from_date, a[1].to_date) == (date(2024, 7, 2), date(2024, 12, 31))
    assert [(r.from_date, r.to_date) for r in recs if r.symbol == "NSE:B-EQ"] == [w]
    el = compute_eligibility(["NSE:A-EQ", "NSE:B-EQ"], w, coverage=recs, actions=[])
    assert not el.is_eligible("NSE:A-EQ", pd.Timestamp("2024-06-10")) and el.is_eligible(
        "NSE:B-EQ", pd.Timestamp("2024-06-10")
    )


def test_collect_problems_includes_demergers_and_incomplete():
    conv = to_corporate_actions(actions_df([("DDD", "2024-04-01", "demerger", None, None, None, None, None, "dm")]))
    ps = collect_problems(
        conv,
        [],
        pd.DataFrame(columns=["symbol", "date", "move"]),
        pd.DataFrame(columns=["symbol", "ex_date", "kind", "move", "raw_subject", "visible_effect"]),
    )
    assert {p.code for p in ps} == {"INCOMPLETE_ACTION", "DEMERGER_NO_COST_BASIS"}


# ---- official NSE parsers / compare ---------------------------------------------------------------------
def test_parse_official_cmts_and_legacy(tmp_path):
    cm = pd.DataFrame(
        {
            "TradDt": ["2024-10-28"],
            "TckrSymb": ["AAA"],
            "SctySrs": ["EQ"],
            "ISIN": ["INE1"],
            "OpnPric": [10.0],
            "HghPric": [11.0],
            "LwPric": [9.0],
            "ClsPric": [10.5],
            "LastPric": [10.4],
            "PrvsClsgPric": [10.0],
            "TtlTradgVol": [100],
            "TtlTrfVal": [1050.0],
            "TtlNbOfTxsExctd": [7],
        }
    )
    cm.to_csv(tmp_path / "cm.csv", index=False)
    o = parse_official(tmp_path / "cm.csv")
    assert o.iloc[0]["symbol"] == "AAA" and o.iloc[0]["volume"] == 100 and o.iloc[0]["prev_close"] == 10.0
    leg = pd.DataFrame(
        {
            "SYMBOL": ["AAA"],
            "SERIES": ["EQ"],
            "OPEN": [10.0],
            "HIGH": [11.0],
            "LOW": [9.0],
            "CLOSE": [10.5],
            "LAST": [10.4],
            "PREVCLOSE": [10.0],
            "TOTTRDQTY": [100],
            "TOTTRDVAL": [1050.0],
            "TIMESTAMP": ["05-JAN-2024"],
            "TOTALTRADES": [7],
            "ISIN": ["INE1"],
        }
    )
    leg.to_csv(tmp_path / "leg.csv", index=False)
    assert parse_official(tmp_path / "leg.csv").iloc[0]["date"] == date(2024, 1, 5)
    pd.DataFrame({"A": [1]}).to_csv(tmp_path / "bad.csv", index=False)
    with pytest.raises(ValueError, match="unrecognised"):
        parse_official(tmp_path / "bad.csv")


def test_compare_day_detects_mismatch_and_missing_rows():
    base = {
        "date": [date(2024, 1, 5)] * 2,
        "symbol": ["A", "B"],
        "series": ["EQ", "EQ"],
        "open": [1.0, 2.0],
        "high": [1.0, 2.0],
        "low": [1.0, 2.0],
        "close": [1.0, 2.0],
        "prev_close": [1.0, 2.0],
        "volume": [10, 20],
    }
    off = pd.DataFrame(base)
    assert compare_day(off, pd.DataFrame(base))["clean"]
    v = pd.DataFrame(base)
    v.loc[1, "close"] = 2.5
    r = compare_day(off, v)
    assert not r["clean"] and r["close_mismatch"] == 1 and r["close_maxdiff"] == pytest.approx(0.5)
    r2 = compare_day(off, pd.DataFrame(base).iloc[:1])
    assert r2["only_nse"] == 1 and not r2["clean"]


def test_index_file_name_date_overrides_swapped_content_date(tmp_path):
    hdr = "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Volume\n"
    (tmp_path / "ind_close_all_06042023.csv").write_text(
        hdr + "Nifty 50,04-06-2023,100,110,90,105,1000\n"
    )  # NSE glitch: day/month swapped
    (tmp_path / "ind_close_all_07042023.csv").write_text(hdr + "Nifty 50,07-04-2023,105,111,95,108,-\n")
    assert parse_index_file(tmp_path / "ind_close_all_06042023.csv")["date"] == pd.Timestamp("2023-04-06")
    df = build_index_frame(sorted(tmp_path.glob("*.csv")))
    assert list(df["date"]) == [pd.Timestamp("2023-04-06"), pd.Timestamp("2023-04-07")] and list(df["volume"]) == [1000, 0]
    assert parse_index_file(tmp_path / "ind_close_all_06042023.csv", "Nifty Bank") is None


# ---- pipeline changes ------------------------------------------------------------------------------------
def test_eligibility_contamination_days_limits_incomplete_action_block():
    w = (date(2024, 1, 1), date(2024, 12, 31))
    cov = [CoverageRecord("NSE:A-EQ", *w, "s", date(2026, 12, 1))]
    dm = CorporateAction("NSE:A-EQ", date(2024, 6, 3), ActionKind.DEMERGER)  # no cost fraction -> incomplete
    whole = compute_eligibility(["NSE:A-EQ"], w, coverage=cov, actions=[dm])
    assert all(b.from_date == w[0] and b.to_date == w[1] for b in whole.blocks)
    lim = compute_eligibility(["NSE:A-EQ"], w, coverage=cov, actions=[dm], contamination_days=50)
    assert lim.blocks and all(b.from_date == date(2024, 6, 2) and b.to_date == date(2024, 7, 23) for b in lim.blocks)
    assert lim.is_eligible("NSE:A-EQ", pd.Timestamp("2024-01-10")) and lim.is_eligible(
        "NSE:A-EQ", pd.Timestamp("2024-09-01")
    )
    jump = compute_eligibility(
        ["NSE:A-EQ"], w, coverage=cov, actions=[], jump_dates={"NSE:A-EQ": [date(2024, 3, 1)]}, contamination_days=10
    )
    assert [b.code for b in jump.blocks] == ["UNEXPLAINED_JUMP"] and jump.blocks[0].to_date == date(2024, 3, 11)


def test_layer_applies_only_complete_actions_and_notes_incomplete():
    dates = pd.bdate_range("2024-01-01", periods=60)
    raw = px_frame(dates, [1000.0] * 30 + [100.0] * 30)
    ex = dates[30].date()
    sym = "NSE:A-EQ"
    split = CorporateAction(sym, ex, ActionKind.SPLIT, 1, 10)
    dm = CorporateAction(sym, dates[50].date(), ActionKind.DEMERGER)
    w = (dates[0].date(), dates[-1].date())
    layer = build_corporate_action_layer(
        {sym: raw},
        [split, dm],
        provider_adjusted=set(),
        coverage=[CoverageRecord(sym, *w, "s", date(2026, 12, 1))],
        lineage=None,
        window=w,
        contamination_days=20,
    )
    assert layer.exec_bars[sym]["close"].round(6).nunique() == 1  # split applied, series continuous
    assert any("incomplete record NOT applied" in n for n in layer.notes)
    assert not layer.eligibility.is_eligible(sym, dates[55]) and layer.eligibility.is_eligible(sym, dates[10])


def stocked_adjusted_by_us(tmp_path):
    st = ParquetStore(tmp_path)
    for s in ("NSE:AAA-EQ", "NSE:BBB-EQ"):
        st.write(s, make_daily(n=40), NOW, adjustment_status="adjusted_by_us")
    return st, ["NSE:AAA-EQ", "NSE:BBB-EQ"]


def test_gate_adjusted_by_us_needs_pipeline_verdict(tmp_path):
    st, syms = stocked_adjusted_by_us(tmp_path)
    ok_el = Eligibility((date(2024, 1, 1), date(2024, 12, 31)))
    raw_only = {"verdict": "UNADJUSTED", "verified_at": NOW.isoformat(), "data_hashes": {}}
    g = assess_data(st, syms, raw_only, NOW, eligibility=ok_el)
    assert g.status is DataStatus.UNVERIFIED and any("verify_pipeline_adjustment" in r for r in g.reasons)
    good = dict(raw_only, pipeline_verdict="ADJUSTED", pipeline_verified_at=NOW.isoformat())
    assert assess_data(st, syms, good, NOW, eligibility=ok_el).status is DataStatus.VERIFIED
    stale = dict(raw_only, pipeline_verdict="ADJUSTED", pipeline_verified_at=datetime(2026, 9, 1, tzinfo=IST).isoformat())
    assert assess_data(st, syms, stale, NOW, eligibility=ok_el).status is DataStatus.UNVERIFIED
    assert (
        assess_data(
            st,
            syms,
            dict(raw_only, pipeline_verdict="UNADJUSTED", pipeline_verified_at=NOW.isoformat()),
            NOW,
            eligibility=ok_el,
        ).status
        is DataStatus.UNVERIFIED
    )
    assert assess_data(st, syms, good, NOW, eligibility=None).status is DataStatus.UNVERIFIED  # coverage still required


def test_gate_raw_unadjusted_for_non_pipeline_data_stays_unreliable(tmp_path):
    st = ParquetStore(tmp_path)
    st.write("NSE:AAA-EQ", make_daily(n=40), NOW, adjustment_status="unverified")
    v = {
        "verdict": "UNADJUSTED",
        "verified_at": NOW.isoformat(),
        "data_hashes": {},
        "pipeline_verdict": "ADJUSTED",
        "pipeline_verified_at": NOW.isoformat(),
    }
    assert assess_data(st, ["NSE:AAA-EQ"], v, NOW).status is DataStatus.UNRELIABLE


def test_series_gaps_reported_not_filled_and_blocked_in_derived_coverage():
    from india_algo.vendors.tejhq.audit import Problem

    eq1 = raw_rows("AAA", [10.0] * 10, "2024-01-01")
    be = raw_rows("AAA", [10.0] * 5, "2024-01-15", series="BE")  # traded T2T for 5 sessions
    eq2 = raw_rows("AAA", [10.0] * 10, "2024-01-22")
    other = raw_rows("BBB", [10.0] * 25, "2024-01-01")
    raw = pd.concat([eq1, be, eq2, other], ignore_index=True)
    gaps = series_gaps(raw, ["AAA", "BBB"], pd.Timestamp("2024-01-01"))
    assert list(gaps["symbol"]) == ["NSE:AAA-EQ"] and gaps.iloc[0]["series"] == "BE" and gaps.iloc[0]["sessions"] == 5
    # the provider returns EQ only: BE rows are never merged in, and the hole stays a hole
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        write_vendor_tree(Path(td), raw)
        got = TejhqHistoricalProvider(TejhqDataset(td)).fetch_daily("NSE:AAA-EQ", date(2024, 1, 1), date(2024, 12, 31))
    assert len(got) == 20 and not got["date"].isin(be["date"]).any()
    p = Problem("NSE:AAA-EQ", gaps.iloc[0]["first"], "SERIES_GAP", "x", gaps.iloc[0]["last"])
    w = (date(2024, 1, 1), date(2024, 12, 31))
    recs = derive_coverage(["NSE:AAA-EQ"], w, [p], "s", date(2026, 12, 1), 30)
    el = compute_eligibility(["NSE:AAA-EQ"], w, coverage=recs, actions=[])
    assert el.is_eligible("NSE:AAA-EQ", pd.Timestamp("2024-01-05"))
    assert not el.is_eligible("NSE:AAA-EQ", pd.Timestamp("2024-01-17")) and not el.is_eligible("NSE:AAA-EQ", pd.Timestamp("2024-02-10"))
    assert el.is_eligible("NSE:AAA-EQ", pd.Timestamp("2024-03-05"))
