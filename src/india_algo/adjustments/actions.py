"""Corporate actions: records, CSV loading, and the (legacy) one-shot back-adjuster.

See docs/CORPORATE_ACTIONS_DESIGN.md. Records are facts with sources; nothing is inferred from prices.
Units: `amount` and price-denominated fields are in the share basis as ANNOUNCED at the time of the action.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Protocol

import pandas as pd


class ActionKind(StrEnum):
    SPLIT = "SPLIT"  # ratio_from:ratio_to  e.g. 1:10  (1 old share becomes 10)
    BONUS = "BONUS"  # ratio_from:ratio_to  e.g. 1:1   (1 bonus share per 1 held)
    CASH_DIVIDEND = "CASH_DIVIDEND"  # amount per share
    DEMERGER = "DEMERGER"  # parent_cost_fraction + child_symbol/child_ratio
    DELISTING = "DELISTING"  # ex_date = last trading date + 1 (first session without the stock)


PRICE_FACTOR_KINDS = (ActionKind.SPLIT, ActionKind.BONUS, ActionKind.DEMERGER)
VOLUME_FACTOR_KINDS = (ActionKind.SPLIT, ActionKind.BONUS)


@dataclass(frozen=True)
class CorporateAction:
    symbol: str
    ex_date: date
    kind: ActionKind
    ratio_from: float = 0.0
    ratio_to: float = 0.0
    source: str = ""
    note: str = ""
    ref_adjusted_prev_close: float | None = None
    amount: float = 0.0  # CASH_DIVIDEND: per share, announced basis
    announce_date: date | None = None  # when the market could first know (look-ahead control)
    pay_date: date | None = None  # CASH_DIVIDEND payment date if known
    child_symbol: str | None = None  # DEMERGER
    child_ratio: float = 0.0  # DEMERGER: child shares per parent share
    parent_cost_fraction: float | None = None  # DEMERGER: documented cost-basis share kept by the parent

    @property
    def price_factor(self) -> float:
        """Multiplier for PRICES before the ex-date (1.0 for dividends/delistings: handled elsewhere)."""
        if self.kind is ActionKind.SPLIT or self.kind is ActionKind.BONUS:
            if self.ratio_from <= 0 or self.ratio_to <= 0:
                raise ValueError(f"{self.kind} {self.symbol}: ratios must be positive")
            if self.kind is ActionKind.SPLIT:
                return self.ratio_from / self.ratio_to  # 1:10 -> 0.1
            return self.ratio_from / (self.ratio_from + self.ratio_to)  # bonus 1:1 -> 0.5
        if self.kind is ActionKind.DEMERGER:
            f = self.parent_cost_fraction
            if f is None or not 0 < f < 1:
                raise ValueError(f"DEMERGER {self.symbol}: documented parent_cost_fraction in (0,1) required")
            return f
        return 1.0

    @property
    def volume_factor(self) -> float:
        """Prices are multiplied by this, volumes DIVIDED by it (share-count changes only)."""
        return self.price_factor if self.kind in VOLUME_FACTOR_KINDS else 1.0

    def validate_complete(self) -> list[str]:
        """Human-readable defects that make this record unusable (=> symbol blocked)."""
        bad = []
        try:
            _ = self.price_factor
        except ValueError as e:
            bad.append(str(e))
        if self.kind is ActionKind.CASH_DIVIDEND and not (self.amount > 0 and math.isfinite(self.amount)):
            bad.append(f"CASH_DIVIDEND {self.symbol} {self.ex_date}: amount missing")
        if self.kind is ActionKind.DEMERGER and not self.child_symbol:
            bad.append(f"DEMERGER {self.symbol} {self.ex_date}: child_symbol missing")
        if self.announce_date is not None and self.announce_date > self.ex_date:
            bad.append(f"{self.kind} {self.symbol}: announce_date after ex_date")
        return bad


def allocate_cost_basis(parent_cost: float, parent_cost_fraction: float) -> tuple[float, float]:
    """Split a parent cost basis by the DOCUMENTED fraction -> (parent keeps, child receives). Sum is conserved."""
    if not 0 < parent_cost_fraction < 1:
        raise ValueError("parent_cost_fraction must be in (0,1)")
    keep = parent_cost * parent_cost_fraction
    return keep, parent_cost - keep


class CorporateActionSource(Protocol):
    def actions_for(self, symbol: str) -> list[CorporateAction]: ...


def _d(v) -> date | None:
    return None if v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == "" else pd.Timestamp(v).date()


def _f(v, default=0.0) -> float:
    return default if v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == "" else float(v)


def _s(v) -> str:
    return "" if v is None or (isinstance(v, float) and math.isnan(v)) else str(v)


class CsvActionSource:
    """CSV columns: symbol,ex_date,kind,ratio_from,ratio_to[,ref_adjusted_prev_close,source,note,amount,
    announce_date,pay_date,child_symbol,child_ratio,parent_cost_fraction]. Missing optional columns are fine."""

    def __init__(self, path: str | Path) -> None:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        self._by_symbol: dict[str, list[CorporateAction]] = {}
        for r in df.to_dict("records"):
            ref = _f(r.get("ref_adjusted_prev_close"), float("nan"))
            pcf = _f(r.get("parent_cost_fraction"), float("nan"))
            a = CorporateAction(
                r["symbol"],
                pd.Timestamp(r["ex_date"]).date(),
                ActionKind(r["kind"]),
                _f(r.get("ratio_from")),
                _f(r.get("ratio_to")),
                _s(r.get("source")),
                _s(r.get("note")),
                None if math.isnan(ref) else ref,
                _f(r.get("amount")),
                _d(r.get("announce_date")),
                _d(r.get("pay_date")),
                _s(r.get("child_symbol")) or None,
                _f(r.get("child_ratio")),
                None if math.isnan(pcf) else pcf,
            )
            self._by_symbol.setdefault(a.symbol, []).append(a)

    def actions_for(self, symbol: str) -> list[CorporateAction]:
        return sorted(self._by_symbol.get(symbol, []), key=lambda a: a.ex_date)

    def all(self) -> list[CorporateAction]:
        return sorted((a for v in self._by_symbol.values() for a in v), key=lambda a: (a.symbol, a.ex_date))


def adjust_daily(df: pd.DataFrame, actions: list[CorporateAction], *, already_adjusted: bool = False) -> pd.DataFrame:
    """Back-adjust RAW daily candles for split/bonus/demerger actions (prices x factor, volume / volume_factor).
    Dividends are NOT applied here (see adjustments.views). Refuses data flagged as already adjusted."""
    if already_adjusted:
        raise ValueError("refusing to adjust data that is already adjusted (would double-adjust)")
    out = df.copy()
    for a in sorted(actions, key=lambda x: x.ex_date):
        if a.kind not in PRICE_FACTOR_KINDS:
            continue
        mask = out["date"] < pd.Timestamp(a.ex_date)
        f = a.price_factor
        out.loc[mask, ["open", "high", "low", "close"]] = out.loc[mask, ["open", "high", "low", "close"]] * f
        vf = a.volume_factor
        if vf != 1.0:
            out.loc[mask, "volume"] = (out.loc[mask, "volume"] / vf).round().astype("int64")
    return out
