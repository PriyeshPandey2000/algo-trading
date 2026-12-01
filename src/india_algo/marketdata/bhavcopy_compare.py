"""Row-level comparison of a vendor daily table against an OFFICIAL NSE bhavcopy (same date)."""

from __future__ import annotations

import pandas as pd

FIELDS = ["open", "high", "low", "close", "prev_close", "volume"]


def compare_day(
    official: pd.DataFrame, vendor: pd.DataFrame, series: tuple[str, ...] = ("EQ", "BE", "BZ"), tol: float = 1e-6
) -> dict:
    """Frames use the normalised columns of marketdata.nse_bhavcopy; compares the full (date, symbol, series) key set."""
    off = official[official["series"].isin(series)]
    m = off.merge(vendor, on=["date", "symbol", "series"], how="outer", suffixes=("_nse", "_vendor"), indicator=True)
    both = m[m["_merge"] == "both"]
    res = {
        "rows_nse": len(off),
        "rows_vendor": len(vendor),
        "only_nse": int((m["_merge"] == "left_only").sum()),
        "only_vendor": int((m["_merge"] == "right_only").sum()),
    }
    for c in FIELDS:
        d = (both[f"{c}_nse"] - both[f"{c}_vendor"]).abs()
        res[f"{c}_mismatch"] = int((d > tol).sum())
        res[f"{c}_maxdiff"] = float(d.max()) if len(d) else 0.0
    res["mismatch_examples"] = (
        both[
            (both[[f"{c}_nse" for c in FIELDS]].to_numpy() != both[[f"{c}_vendor" for c in FIELDS]].to_numpy()).any(axis=1)
        ][["symbol", "series"]]
        .head(5)
        .values.tolist()
    )
    res["clean"] = res["only_nse"] == 0 and res["only_vendor"] == 0 and all(res[f"{c}_mismatch"] == 0 for c in FIELDS)
    return res
