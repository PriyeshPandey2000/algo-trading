"""Causal indicators. Every output at row t uses data from rows <= t only.

"Previous N-day" quantities (prior_max / prior_min / prior_mean) are shifted by one row so the
current bar is NOT part of its own breakout window.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def prior_max(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).max().shift(1)


def prior_min(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).min().shift(1)


def prior_mean(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean().shift(1)


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    # first bar has no previous close: TR = high - low (concat(max) skipna already yields that)
    return tr


def wilder_atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's ATR: seed = simple mean of the first n true ranges, then
    ATR_t = (ATR_{t-1} * (n-1) + TR_t) / n.  NaN until n observations exist."""
    tr = true_range(high, low, close).to_numpy(dtype=float)
    out = np.full(len(tr), np.nan)
    if len(tr) >= n:
        out[n - 1] = tr[:n].mean()
        for i in range(n, len(tr)):
            out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return pd.Series(out, index=close.index, name=f"atr{n}")
