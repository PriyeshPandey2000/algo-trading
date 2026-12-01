"""Download OFFICIAL NSE files (no broker, no credentials): daily bhavcopy and the daily index file.

  --bhavcopy DATE...        ISO dates; picks the layout NSE publishes for that date (cmts | legacy | sec_full)
  --index-range FROM TO     one ind_close_all file per weekday (404 = holiday, skipped)
Files go to data/vendor/nse_official/ (git-ignored). Parallel, polite (3 workers), resumable.
"""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from india_algo.marketdata.nse_index import index_url

MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
OUT = Path("data/vendor/nse_official")


def fetch(url: str, dest: Path) -> bool:
    if dest.exists() and dest.stat().st_size > 2000:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        ["curl", "-sSL", "-m", "40", "-A", "Mozilla/5.0", "-o", str(dest), "-w", "%{http_code} %{size_download}", url],
        capture_output=True,
        text=True,
    )
    code, _, size = (r.stdout or "0 0").partition(" ")
    ok = code == "200" and int(size or 0) > 2000
    if not ok and dest.exists():
        dest.unlink()
    return ok


def bhav_urls(d: dt.date) -> list[tuple[str, str]]:
    m = MON[d.month - 1]
    return [
        (f"cmts_{d}.zip", f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"),
        (
            f"legacy_{d}.zip",
            f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{d.year}/{m}/cm{d.day:02d}{m}{d.year}bhav.csv.zip",
        ),
        (f"secfull_{d}.csv", f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"),
    ]


def get_bhav(d: dt.date) -> str | None:
    for name, url in bhav_urls(d):
        if fetch(url, OUT / "bhavcopy" / name):
            return name
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bhavcopy", nargs="*", default=[])
    ap.add_argument("--index-range", nargs=2, metavar=("FROM", "TO"))
    ap.add_argument("--delay", type=float, default=0.0, help="seconds to sleep between requests (single worker when > 0)")
    a = ap.parse_args()
    for d in a.bhavcopy:
        print(d, get_bhav(dt.date.fromisoformat(d)))
    if a.index_range:
        days = [x for x in pd.bdate_range(*a.index_range)]

        def one(day):
            return day.date(), fetch(index_url(day), OUT / "index" / f"ind_close_all_{day:%d%m%Y}.csv")

        if a.delay > 0:
            import time

            res = []
            for day in days:
                dest = OUT / "index" / f"ind_close_all_{day:%d%m%Y}.csv"
                cached = dest.exists() and dest.stat().st_size > 2000
                res.append(one(day))
                if not cached:
                    time.sleep(a.delay)
        else:
            with ThreadPoolExecutor(3) as ex:
                res = list(ex.map(one, days))
        ok = sum(1 for _, k in res if k)
        print(f"index files: {ok} downloaded/cached of {len(days)} weekdays ({len(days) - ok} holidays/unavailable)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
