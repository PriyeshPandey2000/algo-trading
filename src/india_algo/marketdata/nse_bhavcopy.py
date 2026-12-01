"""Parsers for OFFICIAL NSE end-of-day bhavcopy files (independent reference for vendor data checks).

Three official layouts, all published at nsearchives.nseindia.com:
  legacy   content/historical/EQUITIES/<Y>/<MON>/cm<DD><MON><YYYY>bhav.csv.zip   (to Jan-2024; later days return 404)
  sec_full products/content/sec_bhavdata_full_<DDMMYYYY>.csv                      (2020+; adds delivery data)
  cmts     content/cm/BhavCopy_NSE_CM_0_0_0_<YYYYMMDD>_F_0000.csv.zip             (SEBI CMTS layout, from 2024-07-08)
Normalised columns: date, symbol, series, isin, open, high, low, close, last, prev_close, volume, turnover, trades.
Turnover is in INR (sec_full publishes lakhs: converted).
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pandas as pd

COLS = [
    "date",
    "symbol",
    "series",
    "isin",
    "open",
    "high",
    "low",
    "close",
    "last",
    "prev_close",
    "volume",
    "turnover",
    "trades",
]


def _read_csv(path: Path) -> pd.DataFrame:
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            name = z.namelist()[0]
            return pd.read_csv(io.BytesIO(z.read(name)), skipinitialspace=True)
    return pd.read_csv(path, skipinitialspace=True)


def parse_official(path: str | Path) -> pd.DataFrame:
    p = Path(path)
    df = _read_csv(p)
    df.columns = [c.strip() for c in df.columns]
    if "TckrSymb" in df.columns:  # CMTS
        out = pd.DataFrame(
            {
                "date": pd.to_datetime(df["TradDt"]).dt.date,
                "symbol": df["TckrSymb"].str.strip(),
                "series": df["SctySrs"].str.strip(),
                "isin": df["ISIN"],
                "open": df["OpnPric"],
                "high": df["HghPric"],
                "low": df["LwPric"],
                "close": df["ClsPric"],
                "last": df["LastPric"],
                "prev_close": df["PrvsClsgPric"],
                "volume": df["TtlTradgVol"],
                "turnover": df["TtlTrfVal"],
                "trades": df["TtlNbOfTxsExctd"],
            }
        )
    elif "TOTTRDQTY" in df.columns:  # legacy
        out = pd.DataFrame(
            {
                "date": pd.to_datetime(df["TIMESTAMP"], format="%d-%b-%Y").dt.date,
                "symbol": df["SYMBOL"].str.strip(),
                "series": df["SERIES"].str.strip(),
                "isin": df.get("ISIN"),
                "open": df["OPEN"],
                "high": df["HIGH"],
                "low": df["LOW"],
                "close": df["CLOSE"],
                "last": df["LAST"],
                "prev_close": df["PREVCLOSE"],
                "volume": df["TOTTRDQTY"],
                "turnover": df["TOTTRDVAL"],
                "trades": df["TOTALTRADES"],
            }
        )
    elif "TTL_TRD_QNTY" in df.columns:  # sec_bhavdata_full
        out = pd.DataFrame(
            {
                "date": pd.to_datetime(df["DATE1"].str.strip(), format="%d-%b-%Y").dt.date,
                "symbol": df["SYMBOL"].str.strip(),
                "series": df["SERIES"].str.strip(),
                "isin": None,
                "open": pd.to_numeric(df["OPEN_PRICE"], errors="coerce"),
                "high": pd.to_numeric(df["HIGH_PRICE"], errors="coerce"),
                "low": pd.to_numeric(df["LOW_PRICE"], errors="coerce"),
                "close": pd.to_numeric(df["CLOSE_PRICE"], errors="coerce"),
                "last": pd.to_numeric(df["LAST_PRICE"], errors="coerce"),
                "prev_close": pd.to_numeric(df["PREV_CLOSE"], errors="coerce"),
                "volume": pd.to_numeric(df["TTL_TRD_QNTY"], errors="coerce"),
                "turnover": pd.to_numeric(df["TURNOVER_LACS"], errors="coerce") * 1e5,
                "trades": pd.to_numeric(df["NO_OF_TRADES"], errors="coerce"),
            }
        )
    else:
        raise ValueError(f"{p.name}: unrecognised NSE bhavcopy layout {list(df.columns)[:8]}")
    return out[COLS].reset_index(drop=True)
