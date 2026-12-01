"""Local, revision-pinned reader for the TejHQ parquet trees (nse/, actions/, symbol_history/, prices_adjusted/)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

HF_BASE = "https://huggingface.co/datasets/tejhq/indian-markets/resolve"


def split_fyers_symbol(symbol: str) -> tuple[str, str]:
    """'NSE:BAJAJ-AUTO-EQ' -> ('BAJAJ-AUTO', 'EQ'); 'NSE:M&M-EQ' -> ('M&M', 'EQ')."""
    m = re.fullmatch(r"NSE:(.+)-([A-Z]{1,3})", symbol)
    if not m:
        raise ValueError(f"not an NSE FYERS-style symbol: {symbol!r}")
    return m.group(1), m.group(2)


def to_fyers_symbol(ticker: str, series: str = "EQ") -> str:
    return f"NSE:{ticker}-{series}"


class TejhqDataset:
    def __init__(self, root: str | Path = "data/vendor/tejhq") -> None:
        self.root = Path(root)
        rev = self.root / "REVISION.txt"
        self.revision = rev.read_text().strip() if rev.exists() else "unknown"
        self._sums: dict[str, str] | None = None

    # ---- integrity ---------------------------------------------------------------------
    def manifest(self) -> dict[str, str]:
        if self._sums is None:
            p = self.root / "SHA256SUMS.txt"
            self._sums = {}
            if p.exists():
                for line in p.read_text().splitlines():
                    digest, _, name = line.partition("  ")
                    self._sums[name.strip().removeprefix("./")] = digest.strip()
        return self._sums

    def verify(self, rel_paths: list[str] | None = None) -> list[str]:
        """SHA-256 of local files against the recorded manifest. Returns problems (empty = intact)."""
        problems = []
        for rel, digest in self.manifest().items():
            if rel_paths is not None and rel not in rel_paths:
                continue
            f = self.root / rel
            if not f.exists():
                problems.append(f"missing {rel}")
            elif hashlib.sha256(f.read_bytes()).hexdigest() != digest:
                problems.append(f"hash mismatch {rel}")
        return problems

    # ---- tables ------------------------------------------------------------------------
    def _files(self, pattern: str) -> list[Path]:
        return sorted(self.root.glob(pattern))

    def raw(
        self,
        symbols: list[str] | None = None,
        series: tuple[str, ...] = ("EQ",),
        start: pd.Timestamp | None = None,
        end: pd.Timestamp | None = None,
    ) -> pd.DataFrame:
        """RAW (unadjusted) NSE bhavcopy rows. `symbols` are exchange tickers (no 'NSE:'/series)."""
        filters = [("series", "in", list(series))]
        if symbols is not None:
            filters.append(("symbol", "in", list(symbols)))
        frames = []
        for f in self._files("nse/year=*/nse_*.parquet"):
            year = int(f.stem.split("_")[1])
            if start is not None and year < start.year or end is not None and year > end.year:
                continue
            frames.append(pq.read_table(f, filters=filters).to_pandas())
        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames, ignore_index=True)
        df["date"] = pd.to_datetime(df["date"])
        if start is not None:
            df = df[df["date"] >= start]
        if end is not None:
            df = df[df["date"] <= end]
        return (
            df.drop(columns=[c for c in ("year", "month") if c in df.columns])
            .sort_values(["symbol", "date"])
            .reset_index(drop=True)
        )

    def actions(self, symbols: list[str] | None = None) -> pd.DataFrame:
        frames = [pd.read_parquet(f) for f in self._files("actions/nse_*.parquet")]
        df = pd.concat(frames, ignore_index=True)
        for c in ("ex_date", "record_date"):
            df[c] = pd.to_datetime(df[c])
        return df if symbols is None else df[df["symbol"].isin(symbols)].reset_index(drop=True)

    def symbol_history(self) -> pd.DataFrame:
        df = pd.read_parquet(self.root / "symbol_history/nse.parquet")
        for c in ("valid_from", "valid_to"):
            df[c] = pd.to_datetime(df[c])
        return df

    def adjusted(self, symbols: list[str], year: int) -> pd.DataFrame:
        f = self.root / f"prices_adjusted/nse_{year}.parquet"
        df = pq.read_table(f, filters=[("symbol", "in", symbols), ("series", "=", "EQ")]).to_pandas()
        df["date"] = pd.to_datetime(df["date"])
        return df
