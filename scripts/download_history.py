"""Download / incrementally update daily candles for the configured universe.

Requires: fresh token (scripts/fyers_login.py) and a "Market Data"-enabled FYERS app.
No orders are possible from this script (read-only client).

Examples:
  python scripts/download_history.py --dry-run          # show plan + request estimate only
  python scripts/download_history.py                     # incremental sync of universe
  python scripts/download_history.py --symbols NSE:SBIN-EQ --force
"""

from __future__ import annotations

import sys

from _common import base_parser, bootstrap, credentials

from india_algo.brokers.base import AuthError
from india_algo.brokers.fyers.auth import FyersAuth, TokenStore
from india_algo.brokers.fyers.client import FyersClient
from india_algo.brokers.fyers.history import FyersHistoryProvider
from india_algo.brokers.fyers.rate_limit import DATA_API_LIMITS, RateLimiter
from india_algo.brokers.fyers.symbols import SymbolMaster, download_master
from india_algo.marketdata.downloader import HistoryDownloader, Outcome
from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.universe import build_universe


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--symbols", nargs="*", help="override universe (FYERS tickers)")
    p.add_argument("--years", type=int)
    p.add_argument("--force", action="store_true", help="refetch even if cache is fresh")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    s = bootstrap(args.config)

    uni = build_universe(s.universe)
    symbols = args.symbols or list(uni.symbols)
    print("WARNING:", uni.warning, "\n")

    master = SymbolMaster.from_csv(download_master(s.data.reference_dir / "NSE_CM.csv"))
    chk = master.validate([uni.benchmark, *symbols])
    if not chk.all_ok:
        print(f"Invalid symbols, fix config first: not_found={chk.not_found} wrong={chk.wrong_series}")
        return 2

    years = args.years or s.data.history_years
    chunks = -(-int(years * 365.25) // s.fyers.history_chunk_days) + 1
    est = chunks * (len(symbols) + 1)
    limits = DATA_API_LIMITS[s.fyers.plan].scaled(s.fyers.rate_limit_safety)
    print(f"plan={s.fyers.plan}: ~{est} requests worst case, "
          f"~{est / limits.per_minute:.1f} min at {limits.per_minute}/min "
          f"(daily budget {limits.per_day})")
    if args.dry_run:
        return 0

    try:
        token = FyersAuth(credentials(), TokenStore(s.fyers.state_dir / "fyers_token.json")).get_valid_token()
    except AuthError as e:
        print(f"AUTH: {e}", file=sys.stderr)
        return 1
    limiter = RateLimiter(limits, usage_file=s.fyers.state_dir / "rate_usage.json")
    client = FyersClient(
        credentials().app_id, token, limiter, log_dir=s.fyers.state_dir / "sdk_logs",
        max_retries=s.fyers.max_retries, rate_limit_backoff_s=s.fyers.rate_limit_backoff_s,
    )
    provider = FyersHistoryProvider(client, chunk_days=s.fyers.history_chunk_days)
    dl = HistoryDownloader(provider, ParquetStore(s.data.root), s.data)
    summary = dl.sync_all(uni.benchmark, symbols, force=args.force, years=args.years)

    for r in summary.results:
        flag = ""
        if r.report and r.report.issues:
            flag = " issues=" + ",".join(sorted(r.report.codes()))
        print(f"{r.symbol:28s} {r.outcome.value:20s} rows={r.rows}{flag} {r.error}")
    print(f"\nrequests used today: {limiter.used_today}")
    if summary.aborted:
        print("ABORTED:", summary.aborted, file=sys.stderr)
        return 3
    return 0 if all(r.outcome is not Outcome.FAILED for r in summary.results) else 4


if __name__ == "__main__":
    raise SystemExit(main())
