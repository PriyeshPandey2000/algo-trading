"""Dated, sourced charge schedule.

Every rate lives in a `ChargePeriod` carrying: effective date (or None when the source does
not state one), where it came from, and a verification status. We NEVER guess a rate: if a
period is unknown it must be added as `PENDING` (with the best-known placeholder value
clearly marked) and strict mode refuses to run with it.

Statuses
  verified_official   exchange/regulator primary document read in full (e.g. NSE circular)
  verified_secondary  >=2 independent broker/news sources agree; primary document not read
  verified_broker     the broker's own published schedule (broker-specific charges)
  pending             unverified; value is a placeholder and MUST NOT be relied on
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChargeStatus(StrEnum):
    VERIFIED_OFFICIAL = "verified_official"
    VERIFIED_SECONDARY = "verified_secondary"
    VERIFIED_BROKER = "verified_broker"
    PENDING = "pending"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChargePeriod(_Strict):
    """One rate in force for [effective_from, effective_to] (both inclusive).

    effective_from=None, effective_to=None  -> source states no dates: valid as of `retrieved` only.
    effective_from=None, effective_to=<d>   -> in force up to <d>; the START is not stated by the source.
    open_issue=True marks a period whose verification is knowingly INCOMPLETE (see `ambiguity`); it
    prevents the schedule from ever being called fully verified.
    """

    effective_from: date | None = None
    effective_to: date | None = None
    values: dict[str, float]
    status: ChargeStatus
    source: str
    retrieved: date | None = None
    note: str = ""
    ambiguity: str = ""
    open_issue: bool = False


class Component(_Strict):
    description: str
    periods: list[ChargePeriod] = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered(self) -> Component:
        if sum(p.effective_from is None and p.effective_to is not None for p in self.periods) > 1:
            raise ValueError("at most one period may have an unknown start")
        spans = []
        for p in self.periods:
            lo = p.effective_from or date.min
            hi = p.effective_to or date.max
            if lo > hi:
                raise ValueError("period starts after it ends")
            spans.append((lo, hi))
        for (a_lo, a_hi), (b_lo, _b_hi) in zip(spans, spans[1:], strict=False):
            if b_lo <= a_hi or b_lo < a_lo:
                raise ValueError("periods must be ordered and must not overlap")
        if sum(p.effective_from is None for p in self.periods) > 1:
            raise ValueError("at most one period may have an unknown start")
        if sum(p.effective_from is None and p.effective_to is None for p in self.periods) and len(self.periods) > 1:
            raise ValueError("an undated (as-of) period must be the only period of its component")
        return self


REQUIRED = ("brokerage", "stt", "exchange_txn", "ipft", "sebi", "stamp", "gst", "dp", "clearing")


class CostSchedule(_Strict):
    name: str
    currency: str = "INR"
    components: dict[str, Component]

    @model_validator(mode="after")
    def _complete(self) -> CostSchedule:
        missing = [c for c in REQUIRED if c not in self.components]
        if missing:
            raise ValueError(f"cost schedule missing components: {missing}")
        return self

    def period_for(self, component: str, day: date) -> tuple[ChargePeriod, bool]:
        """Return (period in force on `day`, extrapolated?).

        extrapolated=True when no period covers `day` (before the first known period, in a gap, after a
        closed last period, or before the retrieval date of an undated as-of rate): the nearest known rate
        is returned and the caller MUST disclose it.
        """
        periods = self.components[component].periods
        for p in periods:
            if p.effective_from is None and p.effective_to is None:      # as-of period
                if p.retrieved is not None and day >= p.retrieved:
                    return p, False
                return p, True
            lo = p.effective_from or date.min
            hi = p.effective_to or date.max
            if lo <= day <= hi:
                return p, False
        first, last = periods[0], periods[-1]
        first_lo = first.effective_from or date.min
        return (first if day < first_lo else last), True


def load_cost_schedule(path: str | Path) -> CostSchedule:
    return CostSchedule.model_validate(yaml.safe_load(Path(path).read_text()))
