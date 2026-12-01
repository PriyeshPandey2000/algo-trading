"""Symbol lineage: renames and successors.

Series are stitched ONLY when continuity is verified AND the junction checks pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path

import pandas as pd


class Continuity(StrEnum):
    VERIFIED_CONTINUOUS = "VERIFIED_CONTINUOUS"  # pure rename/ISIN-continuous, evidence recorded
    NOT_CONTINUOUS = "NOT_CONTINUOUS"  # demerger child, merger successor, relisting under new terms
    UNVERIFIED = "UNVERIFIED"


class LineageError(ValueError):
    pass


@dataclass(frozen=True)
class LineageLink:
    predecessor: str
    successor: str
    effective_date: date  # first session under the successor symbol
    continuity: Continuity
    evidence: str = ""


class LineageMap:
    def __init__(self, links: list[LineageLink]) -> None:
        self.links = sorted(links, key=lambda x: x.effective_date)
        self._by_succ = {x.successor: x for x in self.links}

    def link_for(self, successor: str) -> LineageLink | None:
        return self._by_succ.get(successor)

    def chain(self, symbol: str) -> list[LineageLink]:
        """Links walking back from `symbol` (newest first), following VERIFIED_CONTINUOUS links only."""
        out, cur = [], symbol
        while (lk := self._by_succ.get(cur)) is not None and lk.continuity is Continuity.VERIFIED_CONTINUOUS:
            out.append(lk)
            cur = lk.predecessor
        return out

    def symbol_at(self, canonical: str, day: date) -> str:
        """The ticker `canonical` traded under on `day` (point-in-time), following verified links backwards."""
        sym = canonical
        for lk in self.chain(canonical):
            if day < lk.effective_date:
                sym = lk.predecessor
            else:
                break
        return sym

    def unresolved(self, symbol: str) -> list[LineageLink]:
        lk = self._by_succ.get(symbol)
        return [lk] if lk is not None and lk.continuity is Continuity.UNVERIFIED else []


def load_lineage(path: str | Path) -> LineageMap:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    return LineageMap(
        [
            LineageLink(
                r["predecessor"],
                r["successor"],
                pd.Timestamp(r["effective_date"]).date(),
                Continuity(r["continuity"]),
                r.get("evidence", ""),
            )
            for r in df.to_dict("records")
        ]
    )


def stitch(
    successor: str,
    frames: dict[str, pd.DataFrame],
    lineage: LineageMap,
    *,
    max_gap_days: int = 10,
    max_junction_move: float = 0.25,
) -> tuple[pd.DataFrame, list[str]]:
    """Return (series, notes). Predecessor history is prepended only across VERIFIED_CONTINUOUS links that pass the
    junction checks; a failing junction RAISES (never silently stitches); non-verified links are left unstitched."""
    notes: list[str] = []
    parts = [frames[successor]]
    cur = successor
    while (lk := lineage.link_for(cur)) is not None:
        if lk.continuity is not Continuity.VERIFIED_CONTINUOUS:
            notes.append(f"{cur}: predecessor {lk.predecessor} NOT stitched ({lk.continuity.value})")
            break
        if lk.predecessor not in frames:
            raise LineageError(f"{cur}: verified predecessor {lk.predecessor} has no data")
        pred = frames[lk.predecessor]
        eff = pd.Timestamp(lk.effective_date)
        pred_part = pred[pred["date"] < eff]
        succ_first = parts[0][parts[0]["date"] >= eff]
        if pred_part.empty or succ_first.empty:
            raise LineageError(f"{cur}: predecessor or successor has no data around {lk.effective_date}")
        if (pred["date"] >= eff).any() or (parts[0]["date"] < eff).any():
            raise LineageError(
                f"{cur}: overlapping dates between {lk.predecessor} and {cur} "
                "(predecessor trades on/after the successor start, or successor before it)"
            )
        gap = (succ_first["date"].iloc[0] - pred_part["date"].iloc[-1]).days
        if gap > max_gap_days:
            raise LineageError(f"{cur}: {gap}-day gap at the junction exceeds {max_gap_days}")
        move = float(succ_first["open"].iloc[0] / pred_part["close"].iloc[-1] - 1)
        if abs(move) > max_junction_move:
            raise LineageError(f"{cur}: price discontinuity {move:+.1%} at the junction: refusing to stitch")
        parts.insert(0, pred_part)
        notes.append(f"{cur}: stitched {lk.predecessor} (to {pred_part['date'].iloc[-1].date()}), junction move {move:+.2%}")
        cur = lk.predecessor
    out = pd.concat(parts, ignore_index=True).sort_values("date").reset_index(drop=True)
    return out, notes
