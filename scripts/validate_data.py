"""Validate all locally stored candles (no network, no credentials).

Writes a CSV of all issues to data/reference/validation_report.csv.
Exit code 0 = no ERROR-severity issues. WARNINGs (e.g. POSSIBLE_UNADJUSTED_ACTION) need review.
"""

from __future__ import annotations

import pandas as pd
from _common import base_parser, bootstrap

from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.universe import build_universe
from india_algo.marketdata.validation import validate_daily


def main() -> int:
    args = base_parser(__doc__ or "").parse_args()
    s = bootstrap(args.config)
    store = ParquetStore(s.data.root)
    uni = build_universe(s.universe)
    bench = store.read(uni.benchmark)
    ref = pd.DatetimeIndex(bench["date"]) if bench is not None else None
    if ref is None:
        print(f"WARNING: benchmark {uni.benchmark} not stored; missing-session checks skipped")

    frames, n_err = [], 0
    for sym in store.symbols():
        df = store.read(sym)
        meta = store.read_meta(sym)
        rep = validate_daily(
            df, sym, reference_dates=ref, is_index=(sym == uni.benchmark),
            jump_down=s.data.jump_flag_down, jump_up=s.data.jump_flag_up,
            max_missing_ratio=s.data.max_missing_ratio,
            expected_last=ref.max() if ref is not None else None,
        )
        n_err += len(rep.errors)
        frames.append(rep.to_frame())
        status = "OK " if rep.ok else "ERR"
        print(f"{status} {sym:28s} rows={rep.rows:5d} adj={meta.adjustment_status if meta else '?'} "
              f"{sorted(rep.codes()) or ''}")
    out = s.data.reference_dir / "validation_report.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    pd.concat(frames, ignore_index=True).to_csv(out, index=False) if frames else None
    print(f"\n{len(store.symbols())} series, {n_err} errors. Report: {out}")
    return 0 if n_err == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
