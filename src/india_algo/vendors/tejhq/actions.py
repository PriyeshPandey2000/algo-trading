"""Convert TejHQ action rows into our CorporateAction records, and say honestly what could NOT be modelled.

Conventions (verified against observed ex-date price ratios by vendors.tejhq.audit):
  split   face_value_from -> face_value_to      SPLIT ratio_from=1, ratio_to=from/to        (10 -> 1 : 1:10)
  bonus   ratio_num : ratio_den  = bonus : held  BONUS ratio_from=held(den), ratio_to=bonus(num)   (2:1 = 2 new per 1 held)
  dividend cash_amount per share                 CASH_DIVIDEND (pay date unknown -> ledger default lag)
  demerger  no cost-basis fraction published     DEMERGER, INCOMPLETE on purpose (symbol blocked around it)
  bonus of PREFERENCE shares (e.g. NCRPS)        NOT an equity bonus: no price factor; unmodelled (bonus_preference)
  rights/buyback/merger/other                    NOT modelled (reported; blocked only if a price effect is observed)
  agm                                            ignored (not a price event)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

from india_algo.adjustments.actions import ActionKind, CorporateAction
from india_algo.vendors.tejhq.dataset import to_fyers_symbol

UNMODELLED = ("rights", "buyback", "merger", "other")


@dataclass(frozen=True)
class UnmodelledAction:
    symbol: str
    ex_date: pd.Timestamp
    kind: str
    raw_subject: str


@dataclass
class ConvertedActions:
    modelled: list[CorporateAction] = field(default_factory=list)
    unmodelled: list[UnmodelledAction] = field(default_factory=list)
    incomplete: list[CorporateAction] = field(default_factory=list)  # modelled kinds lacking required numbers


def _num(v) -> float:
    return 0.0 if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def _is_preference_bonus(subject: str | None) -> bool:
    s = (subject or "").lower()
    return "ncrps" in s or "preference" in s or "preferance" in s


def to_corporate_actions(
    actions: pd.DataFrame, rename: dict[str, str] | None = None, source: str = "TejHQ actions feed"
) -> ConvertedActions:
    """`rename` maps an ex-date ticker to the canonical ticker of a stitched chain (e.g. ZOMATO -> ETERNAL)."""
    out = ConvertedActions()
    for r in actions.sort_values(["symbol", "ex_date"]).itertuples():
        ticker = (rename or {}).get(r.symbol, r.symbol)
        sym, ex, t = to_fyers_symbol(ticker), r.ex_date.date(), r.type
        note = f"raw_subject: {r.raw_subject}"
        if t == "agm":
            continue
        if t in UNMODELLED:
            out.unmodelled.append(UnmodelledAction(sym, r.ex_date, t, r.raw_subject))
            continue
        if t == "bonus" and _is_preference_bonus(r.raw_subject):
            # e.g. TVS Motor 2025-08-25: 4 NCRPS (Rs10, 6% cumulative) per equity share; equity price basis unchanged.
            out.unmodelled.append(UnmodelledAction(sym, r.ex_date, "bonus_preference", r.raw_subject))
            continue
        if t == "split":
            fv_from, fv_to = _num(r.face_value_from), _num(r.face_value_to)
            a = CorporateAction(
                sym, ex, ActionKind.SPLIT, 1.0 if fv_to > 0 else 0.0, fv_from / fv_to if fv_to > 0 else 0.0, source, note
            )
        elif t == "bonus":
            num, den = _num(r.ratio_num), _num(r.ratio_den)
            a = CorporateAction(sym, ex, ActionKind.BONUS, den, num, source, note)
        elif t == "dividend":
            a = CorporateAction(sym, ex, ActionKind.CASH_DIVIDEND, source=source, note=note, amount=_num(r.cash_amount))
        elif t == "demerger":
            a = CorporateAction(sym, ex, ActionKind.DEMERGER, source=source, note=note)  # fraction + child unknown
        else:
            out.unmodelled.append(UnmodelledAction(sym, r.ex_date, t, r.raw_subject))
            continue
        out.modelled.append(a)
        if a.validate_complete():
            out.incomplete.append(a)
    return out
