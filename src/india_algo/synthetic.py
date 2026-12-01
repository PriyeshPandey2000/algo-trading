"""SYNTHETIC market generator for tests/demos. Everything produced here is fabricated data.

It is stored with adjustment_status="synthetic" so the integrity gate labels every report
"SYNTHETIC DATA ... says NOTHING about any real market". `edge=True` plants post-breakout drift so the
pipeline has something to find; `edge=False` is a pure random walk (a correct pipeline should NOT make
money after costs on it).
"""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd

from india_algo.marketdata.store import ParquetStore

TICK = 0.05


def _tick(x: np.ndarray) -> np.ndarray:
    return np.maximum(np.round(x / TICK) * TICK, TICK)


def make_market(n_symbols: int = 20, start: str = "2019-01-01", years: float = 4.0, seed: int = 7, *,
                edge: bool = False, missing_prob: float = 0.0, regimes: bool = True
                ) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=int(years * 252))
    n = len(dates)
    # market: regime-switching drift (bull / sideways / bear) -> market trend filter gets exercised
    mu = np.zeros(n)
    if regimes:
        i = 0
        while i < n:
            L = int(rng.integers(120, 300))
            mu[i:i + L] = rng.choice([0.0006, 0.0000, -0.0005], p=[0.5, 0.25, 0.25])
            i += L
    mret = mu + rng.normal(0, 0.009, n)
    mclose = 10_000 * np.cumprod(1 + mret)
    bench = pd.DataFrame({"open": _tick(np.r_[mclose[0], mclose[:-1]]), "high": _tick(mclose * 1.004),
                          "low": _tick(mclose * 0.996), "close": _tick(mclose), "volume": 0}, index=dates)
    bench["high"] = np.maximum.reduce([bench.high, bench.open, bench.close])
    bench["low"] = np.minimum.reduce([bench.low, bench.open, bench.close])
    bars: dict[str, pd.DataFrame] = {}
    for k in range(n_symbols):
        beta = rng.uniform(0.6, 1.4)
        drift = np.zeros(n)
        vol_mult = np.ones(n)
        if edge:       # planted: volume burst then multi-week drift
            t = int(rng.integers(60, 120))
            while t < n - 80:
                L = int(rng.integers(15, 45))
                drift[t:t + L] = rng.uniform(0.002, 0.005)
                vol_mult[t:t + 2] = rng.uniform(2.0, 3.5)
                t += int(rng.integers(120, 260))
        idio = rng.normal(0, 0.014, n)
        r = beta * mret + idio + drift
        close = rng.uniform(80, 3000) * np.cumprod(1 + r)
        open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, n))
        rngspan = np.abs(rng.normal(0.008, 0.004, n)) + 0.002
        high = np.maximum(open_, close) * (1 + rngspan)
        low = np.minimum(open_, close) * (1 - rngspan)
        vol = (rng.lognormal(13, 0.4, n) * vol_mult).astype("int64")
        df = pd.DataFrame({"open": _tick(open_), "high": _tick(high), "low": _tick(low), "close": _tick(close),
                           "volume": vol}, index=dates)
        df["high"] = np.maximum.reduce([df.high, df.open, df.close])
        df["low"] = np.minimum.reduce([df.low, df.open, df.close])
        if missing_prob > 0:
            drop = rng.random(n) < missing_prob
            df = df[~drop]
        bars[f"NSE:SYN{k:03d}-EQ"] = df
    return bars, bench


def write_synthetic_store(store: ParquetStore, bars: dict[str, pd.DataFrame], bench: pd.DataFrame,
                          benchmark_symbol: str, now: datetime) -> None:
    for sym, df in {**bars, benchmark_symbol: bench}.items():
        out = df.reset_index().rename(columns={"index": "date"})
        out = out[["date", "open", "high", "low", "close", "volume"]]
        out["volume"] = out["volume"].astype("int64")
        store.write(sym, out, now, adjustment_status="synthetic", notes="SYNTHETIC FIXTURE - fabricated data")
