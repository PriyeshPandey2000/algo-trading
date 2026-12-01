"""FYERS historical daily candle provider.

API facts (https://fyers.in/api-docs/v3/api/market-data/historical-data/):
* `fyers.history(data={symbol, resolution, date_format, range_from, range_to, ...})`
* resolution "1D" for daily; max 366 days per request for 1D/1W/1M
* candle = [epoch, open, high, low, close, volume]
* with date_format="1", range_from/range_to are 'yyyy-mm-dd'.

Unknowns handled defensively (see docs/FYERS_REQUIREMENTS.md):
* whether range_to is inclusive -> consecutive chunks overlap by one day; duplicates dropped
* corporate-action adjustment -> NOT assumed; downstream validation + restatement detection
* the still-forming current-session candle -> dropped until `candle_final_time`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta

import pandas as pd

from india_algo.brokers.base import DAILY_COLUMNS, InvalidRequestError
from india_algo.brokers.fyers.client import FyersClient
from india_algo.timeutil import candle_final_time, epoch_to_ist_date, now_ist

log = logging.getLogger(__name__)


def chunk_ranges(start: date, end: date, max_days: int) -> list[tuple[date, date]]:
    """Split [start, end] into windows of at most `max_days` days; adjacent windows share
    their boundary day (guards against an exclusive `range_to`)."""
    if start > end:
        raise ValueError(f"start {start} after end {end}")
    if max_days < 2:
        raise ValueError("max_days must be >= 2")
    out: list[tuple[date, date]] = []
    cur = start
    while True:
        stop = min(cur + timedelta(days=max_days - 1), end)
        out.append((cur, stop))
        if stop >= end:
            return out
        cur = stop  # shared boundary


def candles_to_frame(candles: list[list[float]]) -> pd.DataFrame:
    """Convert FYERS candles to the canonical daily frame (sorted, de-duplicated)."""
    if not candles:
        return pd.DataFrame({c: pd.Series(dtype="float64") for c in DAILY_COLUMNS}).astype(
            {"date": "datetime64[ns]", "volume": "int64"}
        )
    rows = []
    for c in candles:
        if len(c) < 6:
            raise InvalidRequestError(f"candle has {len(c)} fields, expected >= 6: {c!r}")
        rows.append((epoch_to_ist_date(c[0]), c[1], c[2], c[3], c[4], c[5]))
    df = pd.DataFrame(rows, columns=DAILY_COLUMNS)
    df["date"] = pd.to_datetime(df["date"])
    df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]].astype("float64")
    df["volume"] = df["volume"].astype("int64")
    # duplicates: keep the last occurrence (latest data wins), then sort
    df = df.drop_duplicates(subset="date", keep="last").sort_values("date").reset_index(drop=True)
    return df


class FyersHistoryProvider:
    name = "fyers"

    def __init__(
        self,
        client: FyersClient,
        *,
        chunk_days: int = 360,
        now: Callable[[], datetime] = now_ist,
    ) -> None:
        self._client = client
        self._chunk_days = chunk_days
        self._now = now

    def fetch_daily(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []
        for lo, hi in chunk_ranges(start, end, self._chunk_days):
            payload = {
                "symbol": symbol,
                "resolution": "1D",
                "date_format": "1",
                "range_from": lo.isoformat(),
                "range_to": hi.isoformat(),
            }
            resp = self._client.call("history", payload)
            frames.append(candles_to_frame(resp.get("candles") or []))
            log.info(
                "fetched chunk",
                extra={"symbol": symbol, "from": lo.isoformat(), "to": hi.isoformat(),
                       "rows": len(frames[-1])},
            )
        df = pd.concat(frames, ignore_index=True) if frames else candles_to_frame([])
        df = df.drop_duplicates(subset="date", keep="last").sort_values("date").reset_index(drop=True)
        # Drop candles outside requested window and the not-yet-final current session.
        now = self._now()
        keep = (df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))
        final = df["date"].map(lambda d: candle_final_time(d.date()) <= now)
        return df[keep & final].reset_index(drop=True)
