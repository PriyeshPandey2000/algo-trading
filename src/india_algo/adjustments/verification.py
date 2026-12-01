"""Empirical check: are stored FYERS prices adjusted for splits/bonuses?

For each known event we compare the last close BEFORE the ex-date with the first close ON/AFTER it:
  ratio ~ price_factor (e.g. 0.1)  -> RAW/unadjusted history (the corporate action is visible as a drop)
  ratio ~ 1                         -> ADJUSTED history (continuous)
Anything else is INCONCLUSIVE (a genuine large move can mimic either; needs human review).
Volume ratio is reported as supporting evidence (raw volume steps up ~1/factor after a split).
Optional independent reference: the exchange's adjusted previous close (Reliance: 1327.85).
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from india_algo.adjustments.actions import CorporateAction

TOL = 0.10  # log-distance tolerance for classification
REF_TOL = 0.03  # tolerance for the independent reference close


@dataclass
class EventEvidence:
    symbol: str
    ex_date: str
    kind: str
    expected_factor: float
    close_before: float | None = None
    close_after: float | None = None
    date_before: str | None = None
    date_after: str | None = None
    observed_ratio: float | None = None
    volume_ratio: float | None = None
    ref_adjusted_prev_close: float | None = None
    ref_check: str = "n/a"
    verdict: str = "NO_DATA"  # ADJUSTED | UNADJUSTED | INCONCLUSIVE | NO_DATA
    detail: str = ""
    source: str = ""


@dataclass
class VerificationReport:
    verified_at: str
    events: list[EventEvidence] = field(default_factory=list)
    data_hashes: dict[str, str] = field(default_factory=dict)

    @property
    def verdict(self) -> str:
        v = [e.verdict for e in self.events]
        if not v or all(x == "NO_DATA" for x in v):
            return "NO_DATA"
        if "UNADJUSTED" in v and "ADJUSTED" in v:
            return "INCONSISTENT"
        if "UNADJUSTED" in v:
            return "UNADJUSTED"
        if all(x == "ADJUSTED" for x in v):
            return "ADJUSTED"
        return "INCONCLUSIVE"


def verify_event(df: pd.DataFrame | None, a: CorporateAction) -> EventEvidence:
    ev = EventEvidence(
        a.symbol,
        a.ex_date.isoformat(),
        a.kind.value,
        a.price_factor,
        ref_adjusted_prev_close=a.ref_adjusted_prev_close,
        source=a.source,
    )
    if df is None or df.empty:
        ev.detail = "no stored data for symbol"
        return ev
    ex = pd.Timestamp(a.ex_date)
    before, after = df[df["date"] < ex], df[df["date"] >= ex]
    if before.empty or after.empty:
        ev.detail = "stored history does not span the ex-date"
        return ev
    b, af = before.iloc[-1], after.iloc[0]
    ev.close_before, ev.close_after = float(b["close"]), float(af["close"])
    ev.date_before, ev.date_after = b["date"].date().isoformat(), af["date"].date().isoformat()
    if (af["date"] - ex).days > 5 or (ex - b["date"]).days > 7:
        ev.detail = "gap of more than a few days around the ex-date"
        return ev
    r = ev.close_after / ev.close_before
    ev.observed_ratio = r
    vb, va = before["volume"].tail(10).median(), after["volume"].head(10).median()
    ev.volume_ratio = float(va / vb) if vb else None
    d_adj, d_raw = abs(math.log(r)), abs(math.log(r / a.price_factor))
    if d_adj <= TOL and d_adj < d_raw:
        ev.verdict, ev.detail = "ADJUSTED", f"close ratio {r:.3f} ~ 1: continuous across ex-date"
    elif d_raw <= TOL and d_raw < d_adj:
        ev.verdict, ev.detail = "UNADJUSTED", f"close ratio {r:.3f} ~ factor {a.price_factor:.3f}: raw prices"
    else:
        ev.verdict, ev.detail = "INCONCLUSIVE", f"close ratio {r:.3f} matches neither 1 nor {a.price_factor:.3f}"
    if a.ref_adjusted_prev_close:
        ref = a.ref_adjusted_prev_close
        if abs(ev.close_before / ref - 1) <= REF_TOL:
            ev.ref_check = f"stored prev close {ev.close_before:.2f} ~ exchange-adjusted ref {ref:.2f} (ADJUSTED)"
        elif abs(ev.close_before * a.price_factor / ref - 1) <= REF_TOL:
            ev.ref_check = f"stored prev close {ev.close_before:.2f} ~ raw (adjusted would be {ref:.2f})"
        else:
            ev.ref_check = f"stored prev close {ev.close_before:.2f} matches neither raw nor ref {ref:.2f}"
    return ev


def verify_all(store, actions: list[CorporateAction], now: datetime) -> VerificationReport:
    rep = VerificationReport(verified_at=now.isoformat())
    for a in actions:
        df = store.read(a.symbol)
        rep.events.append(verify_event(df, a))
        meta = store.read_meta(a.symbol)
        if meta:
            rep.data_hashes[a.symbol] = meta.content_sha256
    return rep


def save_verification(rep: VerificationReport, path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "verified_at": rep.verified_at,
                "verdict": rep.verdict,
                "data_hashes": rep.data_hashes,
                "events": [asdict(e) for e in rep.events],
            },
            indent=2,
        )
    )


def load_verification(path: str | Path) -> dict | None:
    p = Path(path)
    return json.loads(p.read_text()) if p.exists() else None


def verify_pipeline(exec_frames: dict, actions: list[CorporateAction], now: datetime) -> VerificationReport:
    """Run the SAME event check on the pipeline's EXEC views (frames indexed by date). Raw vendor data is expected to read
    UNADJUSTED; what must read ADJUSTED is what our engine actually trades on."""
    rep = VerificationReport(verified_at=now.isoformat())
    for a in actions:
        df = exec_frames.get(a.symbol)
        rep.events.append(verify_event(None if df is None else df.reset_index(), a))
    return rep


def merge_pipeline_verification(path: str | Path, rep: VerificationReport) -> dict:
    """Write pipeline_verdict/pipeline_events into the verification JSON (keeping the raw-data verdict untouched)."""
    p = Path(path)
    data = (
        json.loads(p.read_text())
        if p.exists()
        else {"verified_at": rep.verified_at, "verdict": "NO_DATA", "data_hashes": {}, "events": []}
    )
    data["pipeline_verdict"] = rep.verdict
    data["pipeline_verified_at"] = rep.verified_at
    data["pipeline_events"] = [asdict(e) for e in rep.events]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2))
    return data
