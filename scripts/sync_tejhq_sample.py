"""Sync a SAMPLE from the local TejHQ parquet into our ParquetStore (provider 'tejhq') using the existing HistoryDownloader.

Sample = Nifty 50 constituents + extra event-rich stocks; benchmark = official NSE Nifty 50 index files.
Stores RAW prices (status 'adjusted_by_us': our pipeline applies corporate actions at load time). Also writes, under
data/reference/ (git-ignored), the converted actions, the symbol lineage and the DERIVED coverage evidence.
Nothing here marks data VERIFIED; the integrity gate decides.
"""

from __future__ import annotations

import sys

import pandas as pd
from _common import base_parser, bootstrap

from india_algo.adjustments import Continuity, LineageError, LineageLink, LineageMap, stitch
from india_algo.marketdata.downloader import HistoryDownloader
from india_algo.marketdata.nse_index import NseIndexProvider
from india_algo.marketdata.store import ParquetStore
from india_algo.vendors.tejhq import TejhqDataset, TejhqHistoricalProvider, to_corporate_actions, to_fyers_symbol

EXTRAS = ["ADANIPOWER", "VBL", "MOTHERSON", "ZYDUSLIFE", "PIDILITIND", "HAL", "CANBK", "TVSMOTOR", "SIEMENS", "VEDL"]
BENCH = "NSE:NIFTY50-INDEX"


def sample_tickers() -> list[str]:
    n50 = pd.read_csv("config/universe/nifty50_2026-12-01.csv")["Symbol"].tolist()
    return n50 + [t for t in EXTRAS if t not in n50]


def build_lineage(
    ds: TejhqDataset, tickers: list[str], raw_all: pd.DataFrame
) -> tuple[LineageMap, dict[str, str], pd.DataFrame]:
    """Rename chains from symbol_history (same ISIN, new ticker); VERIFIED_CONTINUOUS only if a dry-run stitch passes."""
    sh = ds.symbol_history()
    frames = {
        to_fyers_symbol(t): g[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)
        for t, g in raw_all.groupby("symbol")
    }
    links, rename, rows = [], {}, []
    for t in tickers:
        isins = raw_all.loc[raw_all["symbol"] == t, "isin"].dropna().unique()
        h = sh[sh["isin"].isin(isins) & (sh["symbol"] != t)].sort_values("valid_to")
        cur = t
        for r in h.iloc[::-1].itertuples():  # walk back from the newest predecessor
            succ_first = raw_all.loc[(raw_all["symbol"] == cur), "date"].min()
            gap = (succ_first - r.valid_to).days
            if gap > 10:
                continue
            link = LineageLink(
                to_fyers_symbol(r.symbol),
                to_fyers_symbol(cur),
                succ_first.date(),
                Continuity.VERIFIED_CONTINUOUS,
                f"same ISIN {','.join(isins)}; TejHQ symbol_history rev {ds.revision[:8]}; gap {gap}d",
            )
            try:
                stitch(link.successor, frames, LineageMap([link]))
                verdict, why = Continuity.VERIFIED_CONTINUOUS, link.evidence + "; junction check passed"
            except LineageError as e:
                verdict, why = Continuity.NOT_CONTINUOUS, f"{link.evidence}; NOT stitched: {e}"
            links.append(LineageLink(link.predecessor, link.successor, link.effective_date, verdict, why))
            rows.append(
                {
                    "predecessor": link.predecessor,
                    "successor": link.successor,
                    "effective_date": link.effective_date,
                    "continuity": verdict.value,
                    "evidence": why,
                }
            )
            if verdict is Continuity.VERIFIED_CONTINUOUS:
                rename[r.symbol] = t
            cur = r.symbol
    return (
        LineageMap(links),
        rename,
        pd.DataFrame(rows, columns=["predecessor", "successor", "effective_date", "continuity", "evidence"]),
    )


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--vendor-root", default="data/vendor/tejhq")
    p.add_argument("--index-dir", default="data/vendor/nse_official/index")
    a = p.parse_args()
    s = bootstrap(a.config)
    ds = TejhqDataset(a.vendor_root)
    problems = ds.verify()
    if problems:
        print("DATASET INTEGRITY PROBLEMS:", problems[:5])
        return 2
    tickers = sample_tickers()
    raw_all = ds.raw()  # all EQ rows (needed for ISIN chains); ~5M rows
    lineage, rename, lin_df = build_lineage(ds, tickers, raw_all)
    syms = [to_fyers_symbol(t) for t in tickers]
    provider = TejhqHistoricalProvider(ds, lineage)
    provider.preload(syms)

    store = ParquetStore(s.data.root, provider="tejhq")
    dl = HistoryDownloader(provider, store, s.data)
    idx = NseIndexProvider(a.index_dir)
    results = []
    # benchmark first (reference calendar), then stocks - same sync_all logic via two providers
    bench_dl = HistoryDownloader(idx, store, s.data)
    results.append(bench_dl.sync(BENCH, is_index=True))
    ref = pd.DatetimeIndex(store.read(BENCH)["date"]) if store.exists(BENCH) else None
    for sym in syms:
        results.append(dl.sync(sym, reference_dates=ref))
    for r in results:
        if r.rows:
            store.set_adjustment_status(
                r.symbol,
                "adjusted_by_us",
                "RAW TejHQ/NSE bhavcopy (unadjusted); corporate actions applied by our pipeline at load"
                if r.symbol != BENCH
                else "Nifty 50 PRICE index from official NSE ind_close_all files",
            )
    ref_dir = s.data.reference_dir
    ref_dir.mkdir(parents=True, exist_ok=True)
    acts = ds.actions([*tickers, *[to_fyers_symbol(x)[4:-3] for x in rename]])
    conv = to_corporate_actions(acts, rename, source=f"TejHQ actions feed rev {ds.revision[:8]}")
    rows = []
    for ca in conv.modelled:
        rows.append(
            {
                "symbol": ca.symbol,
                "ex_date": ca.ex_date,
                "kind": ca.kind.value,
                "ratio_from": ca.ratio_from,
                "ratio_to": ca.ratio_to,
                "ref_adjusted_prev_close": "",
                "source": ca.source,
                "note": ca.note,
                "amount": ca.amount,
                "announce_date": "",
                "pay_date": "",
                "child_symbol": "",
                "child_ratio": "",
                "parent_cost_fraction": "",
            }
        )
    pd.DataFrame(rows).to_csv(ref_dir / "tejhq_actions.csv", index=False)
    lin_df.to_csv(ref_dir / "tejhq_lineage.csv", index=False)
    pd.DataFrame(
        [
            {"symbol": u.symbol, "ex_date": u.ex_date.date(), "kind": u.kind, "raw_subject": u.raw_subject}
            for u in conv.unmodelled
        ]
    ).to_csv(ref_dir / "tejhq_unmodelled_actions.csv", index=False)
    for r in results:
        flag = ",".join(sorted(r.report.codes())) if r.report else ""
        print(f"{r.symbol:26s} {r.outcome.value:14s} rows={r.rows:5d} {flag} {r.error}")
    print(
        f"\n{len(syms)} stocks + benchmark synced to {store.dir}; actions: {len(conv.modelled)} modelled "
        f"({len(conv.incomplete)} incomplete), {len(conv.unmodelled)} unmodelled; lineage links: {len(lin_df)}"
    )
    print("lineage:\n", lin_df[["predecessor", "successor", "continuity"]].to_string(index=False) if len(lin_df) else "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
