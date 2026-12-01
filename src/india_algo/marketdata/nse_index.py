"""Official NSE daily index file (ind_close_all_DDMMYYYY.csv): benchmark series without any broker.

URL: https://nsearchives.nseindia.com/content/indices/ind_close_all_<DDMMYYYY>.csv  (one file per session, all indices).
This is a PRICE index (no dividends). Volume/turnover are published for index constituents.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

INDEX_URL = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv"


def index_url(day: pd.Timestamp) -> str:
    return INDEX_URL.format(ddmmyyyy=day.strftime("%d%m%Y"))


def parse_index_file(path: str | Path, index_name: str = "Nifty 50") -> dict | None:
    """Return {date, open, high, low, close} for `index_name` or None if the index is not in the file."""
    df = pd.read_csv(path, skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    row = df[df["Index Name"].str.strip().str.lower() == index_name.lower()]
    if row.empty:
        return None
    r = row.iloc[0]
    content_date = pd.to_datetime(r["Index Date"], format="%d-%m-%Y")
    # The FILE NAME date is authoritative: NSE has published files whose in-file date has day/month swapped
    # (e.g. ind_close_all_06042023.csv carries "04-06-2023").
    try:
        file_date = pd.to_datetime(Path(path).stem.rsplit("_", 1)[1], format="%d%m%Y")
    except (ValueError, IndexError):
        file_date = content_date
    return {
        "date": file_date,
        "content_date": content_date,
        "open": float(r["Open Index Value"]),
        "high": float(r["High Index Value"]),
        "low": float(r["Low Index Value"]),
        "close": float(r["Closing Index Value"]),
        "volume": int(float(r["Volume"])) if str(r["Volume"]).strip() not in ("", "-") else 0,
    }


def build_index_frame(files: list[Path], index_name: str = "Nifty 50") -> pd.DataFrame:
    rows = [r for f in files if (r := parse_index_file(f, index_name)) is not None]
    for r in rows:
        r.pop("content_date", None)
    df = pd.DataFrame(rows).sort_values("date").drop_duplicates("date").reset_index(drop=True)
    return df[["date", "open", "high", "low", "close", "volume"]].astype({"volume": "int64"})


class NseIndexProvider:
    """HistoricalDataProvider over cached OFFICIAL daily index files (Nifty 50 price index; volume as published)."""

    name = "nse_official_index"

    def __init__(self, files_dir: str | Path, index_name: str = "Nifty 50") -> None:
        self._dir, self._name = Path(files_dir), index_name
        self._frame: pd.DataFrame | None = None

    def frame(self) -> pd.DataFrame:
        if self._frame is None:
            self._frame = build_index_frame(sorted(self._dir.glob("ind_close_all_*.csv")), self._name)
        return self._frame

    def fetch_daily(self, symbol: str, start, end) -> pd.DataFrame:
        df = self.frame()
        return df[(df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))].reset_index(drop=True)
