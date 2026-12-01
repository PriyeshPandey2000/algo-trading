"""Hard data-quality gate: decides what every backtest report is ALLOWED to claim.

  SYNTHETIC   all series are synthetic fixtures -> labelled "not evidence of anything"
  VERIFIED    Nestle + Reliance checks both ADJUSTED (fresh), every series flagged 'adjusted', no
              unexplained corporate-action jumps, no validation errors, AND complete documented corporate-action
              coverage for every symbol over the tested period (zero blocked symbols)
  UNRELIABLE  evidence that prices are NOT adjusted (or inconsistent) and we have not adjusted them
  UNVERIFIED  anything else (the default for real FYERS data until the checks are run)

Reports for any status other than VERIFIED must carry a prominent banner and `reliable=False`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

import pandas as pd

from india_algo.adjustments.actions import CorporateAction
from india_algo.marketdata.validation import validate_daily


class DataStatus(StrEnum):
    SYNTHETIC = "SYNTHETIC"
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    UNRELIABLE = "UNRELIABLE"


BANNERS = {
    DataStatus.SYNTHETIC: "SYNTHETIC DATA: pipeline demonstration only. These numbers say NOTHING about any "
    "real market, strategy or edge.",
    DataStatus.UNVERIFIED: "UNVERIFIED DATA{src}: corporate-action coverage is NOT attested and historical price "
    "adjustments are NOT verified (the data-integrity gate has not passed; reasons are listed in the report). "
    "RESULTS ARE NOT RELIABLE.",
    DataStatus.UNRELIABLE: "UNRELIABLE DATA{src}: evidence that prices are NOT corporate-action adjusted (or inconsistent). "
    "RESULTS ARE NOT RELIABLE.",
    DataStatus.VERIFIED: "Data checks passed{src} (split/bonus-adjusted; NOT dividend-adjusted; universe is today's "
    "constituents, not point-in-time => survivorship bias).",
}


def banner_for(status: DataStatus, provider: str | None = None) -> str:
    """Report banner. `provider` names the stored data source so the label is never mistaken for another one's."""
    src = f" (provider: {provider})" if provider and status is not DataStatus.SYNTHETIC else ""
    return BANNERS[status].format(src=src) if "{src}" in BANNERS[status] else BANNERS[status]


@dataclass
class GateResult:
    status: DataStatus
    reasons: list[str] = field(default_factory=list)

    @property
    def reliable(self) -> bool:
        return self.status is DataStatus.VERIFIED


def assess_data(
    store,
    symbols: list[str],
    verification: dict | None,
    now: datetime,
    *,
    actions: list[CorporateAction] | None = None,
    max_age_days: int = 30,
    jump_down: float = 0.30,
    jump_up: float = 0.50,
    eligibility=None,
) -> GateResult:
    metas = {s: store.read_meta(s) for s in symbols}
    missing = [s for s, m in metas.items() if m is None]
    if missing:
        return GateResult(DataStatus.UNVERIFIED, [f"no stored data for: {missing[:5]}"])
    statuses = {m.adjustment_status for m in metas.values()}
    if statuses == {"synthetic"}:
        return GateResult(DataStatus.SYNTHETIC, ["all series flagged synthetic"])
    if "synthetic" in statuses:
        return GateResult(DataStatus.UNRELIABLE, ["synthetic and real series mixed"])

    reasons: list[str] = []
    if verification is None:
        return GateResult(DataStatus.UNVERIFIED, ["no adjustment verification on record (run scripts/check_adjustments.py)"])
    verdict = verification.get("verdict")
    if verdict in ("UNADJUSTED", "INCONSISTENT"):
        if statuses == {"adjusted_by_us"}:
            # Raw vendor data is stored unadjusted; OUR pipeline adjusts at load time. The raw verdict is expected to be
            # UNADJUSTED; what must pass is the same Nestle/Reliance check on the pipeline's EXEC views (pipeline_verdict).
            pv, pt = verification.get("pipeline_verdict"), verification.get("pipeline_verified_at")
            if pv != "ADJUSTED" or pt is None:
                reasons.append(
                    "raw vendor data adjusted by our pipeline, but the pipeline's own Nestle/Reliance check "
                    f"(on exec views) is {pv or 'missing'}: run scripts/verify_pipeline_adjustment.py"
                )
            elif now - datetime.fromisoformat(pt) > timedelta(days=max_age_days):
                reasons.append("pipeline adjustment verification is stale")
        else:
            return GateResult(DataStatus.UNRELIABLE, [f"verification verdict {verdict}: provider prices not adjusted"])
    elif verdict != "ADJUSTED":
        return GateResult(DataStatus.UNVERIFIED, [f"verification verdict {verdict}"])
    else:
        age = now - datetime.fromisoformat(verification["verified_at"])
        if age > timedelta(days=max_age_days):
            return GateResult(DataStatus.UNVERIFIED, [f"verification is {age.days} days old (max {max_age_days})"])
        for sym, h in verification.get("data_hashes", {}).items():
            m = metas.get(sym)
            if m is not None and m.content_sha256 != h:
                reasons.append(f"{sym} data changed since it was verified")

    bad = {s for s, m in metas.items() if m.adjustment_status not in ("adjusted", "adjusted_by_us")}
    if bad:
        reasons.append(f"series not flagged adjusted: {sorted(bad)[:5]}")
    explained = {(a.symbol, pd.Timestamp(a.ex_date)) for a in (actions or [])}
    for s in symbols:
        df = store.read(s)
        rep = validate_daily(df, s, jump_down=jump_down, jump_up=jump_up, is_index=s.endswith("-INDEX"))
        if rep.errors:
            reasons.append(f"{s}: validation errors {sorted({i.code for i in rep.errors})}")
        for i in rep.issues:
            if i.code == "POSSIBLE_UNADJUSTED_ACTION" and not any((s, pd.Timestamp(d)) in explained for d in i.dates):
                reasons.append(f"{s}: unexplained large move on {i.dates[0]}")
                break
    # ---- complete corporate-action coverage is REQUIRED for VERIFIED (spot checks are not enough)
    if eligibility is None:
        reasons.append(
            "no corporate-action coverage attestation supplied (config/corporate_actions/coverage.csv): "
            "completeness of the action record set is unknown for every symbol"
        )
    elif eligibility.blocks:
        blocked = sorted(eligibility.blocked_symbols())
        reasons.append(
            f"{len(blocked)} symbol(s) blocked for incomplete corporate-action coverage: {blocked[:15]}"
            + (" ..." if len(blocked) > 15 else "")
        )
        reasons.extend(eligibility.lines()[:40])
    if reasons:
        return GateResult(DataStatus.UNVERIFIED, reasons)
    return GateResult(
        DataStatus.VERIFIED,
        [
            "provider adjustment verified, complete corporate-action coverage for all "
            "symbols and the tested period, no unexplained jumps"
        ],
    )
