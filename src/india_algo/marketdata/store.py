"""Parquet store for daily candles with sidecar metadata.

Layout:  <root>/<provider>/1D/<EXCH>_<SYMBOL>.parquet  + .meta.json

Each file holds ONE price basis only. `adjustment_status` is recorded in metadata and
defaults to "unverified": FYERS does not document corporate-action adjustment, so nothing
downstream may assume prices are adjusted until a human verifies it (docs/DATA_LIMITATIONS.md
has the procedure) and records the result via `ParquetStore.write(adjustment_status=...)`.
Restated history (provider changed old prices) is archived, never merged.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

from india_algo.brokers.base import DAILY_COLUMNS


def _safe_name(symbol: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]", "_", symbol.replace(":", "_"))


def frame_hash(df: pd.DataFrame) -> str:
    """Deterministic content hash (used to pin datasets for reproducible backtests)."""
    h = pd.util.hash_pandas_object(df[DAILY_COLUMNS], index=False).to_numpy().tobytes()
    return hashlib.sha256(h).hexdigest()


@dataclass
class SeriesMeta:
    symbol: str
    provider: str
    resolution: str
    rows: int
    first_date: str
    last_date: str
    fetched_at: str  # ISO, tz-aware (IST)
    content_sha256: str
    adjustment_status: str = "unverified"  # unverified | adjusted | unadjusted
    notes: str = ""
    # Earliest start date we ASKED the provider for (not first_date: recent listings start later).
    requested_start: str = ""


class ParquetStore:
    def __init__(self, root: Path, provider: str = "fyers", resolution: str = "1D") -> None:
        self.dir = root / provider / resolution
        self.provider = provider
        self.resolution = resolution
        self.archive_dir = root / "_archive" / provider / resolution

    def path(self, symbol: str) -> Path:
        return self.dir / f"{_safe_name(symbol)}.parquet"

    def meta_path(self, symbol: str) -> Path:
        return self.dir / f"{_safe_name(symbol)}.meta.json"

    def exists(self, symbol: str) -> bool:
        return self.path(symbol).exists()

    def read(self, symbol: str) -> pd.DataFrame | None:
        p = self.path(symbol)
        return pd.read_parquet(p) if p.exists() else None

    def read_meta(self, symbol: str) -> SeriesMeta | None:
        p = self.meta_path(symbol)
        return SeriesMeta(**json.loads(p.read_text())) if p.exists() else None

    def write(
        self, symbol: str, df: pd.DataFrame, fetched_at: datetime, *,
        adjustment_status: str | None = None, notes: str = "", requested_start: str | None = None,
    ) -> SeriesMeta:
        if df.empty:
            raise ValueError(f"refusing to write empty series for {symbol}")
        if list(df.columns) != DAILY_COLUMNS:
            raise ValueError(f"unexpected columns {list(df.columns)}")
        if fetched_at.tzinfo is None:
            raise ValueError("fetched_at must be timezone-aware")
        if df["date"].duplicated().any() or not df["date"].is_monotonic_increasing:
            raise ValueError(f"{symbol}: series must be sorted with unique dates")
        prev = self.read_meta(symbol)
        meta = SeriesMeta(
            symbol=symbol, provider=self.provider, resolution=self.resolution, rows=len(df),
            first_date=df["date"].iloc[0].date().isoformat(),
            last_date=df["date"].iloc[-1].date().isoformat(),
            fetched_at=fetched_at.isoformat(), content_sha256=frame_hash(df),
            adjustment_status=adjustment_status or (prev.adjustment_status if prev else "unverified"),
            notes=notes or (prev.notes if prev else ""),
            requested_start=requested_start or (prev.requested_start if prev else ""),
        )
        self.dir.mkdir(parents=True, exist_ok=True)
        p, mp = self.path(symbol), self.meta_path(symbol)
        tmp, mtmp = p.with_suffix(".tmp"), mp.with_suffix(".tmp")
        df.to_parquet(tmp, index=False)
        mtmp.write_text(json.dumps(asdict(meta), indent=2))
        tmp.replace(p)  # data first, then meta; a crash between leaves stale-but-valid meta
        mtmp.replace(mp)
        return meta

    def set_adjustment_status(self, symbol: str, status: str, notes: str = "") -> SeriesMeta:
        """Record a human/script-verified adjustment status without touching the data (hash unchanged)."""
        meta = self.read_meta(symbol)
        if meta is None:
            raise FileNotFoundError(symbol)
        meta.adjustment_status = status
        if notes:
            meta.notes = notes
        mp = self.meta_path(symbol)
        tmp = mp.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(meta), indent=2))
        tmp.replace(mp)
        return meta

    def archive(self, symbol: str, reason: str) -> Path | None:
        """Move existing files aside (used when history was restated by the provider)."""
        p = self.path(symbol)
        if not p.exists():
            return None
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        dest = self.archive_dir / f"{p.stem}.{stamp}.{_safe_name(reason)}.parquet"
        shutil.move(p, dest)
        mp = self.meta_path(symbol)
        if mp.exists():
            shutil.move(mp, dest.with_suffix(".meta.json"))
        return dest

    def symbols(self) -> list[str]:
        if not self.dir.exists():
            return []
        out = []
        for mp in sorted(self.dir.glob("*.meta.json")):
            out.append(json.loads(mp.read_text())["symbol"])
        return out
