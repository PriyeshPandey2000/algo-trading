from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from india_algo.logging_setup import clear_secrets
from india_algo.timeutil import IST

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.fixture(autouse=True)
def _clean_secrets():
    clear_secrets()
    yield
    clear_secrets()


def make_daily(start: str = "2024-01-01", n: int = 30, seed: int = 0, base: float = 100.0) -> pd.DataFrame:
    """Valid synthetic weekday OHLCV frame (test fixture only; never treated as market data)."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=n)
    close = base * np.cumprod(1 + rng.normal(0, 0.01, n))
    open_ = close * (1 + rng.normal(0, 0.002, n))
    high = np.maximum(open_, close) * 1.003
    low = np.minimum(open_, close) * 0.997
    vol = rng.integers(1_000, 5_000, n)
    return pd.DataFrame(
        {"date": dates, "open": open_, "high": high, "low": low, "close": close, "volume": vol}
    ).astype({"volume": "int64"})


def ist(y, m, d, hh=0, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=IST)


def epoch_for(d: date) -> int:
    """00:00 UTC epoch of date d (the form seen in FYERS docs examples)."""
    return int(datetime(d.year, d.month, d.day, tzinfo=__import__("datetime").UTC).timestamp())
