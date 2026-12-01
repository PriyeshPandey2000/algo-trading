"""Configurable NSE universe.

IMPORTANT: constituent files are SNAPSHOTS (as of the date in settings). They are today's
index members, not point-in-time membership. Backtesting a strategy on them is subject to
survivorship bias (see docs/DATA_LIMITATIONS.md). `Universe.pit_safe` is always False until a
point-in-time membership source is added, and consumers must surface that in reports.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from india_algo.config import UniverseSettings

log = logging.getLogger(__name__)

SURVIVORSHIP_WARNING = (
    "Universe = constituents as of {as_of}, NOT point-in-time membership. Results are subject "
    "to survivorship/look-ahead bias in stock selection: names that were dropped, delisted or "
    "merged are absent and today's winners are over-represented."
)


@dataclass(frozen=True)
class Universe:
    symbols: tuple[str, ...]
    benchmark: str
    as_of: date
    sources: tuple[str, ...]
    pit_safe: bool = False

    @property
    def warning(self) -> str:
        return SURVIVORSHIP_WARNING.format(as_of=self.as_of)

    @property
    def all_symbols(self) -> tuple[str, ...]:
        """Tradable symbols plus the benchmark (benchmark first)."""
        return (self.benchmark, *self.symbols)


def read_constituents_csv(path: Path) -> list[str]:
    """Parse an NSE index constituent CSV (columns: Company Name, Industry, Symbol, Series, ISIN)."""
    df = pd.read_csv(path, dtype=str)
    missing = {"Symbol", "Series"} - set(df.columns)
    if missing:
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    df = df.dropna(subset=["Symbol", "Series"])
    return [f"NSE:{s.strip()}-{ser.strip()}" for s, ser in zip(df["Symbol"], df["Series"], strict=True)]


def build_universe(cfg: UniverseSettings, base_dir: Path = Path(".")) -> Universe:
    syms: list[str] = []
    for f in cfg.constituent_files:
        p = f if f.is_absolute() else base_dir / f
        found = read_constituents_csv(p)
        log.info("loaded constituents", extra={"file": str(f), "n": len(found)})
        syms.extend(found)
    syms.extend(cfg.extra_symbols)
    seen: dict[str, None] = {}
    for s in syms:
        seen.setdefault(s, None)
    ordered = tuple(s for s in seen if s != cfg.benchmark)
    if not ordered:
        raise ValueError("universe is empty")
    uni = Universe(ordered, cfg.benchmark, cfg.as_of, tuple(str(f) for f in cfg.constituent_files))
    log.warning(uni.warning)
    return uni
