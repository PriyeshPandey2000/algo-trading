"""Audit the synced TejHQ sample against OFFICIAL NSE files and our own pipeline. Offline once files are cached.

 1. full-market comparison of TejHQ RAW rows vs official NSE bhavcopy on every cached bhavcopy date
 2. session completeness: vendor market-wide calendar sanity, and vs the official NSE index calendar where cached
 3. corporate actions: split/bonus factor vs observed ex-date move, bonus-ratio convention, unmodelled actions, large unexplained moves,
    ticker reuse, symbol lineage
 4. pipeline verification (Nestle split / Reliance bonus) on RAW (expected UNADJUSTED) and on our EXEC views (must be ADJUSTED)
 5. data-integrity gate, as configured AND what-if with the DERIVED coverage evidence (never auto-adopted)
Writes docs/evidence/tejhq_sample_audit.md (aggregate statistics only: no vendor data) and CSVs under data/reference/tejhq_audit/.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
from _common import base_parser, bootstrap

from india_algo.adjustments import (
    CsvActionSource,
    merge_pipeline_verification,
    save_verification,
    verify_all,
    verify_pipeline,
)
from india_algo.backtesting.data import load_market_data
from india_algo.marketdata.bhavcopy_compare import compare_day
from india_algo.marketdata.nse_bhavcopy import parse_official
from india_algo.marketdata.store import ParquetStore
from india_algo.timeutil import now_ist
from india_algo.vendors.tejhq import TejhqDataset, to_corporate_actions
from india_algo.vendors.tejhq.audit import (
    Problem,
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

BENCH = "NSE:NIFTY50-INDEX"
PRIO = ("cmts_", "legacy_", "secfull_")


def official_files(d: Path) -> dict[pd.Timestamp, Path]:
    out: dict[pd.Timestamp, Path] = {}
    for pref in reversed(PRIO):
        for f in d.glob(f"{pref}*"):
            out[pd.Timestamp(f.stem.split("_", 1)[1])] = f
    return dict(sorted(out.items()))


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--vendor-root", default="data/vendor/tejhq")
    p.add_argument("--official-dir", default="data/vendor/nse_official")
    a = p.parse_args()
    s = bootstrap(a.config)
    ds = TejhqDataset(a.vendor_root)
    store = ParquetStore(s.data.root, provider="tejhq")
    syms = [x for x in store.symbols() if x != BENCH]
    out_dir = s.data.reference_dir / "tejhq_audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    md_lines = [
        "# TejHQ sample audit",
        "",
        f"Dataset revision `{ds.revision}`; run {now_ist():%Y-%m-%d %H:%M} IST. Aggregate statistics only "
        "(vendor data is not redistributable and is not included).",
        "",
    ]

    # ---- 1. official bhavcopy comparison (full market)
    raw_all = ds.raw(series=("EQ", "BE", "BZ"))
    files = official_files(Path(a.official_dir) / "bhavcopy")
    rows = []
    for day, f in files.items():
        off = parse_official(f)
        off["date"] = pd.to_datetime(off["date"])
        res = compare_day(off, raw_all[raw_all["date"] == day])
        rows.append(
            {
                "date": day.date(),
                "official_file": f.name.split("_")[0],
                **{k: v for k, v in res.items() if k != "mismatch_examples"},
            }
        )
    cmp = pd.DataFrame(rows)
    cmp.to_csv(out_dir / "official_comparison.csv", index=False)
    md_lines += [
        "## 1. TejHQ raw vs official NSE bhavcopy (full market, every row)",
        "",
        f"Dates compared: **{len(cmp)}**; clean (identical rows and values): **{int(cmp['clean'].sum()) if len(cmp) else 0}**; "
        f"total NSE rows checked: {int(cmp['rows_nse'].sum()) if len(cmp) else 0}; field mismatches: "
        f"{int(cmp[[c for c in cmp.columns if c.endswith('_mismatch')]].sum().sum()) if len(cmp) else 0}; rows only in one source: "
        f"{int((cmp['only_nse'] + cmp['only_vendor']).sum()) if len(cmp) else 0}.",
        "",
    ]
    md_lines += ["| date | official | rows | only NSE | only Tej | OHLC/prev/vol mismatches |", "|---|---|---|---|---|---|"]
    for r in cmp.itertuples():
        mm = sum(getattr(r, f"{c}_mismatch") for c in ("open", "high", "low", "close", "prev_close", "volume"))
        md_lines.append(f"| {r.date} | {r.official_file} | {r.rows_nse} | {r.only_nse} | {r.only_vendor} | {mm} |")

    # ---- 2. sessions
    frames = {x: store.read(x) for x in [*syms, BENCH] if store.exists(x)}
    bench_dates = pd.DatetimeIndex(frames[BENCH]["date"]) if BENCH in frames else pd.DatetimeIndex([])
    mkt = raw_all[raw_all["series"] == "EQ"].groupby("date")["symbol"].nunique()
    thin = mkt[mkt < 0.5 * mkt.rolling(60, min_periods=20).median()]
    sess = (
        session_audit({k: v for k, v in frames.items() if k != BENCH}, bench_dates) if len(bench_dates) else pd.DataFrame()
    )
    window_lo = frames[syms[0]]["date"].min()
    tej_dates = pd.DatetimeIndex(
        sorted(raw_all[(raw_all["series"] == "EQ") & (raw_all["date"] >= window_lo)]["date"].unique())
    )
    idx_in_window = bench_dates[bench_dates >= window_lo]
    only_idx, only_tej = (
        idx_in_window.difference(tej_dates),
        tej_dates[tej_dates <= bench_dates.max() if len(bench_dates) else tej_dates.max()].difference(idx_in_window),
    )
    md_lines += [
        "",
        "## 2. Session completeness",
        "",
        f"- TejHQ market-wide sessions in the window: {len(tej_dates)} ({tej_dates.min().date()} .. {tej_dates.max().date()}).",
        f"- Official NSE index calendar cached for the window: {len(idx_in_window)} sessions "
        f"({'COMPLETE' if len(idx_in_window) >= len(tej_dates) - 5 else 'PARTIAL - NSE throttled downloads; comparison below is limited to cached days'}).",
        f"- Index sessions missing from TejHQ: {len(only_idx)} {[d.date().isoformat() for d in only_idx[:6]]}",
        f"- TejHQ sessions absent from the (cached) index calendar: {len(only_tej)} (meaningful only when the index cache is complete)",
        f"- Thin days (fewer than 50% of the usual number of symbols traded): {len(thin)} {[d.date().isoformat() for d in thin.index[:6]]}",
    ]
    if len(sess):
        sess.to_csv(out_dir / "session_audit.csv", index=False)
        md_lines.append(
            f"- Sample symbols with any missing official-calendar session: {int((sess['missing'] > 0).sum())} of {len(sess)} "
            f"(worst missing ratio {sess['missing_ratio'].max():.2%})."
        )

    # ---- 3. corporate actions
    acts_df = ds.actions()
    sample_tick = {x[4:-3] for x in syms}
    lin = (
        pd.read_csv(s.data.reference_dir / "tejhq_lineage.csv")
        if (s.data.reference_dir / "tejhq_lineage.csv").exists()
        else pd.DataFrame()
    )
    pre = {r.predecessor[4:-3]: r.successor[4:-3] for r in lin.itertuples() if r.continuity == "VERIFIED_CONTINUOUS"}
    conv = to_corporate_actions(
        acts_df[acts_df["symbol"].isin(sample_tick | set(pre))], pre, f"TejHQ actions feed rev {ds.revision[:8]}"
    )
    in_window = [x for x in conv.modelled if pd.Timestamp(x.ex_date) >= window_lo]
    checks = check_actions(frames, in_window)
    chk = pd.DataFrame([c.__dict__ for c in checks])
    chk.to_csv(out_dir / "action_price_consistency.csv", index=False)
    all_raw_frames = {
        f"NSE:{t}-EQ": g[["date", "close"]].reset_index(drop=True)
        for t, g in raw_all[raw_all["series"] == "EQ"].groupby("symbol")
    }
    conv_votes = bonus_convention_votes(
        all_raw_frames, acts_df[(acts_df["type"] == "bonus") & (acts_df["ex_date"] >= "2016-01-01")]
    )
    adates = {f"NSE:{r.symbol}-EQ": [] for r in acts_df.itertuples()} if False else {}
    for r in acts_df[acts_df["symbol"].isin(sample_tick | set(pre))].itertuples():
        adates.setdefault(f"NSE:{pre.get(r.symbol, r.symbol)}-EQ", []).append(r.ex_date)
    moves = large_moves({k: v for k, v in frames.items() if k != BENCH}, 0.15)
    unexpl = unexplained_moves(moves, adates)
    unmod = unmodelled_effects(frames, [u for u in conv.unmodelled if u.ex_date >= window_lo])
    gaps = series_gaps(raw_all, sorted(sample_tick | set(pre)), window_lo)
    gaps.to_csv(out_dir / "series_gaps.csv", index=False)
    reuse = ticker_reuse(raw_all[raw_all["symbol"].isin(sample_tick | set(pre))])
    for n, df in (
        ("large_moves", moves),
        ("unexplained_moves", unexpl),
        ("unmodelled_actions", unmod),
        ("ticker_reuse", reuse),
    ):
        df.to_csv(out_dir / f"{n}.csv", index=False)
    problems = collect_problems(conv, [c for c in checks], unexpl, unmod)
    problems += [
        Problem(r.symbol, r.first, "SERIES_GAP", f"traded in series {r.series} for {r.sessions} sessions: EQ history has a hole (NOT filled)", r.last)
        for r in gaps.itertuples()
    ]
    cons = chk["verdict"].value_counts().to_dict() if len(chk) else {}
    md_lines += [
        "",
        "## 3. Corporate actions (sample, in window)",
        "",
        f"- Modelled actions: {len(in_window)} ({len([x for x in in_window if x.kind.value in ('SPLIT', 'BONUS')])} split/bonus, "
        f"{len([x for x in in_window if x.kind.value == 'CASH_DIVIDEND'])} dividends, "
        f"{len([x for x in in_window if x.kind.value == 'DEMERGER'])} demergers); incomplete records: {len(conv.incomplete)}; "
        f"unmodelled (rights/buyback/merger/other): {len(unmod)}.",
        f"- Split/bonus factor vs observed ex-date price move: {cons}.",
        f"- Bonus ratio convention (num=bonus, den=held) vs reverse across ALL NSE bonuses since 2016: {conv_votes}.",
        f"- Large (>15%) one-day moves in the sample: {len(moves)}; of which without any action within 4 days and not a long-halt gap: {len(unexpl)}.",
        f"- Unmodelled actions with a visible price effect (>5%): {int(unmod['visible_effect'].sum()) if len(unmod) else 0} of {len(unmod)}.",
        f"- Ticker-reuse suspects (ISIN change after >30-day gap): {len(reuse)}.",
        f"- Series gaps (EQ history holes while trading in BE/BZ; NOT filled, periods blocked in the derived coverage): {len(gaps)} "
        f"({', '.join(f'{r.symbol} {r.series} {r.first}..{r.last} ({r.sessions})' for r in gaps.itertuples()) or 'none'}).",
        f"- Symbol lineage links: {len(lin)} ({int((lin['continuity'] == 'VERIFIED_CONTINUOUS').sum()) if len(lin) else 0} verified continuous).",
    ]
    bad = chk[chk["verdict"] == "INCONSISTENT"] if len(chk) else chk
    if len(bad):
        md_lines += ["", "Inconsistent split/bonus checks:"] + [
            f"- {r.symbol} {r.ex_date} {r.kind}: {r.detail}" for r in bad.itertuples()
        ]
    if len(unexpl):
        md_lines += ["", "Unexplained large moves (review):"] + [
            f"- {r.symbol} {r.date} {r.move:+.1%}" for r in unexpl.itertuples()
        ][:25]
    inc = [x for x in conv.incomplete]
    if inc:
        md_lines += ["", "Incomplete action records (blocked around the event):"] + [
            f"- {x.symbol} {x.ex_date} {x.kind.value}: {'; '.join(x.validate_complete())}" for x in inc
        ]

    # ---- derived coverage (evidence only)
    window = (window_lo.date(), frames[syms[0]]["date"].max().date())
    cov = derive_coverage(
        syms,
        window,
        problems,
        f"DERIVED evidence: TejHQ actions rev {ds.revision[:8]} reconciled against official NSE prices "
        "(price-consistency audit; NOT an exchange attestation)",
        now_ist().date(),
        contamination_days=100,
    )
    cov_path = s.data.reference_dir / "tejhq_coverage_generated.csv"
    pd.DataFrame([c.__dict__ for c in cov]).to_csv(cov_path, index=False)

    # ---- 4. pipeline verification + 5. gate
    ver_path = s.data.reference_dir / "adjustment_verification.json"
    events = CsvActionSource("config/corporate_actions/verification_events.csv").all()
    save_verification(verify_all(store, events, now_ist()), ver_path)
    raw_verdict = verify_all(store, events, now_ist()).verdict
    kw = dict(
        verification_path=ver_path,
        actions_path=Path("config/corporate_actions/verification_events.csv"),
        corporate_actions_path=s.data.reference_dir / "tejhq_actions.csv",
        lineage_path=s.data.reference_dir / "tejhq_lineage.csv",
        universe_warning="sample",
    )
    md0 = load_market_data(store, syms, BENCH, now_ist(), coverage_path=cov_path, contamination_days=100, **kw)
    pv = verify_pipeline(md0.bars, events, now_ist())
    merge_pipeline_verification(ver_path, pv)
    md_cfg = load_market_data(
        store, syms, BENCH, now_ist(), coverage_path=Path("config/corporate_actions/coverage.csv"), **kw
    )
    md_whatif = load_market_data(store, syms, BENCH, now_ist(), coverage_path=cov_path, contamination_days=100, **kw)
    ev_lines = [
        f"- {e.symbol} {e.ex_date}: **{e.verdict}** ({e.detail}); independent reference: {e.ref_check}" for e in pv.events
    ]
    md_lines += [
        "",
        "## 4. Nestle / Reliance adjustment check",
        "",
        f"- On the RAW stored TejHQ series: **{raw_verdict}** (expected: the vendor's OHLC is unadjusted).",
        f"- On our pipeline's EXEC views: **{pv.verdict}**",
    ] + ev_lines
    blocked_w = md_whatif.eligibility.blocks if md_whatif.eligibility else []
    md_lines += [
        "",
        "## 5. Data-integrity gate",
        "",
        f"- As configured (`config/corporate_actions/coverage.csv` is empty): **{md_cfg.status.value}**. Reasons: {md_cfg.gate.reasons[:2]}",
        f"- What-if, adopting the DERIVED coverage evidence ({cov_path.name}, contamination window 100 days): **{md_whatif.status.value}**; "
        f"blocked symbol-periods: {len(blocked_w)} across {len(md_whatif.eligibility.blocked_symbols()) if md_whatif.eligibility else 0} symbols.",
        "- The derived coverage is evidence from a price-consistency audit, not an exchange attestation, so it is NOT placed in `config/`. "
        "Adopting it is a human decision.",
    ]
    for ln in md_whatif.eligibility.lines()[:30] if md_whatif.eligibility else []:
        md_lines.append(f"  - blocked: {ln}")
    Path("docs/evidence").mkdir(parents=True, exist_ok=True)
    Path("docs/evidence/tejhq_sample_audit.md").write_text("\n".join(md_lines) + "\n")
    print("\n".join(md_lines[:60]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
