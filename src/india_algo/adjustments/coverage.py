"""Corporate-action COVERAGE and symbol eligibility.

Coverage is an explicit attestation ("for symbol S and period P the action record set is complete according to
source X"), not an absence of rows. A symbol is blocked wherever that cannot be established.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from india_algo.adjustments.actions import CorporateAction
from india_algo.adjustments.lineage import LineageMap


@dataclass(frozen=True)
class CoverageRecord:
    symbol: str
    from_date: date
    to_date: date
    source: str
    as_of: date
    complete: bool = True
    notes: str = ""


def load_coverage(path: str | Path) -> list[CoverageRecord]:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    return [
        CoverageRecord(
            r["symbol"],
            pd.Timestamp(r["from_date"]).date(),
            pd.Timestamp(r["to_date"]).date(),
            r["source"],
            pd.Timestamp(r["as_of"]).date(),
            r.get("complete", "true").strip().lower() in ("1", "true", "yes"),
            r.get("notes", ""),
        )
        for r in df.to_dict("records")
    ]


@dataclass(frozen=True)
class BlockReason:
    symbol: str
    from_date: date
    to_date: date
    code: str  # NO_COVERAGE | PARTIAL_COVERAGE | UNEXPLAINED_JUMP | INCOMPLETE_ACTION | LINEAGE_UNRESOLVED | NO_DATA
    detail: str


@dataclass
class Eligibility:
    window: tuple[date, date]
    blocks: list[BlockReason] = field(default_factory=list)

    def blocked_symbols(self) -> set[str]:
        return {b.symbol for b in self.blocks}

    def is_eligible(self, symbol: str, day: pd.Timestamp) -> bool:
        d = day.date()
        return not any(b.symbol == symbol and b.from_date <= d <= b.to_date for b in self.blocks)

    def reason(self, symbol: str, day: pd.Timestamp) -> str | None:
        d = day.date()
        for b in self.blocks:
            if b.symbol == symbol and b.from_date <= d <= b.to_date:
                return f"{b.code}: {b.detail}"
        return None

    def lines(self) -> list[str]:
        return [
            f"{b.symbol} {b.from_date}..{b.to_date} {b.code}: {b.detail}"
            for b in sorted(self.blocks, key=lambda b: (b.symbol, b.from_date, b.code))
        ]


def _uncovered(recs: list[CoverageRecord], lo: date, hi: date) -> list[tuple[date, date]]:
    """Sub-periods of [lo, hi] NOT inside any complete coverage record."""
    gaps, cur = [], lo
    for r in sorted((r for r in recs if r.complete), key=lambda r: r.from_date):
        if r.to_date < cur:
            continue
        if r.from_date > cur:
            gaps.append((cur, min(r.from_date - pd.Timedelta(days=1).to_pytimedelta(), hi)))
        cur = max(cur, r.to_date + pd.Timedelta(days=1).to_pytimedelta())
        if cur > hi:
            break
    if cur <= hi:
        gaps.append((cur, hi))
    return gaps


def compute_eligibility(
    symbols: list[str],
    window: tuple[date, date],
    *,
    coverage: list[CoverageRecord],
    actions: list[CorporateAction],
    jump_dates: dict[str, list[date]] | None = None,
    data_range: dict[str, tuple[date, date]] | None = None,
    lineage: LineageMap | None = None,
    jump_tolerance_days: int = 4,
    contamination_days: int | None = None,
    require_coverage: bool = True,
    ignore_incomplete_kinds: tuple = (),
    calendar: list[date] | None = None,
    symbol_dates: dict[str, list[date]] | None = None,
) -> Eligibility:
    """Block (symbol, period) wherever corporate-action completeness cannot be established.

    jump_dates: dates of large unexplained-looking moves per symbol (from validation); a jump is EXPLAINED only if a
    split/bonus/demerger/delisting record has an ex_date within `jump_tolerance_days` of it.

    Research options (the strict data gate never uses them, see docs/CORPORATE_ACTIONS_DESIGN.md section 8):
      require_coverage=False        do not block for the ABSENCE of a coverage attestation (NO_COVERAGE/PARTIAL_COVERAGE)
      ignore_incomplete_kinds       action kinds whose INCOMPLETE_ACTION block is handled elsewhere (event policy);
                                    they still EXPLAIN jumps
      calendar + symbol_dates       add DATA_GAP blocks where a symbol lacks sessions the calendar has inside its own range
    """
    el = Eligibility(window)
    lo_w, hi_w = window
    by_sym: dict[str, list[CorporateAction]] = {}
    for a in actions:
        by_sym.setdefault(a.symbol, []).append(a)
    for s in symbols:
        lo, hi = (data_range or {}).get(s, window)
        lo, hi = max(lo, lo_w), min(hi, hi_w)
        if lo > hi:
            el.blocks.append(BlockReason(s, lo_w, hi_w, "NO_DATA", "no stored data inside the tested window"))
            continue
        recs = [c for c in coverage if c.symbol == s]
        gaps = _uncovered(recs, lo, hi) if require_coverage else []
        for g_lo, g_hi in gaps:
            code = "NO_COVERAGE" if not [c for c in recs if c.complete] else "PARTIAL_COVERAGE"
            el.blocks.append(
                BlockReason(
                    s, g_lo, g_hi, code, "no attestation that the corporate-action record set is complete for this period"
                )
            )

        def span(event: date, lo: date = lo, hi: date = hi) -> tuple[date, date]:
            """Whole window by default; with contamination_days only [event-1d, event+N days] (indicator look-back)."""
            if contamination_days is None:
                return lo, hi
            one = pd.Timedelta(days=1).to_pytimedelta()
            return max(lo, event - one), min(hi, event + pd.Timedelta(days=contamination_days).to_pytimedelta())

        for a in by_sym.get(s, []):
            if a.kind in ignore_incomplete_kinds:
                continue
            for defect in a.validate_complete():
                b_lo, b_hi = span(a.ex_date)
                if b_lo <= b_hi:
                    el.blocks.append(BlockReason(s, b_lo, b_hi, "INCOMPLETE_ACTION", defect))
        explaining = [pd.Timestamp(a.ex_date) for a in by_sym.get(s, [])]
        for j in (jump_dates or {}).get(s, []):
            if not any(abs((pd.Timestamp(j) - e).days) <= jump_tolerance_days for e in explaining):
                b_lo, b_hi = span(j)
                if b_lo <= b_hi:
                    el.blocks.append(
                        BlockReason(
                            s,
                            b_lo,
                            b_hi,
                            "UNEXPLAINED_JUMP",
                            f"large one-day move on {j} with no matching corporate-action record",
                        )
                    )
        if calendar is not None and symbol_dates is not None and s in symbol_dates:
            have = set(symbol_dates[s])
            missing = [d for d in calendar if lo <= d <= hi and d not in have]
            if missing:
                b_lo, _ = span(missing[0])
                _, b_hi = span(missing[-1])
                detail = f"{len(missing)} session(s) missing inside the symbol's own range (series change or halt)"
                el.blocks.append(BlockReason(s, b_lo, b_hi, "DATA_GAP", detail))
        if lineage is not None:
            for lk in lineage.unresolved(s):
                el.blocks.append(
                    BlockReason(
                        s,
                        lo,
                        hi,
                        "LINEAGE_UNRESOLVED",
                        f"predecessor {lk.predecessor} link is UNVERIFIED ({lk.evidence or 'no evidence'})",
                    )
                )
    return el
