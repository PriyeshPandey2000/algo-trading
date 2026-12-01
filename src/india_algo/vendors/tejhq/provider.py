"""HistoricalDataProvider over the local TejHQ parquet (reuses HistoryDownloader / ParquetStore / validation unchanged).

Returns RAW, unadjusted EQ-series daily candles exactly as published by NSE (verified identical to official bhavcopy on a
sample of dates). Adjustment is NOT done here: corporate actions are applied by india_algo.adjustments.
Rename chains (same ISIN, new ticker) are stitched ONLY when the lineage links given are VERIFIED_CONTINUOUS and the junction
checks in adjustments.lineage.stitch pass; otherwise the successor starts its own history.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from india_algo.adjustments.lineage import LineageMap, stitch
from india_algo.brokers.base import DAILY_COLUMNS
from india_algo.vendors.tejhq.dataset import TejhqDataset, split_fyers_symbol, to_fyers_symbol


class TejhqHistoricalProvider:
    name = "tejhq"

    def __init__(self, dataset: TejhqDataset, lineage: LineageMap | None = None) -> None:
        self._ds = dataset
        self._lineage = lineage or LineageMap([])
        self._cache: dict[str, pd.DataFrame] = {}
        self.notes: dict[str, list[str]] = {}

    def preload(self, symbols: list[str]) -> None:
        """Read all tickers (incl. predecessors in the lineage chain) once."""
        tickers = set()
        for s in symbols:
            tk, _ = split_fyers_symbol(s)
            tickers.add(tk)
            for lk in self._lineage.chain(s):
                tickers.add(split_fyers_symbol(lk.predecessor)[0])
        raw = self._ds.raw(sorted(tickers))
        for tk, g in raw.groupby("symbol"):
            self._cache[to_fyers_symbol(tk)] = g[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)

    def _series(self, symbol: str) -> pd.DataFrame:
        if symbol not in self._cache:
            self.preload([symbol])
        base = self._cache.get(symbol)
        if base is None:
            empty = pd.DataFrame({c: pd.Series(dtype="float64") for c in DAILY_COLUMNS})
            empty["date"] = pd.to_datetime(empty["date"])
            return empty.astype({"volume": "int64"})
        if self._lineage.link_for(symbol) is None:
            return base
        out, notes = stitch(symbol, {s: self._cache[s] for s in self._cache}, self._lineage)
        self.notes[symbol] = notes
        return out

    def fetch_daily(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        df = self._series(symbol)
        m = (df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))
        out = df.loc[m, DAILY_COLUMNS].copy()
        out["volume"] = out["volume"].astype("int64")
        for c in ("open", "high", "low", "close"):
            out[c] = out[c].astype("float64")
        return out.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
