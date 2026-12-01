"""Broker-neutral protocols and the common error hierarchy.

Only *read-only market data* is defined in M1. Order management interfaces are intentionally
absent: no code path in this milestone can place an order.
"""

from __future__ import annotations

from datetime import date
from typing import Protocol

import pandas as pd

DAILY_COLUMNS = ["date", "open", "high", "low", "close", "volume"]


class BrokerError(Exception):
    """Base class for broker/API failures. `code` is the broker's own code when known."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class AuthError(BrokerError):
    """Missing/expired/invalid token or app credentials. Never retried automatically."""


class PermissionDeniedError(AuthError):
    """App lacks the needed permission (e.g. Market Data)."""


class RateLimitError(BrokerError):
    """Broker throttled us. Repeated breaches can block the account for the day."""


class DailyBudgetExhaustedError(RateLimitError):
    """Our own client-side daily request budget is used up."""


class SymbolError(BrokerError):
    """Symbol invalid / unknown to the broker."""


class InvalidRequestError(BrokerError):
    """Request parameters rejected. Not retryable."""


class TransientError(BrokerError):
    """Network/5xx/non-JSON failure. Retryable with backoff."""


class HistoricalDataProvider(Protocol):
    """Fetch completed daily OHLCV candles for [start, end] (inclusive), IST dates.

    Returns columns `DAILY_COLUMNS`, `date` as datetime64[ns] (session date, no tz),
    sorted ascending, unique. Must exclude the still-forming current-session candle.
    """

    name: str

    def fetch_daily(self, symbol: str, start: date, end: date) -> pd.DataFrame: ...
