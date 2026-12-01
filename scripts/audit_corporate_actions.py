"""Corporate-action coverage audit for the stored data (offline; no credentials).

Reports, per symbol and period, why a symbol would be BLOCKED (no coverage attestation, partial coverage, unexplained jump,
incomplete action, unresolved lineage, no data) and what the data gate would say. Writes
data/reference/corporate_action_audit.csv. Exit 0 only if the gate would return VERIFIED.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
from _common import base_parser, bootstrap

from india_algo.backtesting.data import load_market_data
from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.universe import build_universe
from india_algo.timeutil import now_ist


def main() -> int:
    a = base_parser(__doc__ or "").parse_args()
    s = bootstrap(a.config)
    uni = build_universe(s.universe)
    try:
        md = load_market_data(
            ParquetStore(s.data.root),
            list(uni.symbols),
            uni.benchmark,
            now_ist(),
            verification_path=s.data.reference_dir / "adjustment_verification.json",
            actions_path=Path("config/corporate_actions/verification_events.csv"),
            corporate_actions_path=Path("config/corporate_actions/actions.csv"),
            coverage_path=Path("config/corporate_actions/coverage.csv"),
            lineage_path=Path("config/corporate_actions/lineage.csv"),
            universe_warning=uni.warning,
        )
    except FileNotFoundError as e:
        print(f"NO DATA: {e}")
        return 2
    el = md.eligibility
    print(f"gate: {md.status.value}")
    for r in md.gate.reasons[:25]:
        print("  -", r)
    rows = [
        {"symbol": b.symbol, "from": b.from_date, "to": b.to_date, "code": b.code, "detail": b.detail} for b in el.blocks
    ]
    out = s.data.reference_dir / "corporate_action_audit.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(out, index=False)
    print(
        f"{len(md.bars)} symbols with data, {len(el.blocked_symbols())} blocked, {len(md.actions)} action records, "
        f"{len(md.dividends)} dividends. Report: {out}"
    )
    return 0 if md.status.value == "VERIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
