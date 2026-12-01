"""Daily FYERS login (manual 2FA). Stores a token valid until 06:30 IST next day.

Usage:  python scripts/fyers_login.py
1. Open the printed URL in your browser and log in (complete FYERS 2FA yourself).
2. Copy the FULL URL you are redirected to (the page may fail to load; that's fine) and paste it.
The auth_code and token are never printed.
"""

from __future__ import annotations

import contextlib
import sys
import webbrowser

from _common import base_parser, bootstrap, credentials

from india_algo.brokers.base import AuthError
from india_algo.brokers.fyers.auth import FyersAuth, TokenStore


def main() -> int:
    args = base_parser(__doc__ or "").parse_args()
    s = bootstrap(args.config)
    auth = FyersAuth(credentials(), TokenStore(s.fyers.state_dir / "fyers_token.json"))
    url, state = auth.login_url()
    print("Open this URL, log in (with 2FA), then paste the full redirect URL below:\n")
    print(url, "\n")
    with contextlib.suppress(Exception):
        webbrowser.open(url)
    redirect = input("Redirect URL: ").strip()
    try:
        code = FyersAuth.extract_auth_code(redirect, state)
        rec = auth.complete_login(code)
    except AuthError as e:
        print(f"LOGIN FAILED: {e}", file=sys.stderr)
        return 1
    print(f"OK. Token valid until {rec.expires_at:%Y-%m-%d %H:%M} IST (stored in {s.fyers.state_dir}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
