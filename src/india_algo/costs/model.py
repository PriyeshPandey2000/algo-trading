"""Per-leg Indian equity charges (NSE cash segment).

Single owner of fees: Nautilus is run with a ZERO fee model; the ledger asks this class for every charge,
so nothing is double counted.

Products
  delivery  CNC.   STT both sides, stamp on buy, DP charge on sell, brokerage cap 0.3%.
  intraday  A buy and sell of the same stock on the same session (reclassified by the ledger after the
            fact): STT on sell only, lower stamp, brokerage cap 0.03%, no DP charge.

Modes
  HISTORICAL (as_of=None)   each trade is charged the rate in force on its own date; dates outside any
                            confirmed effective period are flagged EXTRAPOLATED.
  FORWARD-LOOKING (as_of=d) the schedule in force on `d` is applied to EVERY trade date: "what would
                            today's costs have been". Explicit, disclosed, and never mistaken for history.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from india_algo.costs.schedule import ChargeStatus, CostSchedule

Side = Literal["BUY", "SELL"]
Product = Literal["delivery", "intraday"]
CRORE = 1e7


class PendingChargeError(RuntimeError):
    """Strict mode: a rate used is pending, extrapolated outside its dates, or has an open verification issue."""


def _r(x: float, nd: int = 2) -> float:
    q = Decimal(1).scaleb(-nd)
    return float(Decimal(repr(x)).quantize(q, rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class Charges:
    brokerage: float = 0.0
    stt: float = 0.0
    exchange_txn: float = 0.0
    ipft: float = 0.0
    sebi: float = 0.0
    stamp: float = 0.0
    gst: float = 0.0
    dp: float = 0.0
    clearing: float = 0.0

    @property
    def total(self) -> float:
        return _r(sum(asdict(self).values()))

    def as_dict(self) -> dict[str, float]:
        return asdict(self)

    def __add__(self, o: Charges) -> Charges:
        return Charges(**{k: _r(v + getattr(o, k)) for k, v in asdict(self).items()})


class CostModel:
    def __init__(self, schedule: CostSchedule, *, strict: bool = False, decimals: int = 2,
                 as_of: date | None = None) -> None:
        self.schedule = schedule
        self.strict = strict
        self.decimals = decimals
        self.as_of = as_of
        self.used: dict[str, dict[str, object]] = {}     # period key -> provenance actually used
        self._warn: dict[tuple[str, str], list] = {}      # (kind, component) -> [first_day, last_day, n, text]

    @property
    def mode(self) -> str:
        if self.as_of is not None:
            return f"FORWARD-LOOKING: schedule in force on {self.as_of} applied to every trade date"
        return "HISTORICAL: each trade charged the rate in force on its own date"

    # ---- provenance --------------------------------------------------------------------
    def _period(self, comp: str, day: date):
        if self.as_of is not None:
            day = self.as_of
        p, extrap = self.schedule.period_for(comp, day)
        if p.status is ChargeStatus.PENDING:
            msg = f"{comp}: rate for {day} is PENDING verification (source: {p.source})"
            if self.strict:
                raise PendingChargeError(msg)
            self._note("pending", comp, day, f"rate is PENDING verification (source: {p.source})")
        if p.open_issue:
            msg = f"{comp}: verification INCOMPLETE for {day}: {p.ambiguity}"
            if self.strict:
                raise PendingChargeError(msg)
            self._note("open_issue", comp, day, f"verification incomplete: {p.ambiguity}")
        if extrap:
            msg = (f"{comp}: {day} is outside any confirmed effective period; "
                   f"using nearest known rate (effective_from={p.effective_from})")
            if self.strict:
                raise PendingChargeError(msg)
            self._note("extrapolated", comp, day,
                       f"outside any confirmed effective period; nearest known rate used "
                       f"(effective_from={p.effective_from})")
        key = f"{comp}@{p.effective_from}"
        self.used[key] = {
            "component": comp, "effective_from": p.effective_from, "effective_to": p.effective_to,
            "status": p.status.value, "source": p.source, "values": dict(p.values), "extrapolated": extrap,
            "ambiguity": p.ambiguity, "open_issue": p.open_issue,
        }
        return p

    def _note(self, kind: str, comp: str, day: date, text: str) -> None:
        rec = self._warn.setdefault((kind, comp), [day, day, 0, text])
        rec[0], rec[1], rec[2] = min(rec[0], day), max(rec[1], day), rec[2] + 1

    @property
    def warnings(self) -> set[str]:
        """One line per (issue, component) with the affected date range, not one per trade."""
        return {f"{comp}: {text} - {first} .. {last} ({n} charge calculations)"
                for (_k, comp), (first, last, n, text) in self._warn.items()}

    def disclosure(self) -> list[dict[str, object]]:
        """Rows describing every rate period actually used in a run (for reports)."""
        return sorted(self.used.values(), key=lambda r: (str(r["component"]), str(r["effective_from"])))

    def overall_status(self) -> str:
        """'verified' only if every period used is verified (any tier), not extrapolated and has no open issue."""
        if not self.used:
            return "unused"
        bad = [u for u in self.used.values()
               if u["status"] == "pending" or u["extrapolated"] or u["open_issue"]]
        return "partial" if bad else "verified"

    def unresolved(self) -> list[str]:
        """Everything that stops the used rates being called fully verified."""
        out: list[str] = []
        for u in self.disclosure():
            if u["status"] == "pending":
                out.append(f"{u['component']}: PENDING - {u['source']}")
            if u["open_issue"]:
                out.append(f"{u['component']}: INCOMPLETE - {u['ambiguity']}")
            if u["extrapolated"]:
                out.append(f"{u['component']}: rate applied outside its confirmed dates")
        return out

    # ---- charges -----------------------------------------------------------------------
    def leg(self, day: date, side: Side, qty: int, price: float, product: Product) -> Charges:
        if qty <= 0 or price <= 0:
            raise ValueError(f"invalid leg qty={qty} price={price}")
        turnover = qty * price
        d = self.decimals
        b = self._period("brokerage", day).values
        cap = b["delivery_pct"] if product == "delivery" else b["intraday_pct"]
        brokerage = _r(min(b["flat_per_order"], cap * turnover), d)
        stt_rate = self._period("stt", day).values.get(f"{product}_{side.lower()}", 0.0)
        stt = _r(stt_rate * turnover, d)
        txn = _r(self._period("exchange_txn", day).values["rate"] * turnover, d)
        ipft = _r(self._period("ipft", day).values["per_crore"] / CRORE * turnover, d)
        sebi = _r(self._period("sebi", day).values["per_crore"] / CRORE * turnover, d)
        clearing = _r(self._period("clearing", day).values["rate"] * turnover, d)
        stamp = 0.0
        if side == "BUY":
            stamp = _r(self._period("stamp", day).values[f"{product}_buy"] * turnover, d)
        g = self._period("gst", day).values
        base = (brokerage * g.get("on_brokerage", 1.0) + txn * g.get("on_txn", 1.0) + sebi * g.get("on_sebi", 1.0)
                + ipft * g.get("on_ipft", 1.0) + clearing * g.get("on_clearing", 1.0))
        gst = _r(g["rate"] * base, d)
        dp = 0.0
        if side == "SELL" and product == "delivery":
            dpv = self._period("dp", day).values
            dp_base = dpv["flat_per_scrip"]
            dp = _r(dp_base * (1 + g["rate"] * g.get("on_dp", 1.0)), d) if dpv.get("gst_applies", 1.0) else _r(dp_base, d)
        return Charges(brokerage, stt, txn, ipft, sebi, stamp, gst, dp, clearing)

    def buy_cost_rate(self, day: date, product: Product = "delivery") -> float:
        """Approximate charges as a fraction of buy notional for a ~Rs1 lakh order (sizing buffer)."""
        c = self.leg(day, "BUY", 100, 1000.0, product)
        return c.total / 100_000.0
