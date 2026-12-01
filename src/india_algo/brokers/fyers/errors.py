"""Map FYERS responses to typed exceptions.

Codes from https://fyers.in/api-docs/v3/api/appendix/common-api-error-codes/ :
  -8 token expired, -15 invalid token, -16 could not authenticate token, -17 invalid/expired,
  -50 invalid params, -300 invalid symbol, -352 invalid app id, -360 Standard plan limit,
  -429 / HTTP 429 rate limit exceeded, HTTP 401 auth, 403 permission, 5xx server.
The docs warn the same code can mean several things, so the message is always preserved.

`s == "no_data"` is handled defensively as an empty result; the v3 pages we read do not
document it explicitly (see docs/FYERS_REQUIREMENTS.md, "unverified").
"""

from __future__ import annotations

from typing import Any

from india_algo.brokers.base import (
    AuthError,
    BrokerError,
    InvalidRequestError,
    PermissionDeniedError,
    RateLimitError,
    SymbolError,
    TransientError,
)

AUTH_CODES = {-8, -15, -16, -17, -352, 401}
RATE_CODES = {-429, -360, 429}
SYMBOL_CODES = {-300}
PARAM_CODES = {-50, 400}
PERMISSION_CODES = {403}


def raise_for_response(resp: Any) -> None:
    """Raise a typed error unless `resp` is a successful (or empty) FYERS payload."""
    if not isinstance(resp, dict):
        raise TransientError(f"unexpected non-dict response: {type(resp).__name__}")
    status = resp.get("s")
    code = resp.get("code")
    if status in ("ok", "no_data") and (code in (None, 200, 0) or status == "no_data"):
        return
    msg = str(resp.get("message") or resp.get("msg") or "")
    text = f"FYERS error code={code} s={status!r} message={msg!r}"
    if code in AUTH_CODES:
        raise AuthError(text, code)
    if code in PERMISSION_CODES:
        raise PermissionDeniedError(text, code)
    if code in RATE_CODES:
        raise RateLimitError(text, code)
    if code in SYMBOL_CODES:
        raise SymbolError(text, code)
    if code in PARAM_CODES:
        raise InvalidRequestError(text, code)
    if isinstance(code, int) and code >= 500:
        raise TransientError(text, code)
    raise BrokerError(text, code if isinstance(code, int) else None)
