"""FYERS v3 authentication (individual-app flow) with daily-expiry token storage.

Flow (https://fyers.in/api-docs/v3/api/authentication/individual-app/):
  1. `SessionModel.generate_authcode()` -> login URL (includes a random `state`)
  2. Operator logs in in a browser, completing FYERS 2FA/TOTP by hand (required daily).
  3. FYERS redirects to `redirect_uri?...&auth_code=...&state=...`
  4. `SessionModel.generate_token()` POSTs {grant_type, appIdHash, code} to validate-authcode.

Design decisions:
* We do NOT automate the 2FA login. FYERS requires 2FA once per trading day; scripting it
  would defeat the control and risks account action.
* Access tokens expire daily at 06:30 IST. We store the computed expiry and refuse to use
  an expired token. The `refresh_token` that appears in the SDK example response is NOT
  stored or used: FYERS states continuous refresh-token sessions are no longer supported.
* The token file is written 0600 inside the git-ignored state dir.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from india_algo.brokers.base import AuthError
from india_algo.config import FyersCredentials
from india_algo.logging_setup import register_secret
from india_algo.timeutil import next_token_expiry, now_ist, to_ist

log = logging.getLogger(__name__)

EXPIRY_SAFETY_MARGIN = timedelta(minutes=5)


class TokenExpiredError(AuthError):
    """No usable token for today; operator must run scripts/fyers_login.py."""


@dataclass(frozen=True)
class TokenRecord:
    access_token: str
    issued_at: datetime
    expires_at: datetime

    def is_valid(self, now: datetime) -> bool:
        return to_ist(now) < self.expires_at - EXPIRY_SAFETY_MARGIN

    def __repr__(self) -> str:  # never expose the token
        return f"TokenRecord(expires_at={self.expires_at.isoformat()}, access_token=***)"


class TokenStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def save(self, rec: TokenRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(
                {
                    "access_token": rec.access_token,
                    "issued_at": rec.issued_at.isoformat(),
                    "expires_at": rec.expires_at.isoformat(),
                },
                f,
            )
        tmp.replace(self.path)

    def load(self) -> TokenRecord | None:
        if not self.path.exists():
            return None
        try:
            d = json.loads(self.path.read_text())
            return TokenRecord(
                d["access_token"],
                datetime.fromisoformat(d["issued_at"]),
                datetime.fromisoformat(d["expires_at"]),
            )
        except (ValueError, KeyError, OSError):
            log.warning("token file unreadable; ignoring")
            return None


def _default_session_factory(creds: FyersCredentials, state: str, grant_type: str) -> Any:
    try:
        from fyers_apiv3 import fyersModel
    except ImportError as e:  # pragma: no cover
        raise ImportError("fyers-apiv3 not installed. Run: uv pip install -e '.[fyers]'") from e
    return fyersModel.SessionModel(
        client_id=creds.app_id,
        secret_key=creds.secret_key.get_secret_value(),
        redirect_uri=creds.redirect_uri,
        response_type="code",
        grant_type=grant_type,
        state=state,
    )


class FyersAuth:
    def __init__(
        self,
        creds: FyersCredentials,
        store: TokenStore,
        *,
        session_factory: Callable[[FyersCredentials, str, str], Any] = _default_session_factory,
        now: Callable[[], datetime] = now_ist,
    ) -> None:
        self._creds = creds
        self._store = store
        self._factory = session_factory
        self._now = now

    def login_url(self) -> tuple[str, str]:
        """Return (login_url, state). Keep `state` and pass it to `complete_login`."""
        state = secrets.token_urlsafe(16)
        session = self._factory(self._creds, state, "authorization_code")
        return session.generate_authcode(), state

    @staticmethod
    def extract_auth_code(redirect_url: str, expected_state: str) -> str:
        """Pull `auth_code` from the redirect URL, enforcing the CSRF `state` check."""
        qs = parse_qs(urlparse(redirect_url.strip()).query)
        got_state = (qs.get("state") or [""])[0]
        if not secrets.compare_digest(got_state, expected_state):
            raise AuthError("OAuth state mismatch: refusing auth_code (possible CSRF/stale login)")
        code = (qs.get("auth_code") or [""])[0]
        if not code:
            err = (qs.get("message") or qs.get("error") or ["no auth_code in redirect URL"])[0]
            raise AuthError(f"login did not return auth_code: {err}")
        register_secret(code)
        return code

    def complete_login(self, auth_code: str) -> TokenRecord:
        """Exchange `auth_code` for a daily access token and persist it."""
        register_secret(auth_code)
        session = self._factory(self._creds, "", "authorization_code")
        session.set_token(auth_code)
        resp = session.generate_token()
        if not isinstance(resp, dict) or resp.get("s") != "ok" or not resp.get("access_token"):
            msg = resp.get("message") if isinstance(resp, dict) else "non-dict response"
            code = resp.get("code") if isinstance(resp, dict) else None
            raise AuthError(f"token exchange failed: code={code} message={msg!r}", code)
        token = resp["access_token"]
        register_secret(token)
        issued = self._now()
        rec = TokenRecord(token, issued, next_token_expiry(issued))
        self._store.save(rec)
        log.info("FYERS token stored", extra={"expires_at": rec.expires_at.isoformat()})
        return rec

    def get_valid_token(self) -> str:
        rec = self._store.load()
        if rec is None:
            raise TokenExpiredError("no stored FYERS token; run scripts/fyers_login.py")
        if not rec.is_valid(self._now()):
            raise TokenExpiredError(
                f"FYERS token expired at {rec.expires_at.isoformat()}; run scripts/fyers_login.py"
            )
        register_secret(rec.access_token)
        return rec.access_token
