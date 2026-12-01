"""Verify that OUR pipeline's exec views are split/bonus-adjusted across the known verification events
(Nestle 2024-01-05 split, Reliance 2024-10-28 bonus), and record the verdict in the verification JSON.

The raw vendor series is expected to read UNADJUSTED (see scripts/check_adjustments.py); what must read ADJUSTED is what the
engine trades on. The gate for `adjusted_by_us` data requires this verdict. Nothing here marks data VERIFIED by itself.
"""

from __future__ import annotations

import sys
from pathlib import Path

from _common import base_parser, bootstrap

from india_algo.adjustments import CsvActionSource, merge_pipeline_verification, verify_pipeline
from india_algo.backtesting.data import load_market_data
from india_algo.marketdata.store import ParquetStore
from india_algo.timeutil import now_ist

BENCH = "NSE:NIFTY50-INDEX"


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--provider", default="tejhq")
    p.add_argument("--events", default="config/corporate_actions/verification_events.csv")
    a = p.parse_args()
    s = bootstrap(a.config)
    store = ParquetStore(s.data.root, provider=a.provider)
    ref = s.data.reference_dir
    events = CsvActionSource(a.events).all()
    syms = [x for x in store.symbols() if x != BENCH]
    md = load_market_data(
        store,
        syms,
        BENCH,
        now_ist(),
        verification_path=ref / "adjustment_verification.json",
        actions_path=Path(a.events),
        corporate_actions_path=ref / "tejhq_actions.csv",
        lineage_path=ref / "tejhq_lineage.csv",
        coverage_path=Path("config/corporate_actions/coverage.csv"),
        universe_warning="verification only",
    )
    rep = verify_pipeline(md.bars, events, now_ist())
    merge_pipeline_verification(ref / "adjustment_verification.json", rep)
    for e in rep.events:
        print(f"{e.symbol} {e.ex_date}: {e.verdict}  {e.detail}")
    print(f"pipeline verdict: {rep.verdict}")
    return 0 if rep.verdict == "ADJUSTED" else 1


if __name__ == "__main__":
    sys.exit(main())
