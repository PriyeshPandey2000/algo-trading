"""Corporate-action adjustment check (the data-integrity gate). Needs downloaded FYERS data.

Compares stored candles around the Nestle India split (2024-01-05) and Reliance bonus (2024-10-28).
Writes data/reference/adjustment_verification.json and docs/evidence/adjustment_check_<date>.md.
  --apply   if the verdict is ADJUSTED, flag every stored series as adjusted (otherwise nothing changes)
Exit: 0 ADJUSTED | 1 UNADJUSTED/INCONSISTENT | 2 NO_DATA/INCONCLUSIVE
"""

from __future__ import annotations

from pathlib import Path

from _common import base_parser, bootstrap

from india_algo.adjustments import CsvActionSource, save_verification, verify_all
from india_algo.marketdata.store import ParquetStore
from india_algo.timeutil import now_ist


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--events", default="config/corporate_actions/verification_events.csv")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    s = bootstrap(a.config)
    store = ParquetStore(s.data.root)
    now = now_ist()
    rep = verify_all(store, CsvActionSource(a.events).all(), now)
    save_verification(rep, s.data.reference_dir / "adjustment_verification.json")
    lines = [f"# FYERS adjustment check - {now:%Y-%m-%d %H:%M} IST", "", f"**Verdict: {rep.verdict}**", ""]
    for e in rep.events:
        lines += [f"## {e.symbol} ex-date {e.ex_date} ({e.kind}, expected raw factor {e.expected_factor})",
                  f"- verdict: **{e.verdict}** - {e.detail}",
                  f"- close {e.date_before}: {e.close_before} -> close {e.date_after}: {e.close_after} "
                  f"(ratio {e.observed_ratio})",
                  f"- median volume ratio after/before: {e.volume_ratio}",
                  f"- independent reference: {e.ref_check}", f"- corporate-action source: {e.source}", ""]
        print(f"{e.symbol:20s} {e.verdict:13s} {e.detail}")
    ev_dir = Path("docs/evidence")
    ev_dir.mkdir(parents=True, exist_ok=True)
    (ev_dir / f"adjustment_check_{now:%Y-%m-%d}.md").write_text("\n".join(lines))
    print("VERDICT:", rep.verdict)
    if a.apply and rep.verdict == "ADJUSTED":
        for sym in store.symbols():
            store.set_adjustment_status(sym, "adjusted", "split/bonus-adjusted per spot check "
                                        f"{now:%Y-%m-%d}; NOT dividend-adjusted")
        print("flagged all stored series as adjusted")
    return {"ADJUSTED": 0, "UNADJUSTED": 1, "INCONSISTENT": 1}.get(rep.verdict, 2)


if __name__ == "__main__":
    raise SystemExit(main())
