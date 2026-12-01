"""FYERS symbol master: download, cache, parse, validate.

Source: https://public.fyers.in/sym_details/NSE_CM.csv (public, no auth).
Column order from https://fyers.in/api-docs/v3/api/market-information/symbol-master/ :
Fytoken, Symbol Details, Exchange Instrument type, Minimum lot size, Tick size, ISIN,
Trading Session, Last update date, Expiry date, Symbol ticker, Exchange, Segment,
Scrip code, Underlying symbol, Underlying scrip code, Strike price, Option type,
Underlying FyToken, + 3 reserved columns. Verified against the live file (21 columns).

Always take the `Symbol ticker` value verbatim (e.g. `NSE:SBIN-EQ`, `NSE:NIFTY50-INDEX`).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger(__name__)

NSE_CM_URL = "https://public.fyers.in/sym_details/NSE_CM.csv"
_COLUMNS = [
    "fytoken", "name", "instrument_type", "lot_size", "tick_size", "isin", "session",
    "last_update", "expiry", "ticker", "exchange", "segment", "scrip_code",
    "underlying", "underlying_scrip_code", "strike", "option_type", "underlying_fytoken",
]


def download_master(
    dest: Path, url: str = NSE_CM_URL, *, max_age_hours: float = 12.0, force: bool = False,
    session: requests.Session | None = None,
) -> Path:
    """Download the symbol master unless a fresh copy exists. Atomic write."""
    if dest.exists() and not force:
        age_h = (time.time() - dest.stat().st_mtime) / 3600
        if age_h < max_age_hours:
            log.info("symbol master cache fresh", extra={"age_h": round(age_h, 1)})
            return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    resp = (session or requests).get(url, timeout=60, headers={"User-Agent": "india-algo-research"})
    resp.raise_for_status()
    if len(resp.content) < 10_000:
        raise ValueError(f"symbol master suspiciously small ({len(resp.content)} bytes)")
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(resp.content)
    tmp.replace(dest)
    return dest


@dataclass(frozen=True)
class SymbolCheck:
    ok: list[str] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    wrong_series: list[str] = field(default_factory=list)  # exists but not EQ/INDEX (e.g. BE)

    @property
    def all_ok(self) -> bool:
        return not self.not_found and not self.wrong_series


class SymbolMaster:
    def __init__(self, df: pd.DataFrame) -> None:
        self._df = df.set_index("ticker", drop=False)

    @classmethod
    def from_csv(cls, path: Path) -> SymbolMaster:
        df = pd.read_csv(
            path, header=None, usecols=range(len(_COLUMNS)), names=_COLUMNS,
            dtype=str, index_col=False, keep_default_na=False,
        )
        df["ticker"] = df["ticker"].str.strip()
        df = df[df["ticker"].str.startswith("NSE:")].drop_duplicates("ticker")
        df["series"] = df["ticker"].str.rsplit("-", n=1).str[-1]
        if len(df) < 500:
            raise ValueError(f"symbol master parsed only {len(df)} NSE rows; format changed?")
        return cls(df)

    def __contains__(self, ticker: str) -> bool:
        return ticker in self._df.index

    def info(self, ticker: str) -> pd.Series:
        return self._df.loc[ticker]

    def validate(self, tickers: list[str]) -> SymbolCheck:
        ok, missing, wrong = [], [], []
        for t in tickers:
            if t not in self:
                missing.append(t)
            elif self._df.loc[t, "series"] not in ("EQ", "INDEX"):
                wrong.append(t)
            else:
                ok.append(t)
        return SymbolCheck(ok, missing, wrong)
