"""Thin, safe wrapper around the official `fyers_apiv3.fyersModel.FyersModel`.

Guarantees:
* Only an allow-list of READ-ONLY SDK methods can be called. There is no code path here
  that can place, modify or cancel an order.
* Every call passes through the client-side rate limiter.
* Retries: transient failures with exponential backoff; rate-limit once after a long wait
  (more than 3 per-minute breaches/day blocks the account); auth/param/symbol errors never.
* The SDK writes `fyersApi.log` / `fyersRequests.log` (request log at DEBUG level) into the
  working directory unless `log_path` is given. We always point it at a private, git-ignored
  state directory, because request logs can contain the Authorization header.
"""

from __future__ import annotations

import logging
import os
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from india_algo.brokers.base import (
    AuthError,
    BrokerError,
    RateLimitError,
    TransientError,
)
from india_algo.brokers.fyers.errors import raise_for_response
from india_algo.brokers.fyers.rate_limit import RateLimiter
from india_algo.logging_setup import register_secret

log = logging.getLogger(__name__)

# SDK method names verified against fyers-apiv3 3.3.0 (FyersModel). Read-only on purpose.
READ_ONLY_METHODS = frozenset({"history", "quotes", "quotes_v2", "get_profile", "funds"})


def _default_sdk_factory(client_id: str, token: str, log_dir: Path) -> Any:
    try:
        from fyers_apiv3 import fyersModel
    except ImportError as e:  # pragma: no cover - exercised only without the extra installed
        raise ImportError(
            "fyers-apiv3 not installed. Run: uv pip install -e '.[fyers]'"
        ) from e
    log_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(log_dir, 0o700)
    return fyersModel.FyersModel(
        client_id=client_id,
        token=token,
        is_async=False,
        log_path=str(log_dir),
        log_level="ERROR",
    )


class FyersClient:
    def __init__(
        self,
        app_id: str,
        access_token: str,
        limiter: RateLimiter,
        *,
        log_dir: Path = Path(".state/sdk_logs"),
        max_retries: int = 4,
        rate_limit_backoff_s: float = 65.0,
        sdk_factory: Callable[[str, str, Path], Any] = _default_sdk_factory,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        register_secret(access_token)
        self._limiter = limiter
        self._max_retries = max_retries
        self._rl_backoff = rate_limit_backoff_s
        self._sleep = sleep
        self._sdk = sdk_factory(app_id, access_token, log_dir)

    def call(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Invoke an allow-listed read-only SDK method and return the validated response."""
        if method not in READ_ONLY_METHODS:
            raise PermissionError(f"SDK method {method!r} is not allow-listed (read-only client)")
        fn = getattr(self._sdk, method)
        transient_attempts = 0
        rate_retried = False
        while True:
            self._limiter.acquire()  # DailyBudgetExhaustedError propagates, never retried
            try:
                resp = fn(data=payload) if payload is not None else fn()
                raise_for_response(resp)
                return resp
            except RateLimitError as e:
                if rate_retried:
                    log.error("rate limit hit again after backoff; aborting", extra={"code": e.code})
                    raise
                rate_retried = True
                log.warning(
                    "rate limited; backing off", extra={"code": e.code, "wait_s": self._rl_backoff}
                )
                self._sleep(self._rl_backoff)
            except AuthError:
                raise
            except BrokerError as e:
                if not isinstance(e, TransientError):
                    raise
                transient_attempts = self._backoff_or_raise(transient_attempts, e)
            except Exception as e:  # SDK raises raw requests/JSON errors on network/HTML replies
                wrapped = TransientError(f"{type(e).__name__}: {e}")
                transient_attempts = self._backoff_or_raise(transient_attempts, wrapped)

    def _backoff_or_raise(self, attempts: int, err: BrokerError) -> int:
        if attempts >= self._max_retries:
            raise err
        delay = min(30.0, 2.0**attempts) + random.uniform(0, 0.5)
        log.warning(
            "transient error; retrying",
            extra={"attempt": attempts + 1, "delay_s": round(delay, 2), "err": str(err)[:200]},
        )
        self._sleep(delay)
        return attempts + 1
