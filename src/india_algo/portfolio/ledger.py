"""Our portfolio ledger: the single source of truth for cash, positions, equity and trades.

Division of labour (see docs/EXECUTION_DESIGN.md):
  Nautilus  order lifecycle, matching, simulated fills
  Ledger    charges (the ONLY place fees are computed), cash, positions, daily mark-to-market,
            trade records, reconciliation against the engine - failing loudly on any mismatch.

Cash model
  gross_cash  = initial - sum(buys at engine price) + sum(sells at engine price)
                (must equal the Nautilus account balance exactly; Nautilus runs with ZERO fees)
  cash        = gross_cash - all charges - post-fill stop slippage   (what we can actually spend)

Intraday reclassification: if a stock is bought and sold in the same session the pair is charged
as `intraday` (STT on sell only, 0.003% stamp, 0.03% brokerage cap, no DP charge). The buy leg is
first booked as delivery (we cannot know at the buy) and corrected when the sell fills.

Stop slippage: daily bars cannot tell where inside a bar a stop really fills, so intrabar stop
exits are filled by Nautilus at the trigger and then worsened by `stop_slippage_bps` HERE, in the
ledger, as an explicit separate line (it is part of the reconciliation, never hidden).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from india_algo.costs.model import Charges, CostModel
from india_algo.risk.allocator import Snapshot
from india_algo.strategies.base import PositionView

FillKind = Literal["ENTRY", "EXIT_STOP", "EXIT_SIGNAL"]


class ReconciliationError(RuntimeError):
    """Ledger and execution engine disagree. Never continue past this."""


class DuplicateFillError(RuntimeError):
    """The same engine trade id was applied twice."""


@dataclass(frozen=True)
class Fill:
    symbol: str
    side: Literal["BUY", "SELL"]
    qty: int
    price: float                     # engine fill price (before our ledger-side stop slippage)
    day: pd.Timestamp                # IST session date
    ts_ns: int
    kind: FillKind
    trade_id: str
    order_ref: str = ""
    ref_price: float | None = None   # reference the fill is measured against (open quote / stop)


@dataclass
class LedgerPosition:
    symbol: str
    qty: int
    entry_price: float
    entry_day: pd.Timestamp
    entry_ts_ns: int
    entry_charges: Charges
    atr_at_entry: float = float("nan")
    stop: float = float("nan")
    initial_stop: float = float("nan")
    highest_close: float = float("nan")
    bars_held: int = 0
    last_close: float = float("nan")
    entry_ref_price: float | None = None
    signal_day: pd.Timestamp | None = None
    signal_close: float | None = None
    dividends_accrued: float = 0.0


@dataclass
class Ledger:
    initial_cash: float
    cost_model: CostModel
    stop_slippage_bps: float = 0.0
    tol: float = 0.011

    def __post_init__(self) -> None:
        self.gross_cash = float(self.initial_cash)
        self.cash = float(self.initial_cash)
        self.positions: dict[str, LedgerPosition] = {}
        self.trades: list[dict] = []
        self.fills: list[dict] = []
        self.equity_rows: list[dict] = []
        self.total_charges = Charges()
        self.stop_slippage_total = 0.0
        self._seen: set[str] = set()
        self.stale_mark_count = 0
        # Dividends are CASH owned by the ledger only (never in a price series that is also marked): accrued as a
        # receivable from the ex-date (so equity does not dip at ex-date), moved to cash on the pay date.
        self.dividend_receivable: list[dict] = []
        self.dividend_events: list[dict] = []
        self.dividend_cash_total = 0.0
        self.dividend_withholding_pct = 0.0

    # ---- fills -------------------------------------------------------------------------
    def apply_fill(self, f: Fill, *, atr: float = float("nan"), stop: float = float("nan"),
                   signal_day: pd.Timestamp | None = None, signal_close: float | None = None) -> None:
        if f.trade_id in self._seen:
            raise DuplicateFillError(f"trade id {f.trade_id} applied twice ({f.symbol} {f.side})")
        self._seen.add(f.trade_id)
        if f.qty <= 0 or f.price <= 0:
            raise ReconciliationError(f"invalid fill {f}")
        self.fills.append({"symbol": f.symbol, "side": f.side, "qty": f.qty, "price": f.price,
                           "day": f.day, "ts_ns": f.ts_ns, "kind": f.kind, "trade_id": f.trade_id,
                           "ref_price": f.ref_price})
        if f.side == "BUY":
            self._buy(f, atr, stop, signal_day, signal_close)
        else:
            self._sell(f)

    def _buy(self, f: Fill, atr: float, stop: float, signal_day, signal_close) -> None:
        if f.symbol in self.positions:
            raise ReconciliationError(f"duplicate entry: {f.symbol} already held")
        charges = self.cost_model.leg(f.day.date(), "BUY", f.qty, f.price, "delivery")
        cost = f.qty * f.price
        if self.cash - cost - charges.total < -self.tol:
            raise ReconciliationError(
                f"NO LEVERAGE VIOLATION: buying {f.symbol} needs {cost + charges.total:.2f}, "
                f"cash {self.cash:.2f}")
        self.gross_cash -= cost
        self.cash -= cost + charges.total
        self.total_charges = self.total_charges + charges
        self.positions[f.symbol] = LedgerPosition(
            f.symbol, f.qty, f.price, f.day, f.ts_ns, charges, atr, stop, stop, f.price, 0, f.price,
            f.ref_price, signal_day, signal_close)

    def _sell(self, f: Fill) -> None:
        pos = self.positions.get(f.symbol)
        if pos is None:
            raise ReconciliationError(f"sell of {f.symbol} with no ledger position (short/duplicate?)")
        if f.qty != pos.qty:
            raise ReconciliationError(
                f"partial/oversized exit not supported: sell {f.qty} vs held {pos.qty} ({f.symbol})")
        eff = f.price
        slip_cash = 0.0
        if f.kind == "EXIT_STOP" and self.stop_slippage_bps > 0:
            eff = f.price * (1 - self.stop_slippage_bps / 1e4)
            slip_cash = (f.price - eff) * f.qty
        intraday = pos.entry_day == f.day
        product = "intraday" if intraday else "delivery"
        exit_ch = self.cost_model.leg(f.day.date(), "SELL", f.qty, eff, product)
        entry_ch = pos.entry_charges
        if intraday:   # reclassify the buy leg
            new_entry = self.cost_model.leg(pos.entry_day.date(), "BUY", pos.qty, pos.entry_price, "intraday")
            self.cash += entry_ch.total - new_entry.total
            self.total_charges = self.total_charges + Charges(**{
                k: new_entry.as_dict()[k] - entry_ch.as_dict()[k] for k in entry_ch.as_dict()})
            entry_ch = new_entry
        proceeds = f.qty * eff
        self.gross_cash += f.qty * f.price
        self.cash += proceeds - exit_ch.total
        self.total_charges = self.total_charges + exit_ch
        self.stop_slippage_total += slip_cash
        gross_pnl = (f.price - pos.entry_price) * f.qty                 # engine prices
        total_ch = entry_ch + exit_ch
        net = gross_pnl - slip_cash - total_ch.total
        del self.positions[f.symbol]
        self.trades.append({
            "symbol": f.symbol, "signal_day": pos.signal_day, "entry_day": pos.entry_day,
            "exit_day": f.day, "qty": f.qty, "entry_price": pos.entry_price,
            "exit_price_engine": f.price, "exit_price_effective": eff,
            "exit_reason": f.kind if f.kind == "EXIT_STOP" else "SIGNAL",
            "signal_close": pos.signal_close, "entry_ref_price": pos.entry_ref_price,
            "initial_stop": pos.initial_stop, "final_stop": pos.stop, "atr_at_entry": pos.atr_at_entry,
            "bars_held": pos.bars_held, "product": product,
            "gross_pnl": gross_pnl, "stop_slippage": slip_cash, "dividend_income": pos.dividends_accrued,
            "entry_charges": entry_ch.total, "exit_charges": exit_ch.total,
            "total_charges": total_ch.total, "net_pnl": net + pos.dividends_accrued,
            **{f"chg_{k}": v for k, v in total_ch.as_dict().items()},
            "net_return_pct": (net + pos.dividends_accrued) / (pos.entry_price * pos.qty) * 100.0,
        })

    # ---- daily mark ---------------------------------------------------------------------
    def mark(self, day: pd.Timestamp, closes: dict[str, float]) -> dict:
        """Close-of-session mark-to-market using OUR bars (never the engine's lagging marks)."""
        stale = 0
        for sym, pos in self.positions.items():
            c = closes.get(sym)
            if c is None or (isinstance(c, float) and math.isnan(c)):
                stale += 1                                           # no bar today: stale mark
            else:
                pos.last_close = float(c)
                pos.highest_close = max(pos.highest_close, float(c))
            pos.bars_held += 1
        self.stale_mark_count += stale
        value = sum(p.qty * p.last_close for p in self.positions.values())
        recv = sum(r["amount"] for r in self.dividend_receivable)
        row = {"date": day, "cash": self.cash, "positions_value": value, "dividends_receivable": recv,
               "equity": self.cash + value + recv, "n_positions": len(self.positions), "stale_marks": stale}
        self.equity_rows.append(row)
        return row

    def snapshot(self, day: pd.Timestamp) -> Snapshot:
        value = sum(p.qty * p.last_close for p in self.positions.values())
        recv = sum(r["amount"] for r in self.dividend_receivable)
        return Snapshot(day, self.cash + value + recv, self.cash, value, len(self.positions),
                        frozenset(self.positions))

    def position_view(self, symbol: str) -> PositionView:
        p = self.positions[symbol]
        return PositionView(symbol, p.qty, p.entry_price, p.entry_day, p.stop, p.initial_stop,
                            p.highest_close, p.bars_held, p.atr_at_entry)

    def set_stop(self, symbol: str, stop: float) -> None:
        self.positions[symbol].stop = stop

    # ---- dividends -----------------------------------------------------------------------
    def accrue_dividend(self, symbol: str, ex_date: pd.Timestamp, amount_per_share: float, pay_day: pd.Timestamp) -> float:
        """Entitlement = shares held at the CLOSE before ex_date (call this from that session's close hook).
        Returns the accrued net amount (after withholding), 0 if the symbol is not held."""
        pos = self.positions.get(symbol)
        if pos is None:
            return 0.0
        gross = pos.qty * amount_per_share
        net = gross * (1 - self.dividend_withholding_pct)
        pos.dividends_accrued += net
        self.dividend_receivable.append({"symbol": symbol, "ex_date": ex_date, "pay_day": pay_day, "amount": net})
        self.dividend_events.append({"symbol": symbol, "ex_date": ex_date, "pay_day": pay_day, "qty": pos.qty,
                                     "per_share": amount_per_share, "gross": gross, "net": net, "paid_on": None})
        return net

    def adjust_levels_for_dividend(self, symbol: str, amount_per_share: float) -> float | None:
        """An ex-dividend session opens lower by ~the dividend. Lower the stop and the trailing high-water mark by the same
        amount so the mechanical drop cannot trigger a protective stop (the holder is paid the dividend in cash).
        Returns the new stop, or None if not held."""
        pos = self.positions.get(symbol)
        if pos is None:
            return None
        pos.stop -= amount_per_share
        pos.highest_close -= amount_per_share
        return pos.stop

    def pay_dividends(self, day: pd.Timestamp) -> float:
        """Move receivables due on/before `day` to cash. Cash only: `gross_cash` (engine reconciliation) is untouched."""
        due = [r for r in self.dividend_receivable if r["pay_day"] <= day]
        total = sum(r["amount"] for r in due)
        if due:
            self.dividend_receivable = [r for r in self.dividend_receivable if r["pay_day"] > day]
            self.cash += total
            self.dividend_cash_total += total
            for ev in self.dividend_events:
                if ev["paid_on"] is None and ev["pay_day"] <= day:
                    ev["paid_on"] = day
        return total

    def liquidation_cost_estimate(self, day: pd.Timestamp) -> float:
        """Hypothetical delivery-sell charges to flatten at last marks (reported separately)."""
        return sum(self.cost_model.leg(day.date(), "SELL", p.qty, p.last_close, "delivery").total
                   for p in self.positions.values())

    # ---- reconciliation ----------------------------------------------------------------
    def reconcile(self, engine_cash: float, engine_positions: dict[str, int], *, where: str = "") -> None:
        problems = []
        if abs(engine_cash - self.gross_cash) > self.tol:
            problems.append(f"gross cash: ledger {self.gross_cash:.2f} vs engine {engine_cash:.2f}")
        led = {s: p.qty for s, p in self.positions.items()}
        eng = {s: q for s, q in engine_positions.items() if q != 0}
        if led != eng:
            problems.append(f"positions: ledger {led} vs engine {eng}")
        if self.cash < -self.tol:
            problems.append(f"negative cash {self.cash:.2f} (leverage)")
        if problems:
            raise ReconciliationError(f"[{where}] " + "; ".join(problems))
