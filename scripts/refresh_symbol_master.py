"""Download the FYERS NSE capital-market symbol master and validate the configured universe.

No credentials needed (public file). Run this first: it proves every universe symbol exists
as a FYERS ticker before any API quota is spent.
"""

from __future__ import annotations

from pathlib import Path

from _common import base_parser, bootstrap

from india_algo.brokers.fyers.symbols import SymbolMaster, download_master
from india_algo.marketdata.universe import build_universe


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--force", action="store_true")
    args = p.parse_args()
    s = bootstrap(args.config)
    path = download_master(s.data.reference_dir / "NSE_CM.csv", force=args.force)
    master = SymbolMaster.from_csv(Path(path))
    uni = build_universe(s.universe)
    chk = master.validate(list(uni.all_symbols))
    print(f"universe symbols: {len(uni.symbols)} (+ benchmark {uni.benchmark})")
    print(f"valid: {len(chk.ok)}  not found: {chk.not_found}  wrong series: {chk.wrong_series}")
    print("\nWARNING:", uni.warning)
    return 0 if chk.all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
