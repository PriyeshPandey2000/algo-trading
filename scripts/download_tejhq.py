"""Bulk-download the TejHQ parquet trees pinned to a dataset revision (no API calls, no key, no broker).

  python scripts/download_tejhq.py --from-year 2016        # nse raw + actions + symbol_history (+ universe)
Writes data/vendor/tejhq/{REVISION.txt,SHA256SUMS.txt}. Data terms: personal research use only; NEVER redistribute or commit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import urllib.request
from pathlib import Path

from india_algo.vendors.tejhq.dataset import HF_BASE

API = "https://huggingface.co/api/datasets/tejhq/indian-markets"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--revision", help="dataset commit sha (default: current main, then pinned)")
    ap.add_argument("--from-year", type=int, default=2016)
    ap.add_argument("--adjusted", action="store_true", help="also fetch prices_adjusted (cross-check only; ~15-20 MB/year)")
    ap.add_argument("--out", default="data/vendor/tejhq")
    a = ap.parse_args()
    rev = a.revision or json.load(urllib.request.urlopen(API, timeout=30))["sha"]
    info = json.load(urllib.request.urlopen(f"{API}/revision/{rev}?blobs=true", timeout=30))
    want = []
    for sib in info["siblings"]:
        p = sib["rfilename"]
        yr = int(p.rsplit("_", 1)[-1][:4]) if p.endswith(".parquet") and p.rsplit("_", 1)[-1][:4].isdigit() else None
        if p.startswith("nse/year=") or p.startswith("actions/nse_"):
            if yr is None or yr >= a.from_year:
                want.append(p)
        elif (
            p in ("symbol_history/nse.parquet", "universe/nse_liquid.parquet")
            or a.adjusted
            and p.startswith("prices_adjusted/nse_")
            and yr
            and yr >= a.from_year
        ):
            want.append(p)
    out = Path(a.out)
    for p in want:
        dest = out / p
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["curl", "-sSL", "-m", "300", "-o", str(dest), f"{HF_BASE}/{rev}/{p}"], check=True)
        print("downloaded", p, dest.stat().st_size)
    (out / "REVISION.txt").write_text(rev + "\n")
    sums = [f"{hashlib.sha256((out / p).read_bytes()).hexdigest()}  {p}" for p in sorted(want)]
    (out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n")
    print(f"revision {rev}: {len(want)} files, manifest written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
