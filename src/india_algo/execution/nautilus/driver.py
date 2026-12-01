"""Nautilus driver: runs OUR strategy/allocator/ledger on Nautilus matching and order lifecycle.

Ownership
  strategy + allocator   what to buy/sell, how much, in what order (framework-agnostic)
  Nautilus               order lifecycle, matching, simulated fills (zero fees: fees are ours)
  Ledger                 charges, cash, positions, equity, trades; reconciled to the engine

Timeline of one session D (all IST):
  09:15  open quote (per stock)  -> pending orders decided at the previous close are SUBMITTED here
         market BUY fills at the open ask; signal-exit SELL at the open bid; an existing resting
         stop whose trigger is above the open bid triggers on this same quote (gap-through).
  09:15+ entry fill event       -> ledger books it, protective stop is SUBMITTED (it can only see
         what happens after the fill)
  15:30  daily bar (per stock)   -> Nautilus matches the stop against the bar's low (trigger price)
  15:30:00.001 session alert     -> ledger marks to market, reconciles to the engine, then:
         trailing stop updates, signal exits, entry candidates -> allocator -> pending orders
Everything decided at the alert can only execute at the NEXT session's open quote.

Failure policy: any order denial/rejection, duplicate fill, unexpected event ordering, or ledger/engine
mismatch raises `ExecutionInvariantError` / `ReconciliationError` immediately.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.backtest.models import FeeModel
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import INR
from nautilus_trader.model.data import Bar, QuoteTick
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, TimeInForce
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy as NTStrategy

from india_algo.costs.model import CostModel
from india_algo.execution.nautilus.assumptions import ExecutionAssumptions
from india_algo.execution.nautilus.data import (
    ALERT_TIME,
    CLOSE_TIME,
    OPEN_TIME,
    PRICE_PRECISION,
    SENTINEL_TIME,
    SessionEvent,
    bar_type_for,
    build_events,
    ceil_tick,
    day_from_ns,
    ist_ns,
    make_instrument,
)
from india_algo.portfolio.ledger import Fill, Ledger, ReconciliationError
from india_algo.risk.allocator import EntryIntent, RiskLimits, allocate
from india_algo.strategies.base import Strategy

VENUE = Venue("XNSE")


class ZeroFeeModel(FeeModel):
    """Nautilus charges NOTHING: every charge is computed once, by the ledger/CostModel."""

    def get_commission(self, order, fill_qty, fill_px, instrument):
        return Money(0, INR)


class ExecutionInvariantError(RuntimeError):
    """A timing / order-lifecycle invariant was violated. Results must not be used."""


@dataclass
class _PendingEntry:
    intent: EntryIntent
    decision_day: pd.Timestamp
    expected_day: pd.Timestamp


@dataclass
class EngineRun:
    ledger: Ledger
    decisions: pd.DataFrame
    events: list[dict]
    assumptions: ExecutionAssumptions
    engine_cash: float
    sessions: list[pd.Timestamp]
    order_count: int
    meta: list[SessionEvent] = field(default_factory=list)


class DailyDriver(NTStrategy):
    def __init__(
        self,
        *,
        strategy: Strategy,
        ledger: Ledger,
        limits: RiskLimits,
        cost_model: CostModel,
        assumptions: ExecutionAssumptions,
        bars: dict[str, pd.DataFrame],
        instruments: dict,
        sessions: list[pd.Timestamp],
        adv_lookup: Callable[[str, pd.Timestamp], float | None],
        entry_filter: Callable[[str, pd.Timestamp], str | None] | None = None,
        exit_override: Callable[[str, pd.Timestamp], str | None] | None = None,
        dividends: list | None = None,
        dividend_lag_days: int = 30,
        adjust_stops_for_dividends: bool = True,
    ) -> None:
        super().__init__()
        self._d_adj_div_stops = adjust_stops_for_dividends
        self._d_entry_filter, self._d_exit_override = entry_filter, exit_override
        self._d_dividends = sorted(dividends or [], key=lambda x: x.ex_date)
        self._d_div_done: set[tuple[str, object]] = set()
        self._d_div_lag = dividend_lag_days
        self._d_strategy, self._d_ledger, self._d_limits = strategy, ledger, limits
        self._d_cost, self._d_a = cost_model, assumptions
        self._d_bars, self._d_inst = bars, instruments
        self._d_sessions = sessions
        self._d_adv = adv_lookup
        self._d_sym_by_inst = {i.id: s for s, i in instruments.items()}
        self._d_next = {d: sessions[k + 1] for k, d in enumerate(sessions[:-1])}
        self._d_pending_entry: dict[str, _PendingEntry] = {}
        self._d_pending_exit: dict[str, str] = {}
        self._d_committed: dict[str, float] = {}
        self._d_stop_order: dict[str, object] = {}
        self._d_order_meta: dict[str, dict] = {}
        self._d_open_quote: dict[tuple[str, pd.Timestamp], tuple[int, float, float]] = {}
        self._d_orders_submitted = 0
        self.d_decisions: list[dict] = []
        self.d_events: list[dict] = []

    # ---- helpers -----------------------------------------------------------------------
    def _ev(self, ns: int, kind: str, symbol: str = "", **kw) -> None:
        self.d_events.append({"ns": int(ns), "kind": kind, "symbol": symbol, **kw})

    def _modify_stop(self, order, new_stop: float) -> bool:
        """Move the live stop to `new_stop`. Returns False (and submits NOTHING) when the price, rounded to the instrument's
        precision, equals the live trigger: Nautilus rejects such a ModifyOrder command with an error log."""
        if Price(new_stop, PRICE_PRECISION) == order.trigger_price:
            return False
        self.modify_order(order, trigger_price=Price(new_stop, PRICE_PRECISION))
        return True

    def _log(self, day, symbol, event, **detail) -> None:
        self.d_decisions.append({"day": day, "symbol": symbol, "event": event, **detail})

    def _engine_state(self) -> tuple[float, dict[str, int]]:
        acct = self.portfolio.account(VENUE)
        cash = acct.balance_total(INR).as_double()
        pos = {self._d_sym_by_inst[p.instrument_id]: int(p.signed_qty) for p in self.cache.positions_open()}
        return cash, pos

    # ---- lifecycle ---------------------------------------------------------------------
    def on_start(self) -> None:
        for inst in self._d_inst.values():
            self.subscribe_quote_ticks(inst.id)
            self.subscribe_bars(bar_type_for(inst))
        for day in self._d_sessions:
            self.clock.set_time_alert_ns(
                f"session-close-{day:%Y%m%d}", ist_ns(day, ALERT_TIME), self._on_session_close)

    def on_bar(self, bar: Bar) -> None:
        # Deliberately inert: the ledger marks from OUR bars at the alert. Recorded for ordering tests.
        self._ev(bar.ts_event, "BAR", self._d_sym_by_inst[bar.bar_type.instrument_id])

    # ---- the open: only here may pending orders be submitted ----------------------------
    def on_quote_tick(self, tick: QuoteTick) -> None:
        sym = self._d_sym_by_inst[tick.instrument_id]
        day = day_from_ns(tick.ts_event)
        if tick.ts_event == ist_ns(day, SENTINEL_TIME):      # clock keep-alive after the final close
            self._ev(tick.ts_event, "SENTINEL", sym)
            return
        if tick.ts_event != ist_ns(day, OPEN_TIME):
            raise ExecutionInvariantError(f"unexpected quote time for {sym}: {tick.ts_event}")
        bid, ask = tick.bid_price.as_double(), tick.ask_price.as_double()
        self._d_open_quote[(sym, day)] = (tick.ts_event, bid, ask)
        self._ev(tick.ts_event, "QUOTE", sym, bid=bid, ask=ask)
        if sym in self._d_pending_exit:
            self._execute_exit(sym, day, tick.ts_event, bid)
        if sym in self._d_pending_entry:
            self._execute_entry(sym, day, tick.ts_event, ask)

    def _execute_entry(self, sym: str, day: pd.Timestamp, ts: int, ask: float) -> None:
        pe = self._d_pending_entry.pop(sym)
        if day != pe.expected_day:                       # stock had no bar on the next session
            self._log(day, sym, "ENTRY_EXPIRED_NO_SESSION", expected=pe.expected_day, got=day)
            return
        led, a = self._d_ledger, self._d_a
        cost_rate = self._d_cost.buy_cost_rate(day.date())
        avail = led.cash - sum(self._d_committed.values())
        unit = ask * (1 + a.exec_cash_buffer_pct) * (1 + cost_rate)
        qty = min(pe.intent.qty, math.floor(avail / unit))
        if qty < 1:
            self._log(day, sym, "ENTRY_UNAFFORDABLE_AT_OPEN", ask=ask, avail=avail, planned=pe.intent.qty)
            return
        if qty < pe.intent.qty:
            self._log(day, sym, "ENTRY_QTY_REDUCED_AT_OPEN", planned=pe.intent.qty, qty=qty, ask=ask)
        self._d_committed[sym] = qty * unit
        order = self.order_factory.market(self._d_inst[sym].id, OrderSide.BUY, Quantity.from_int(qty))
        self._d_order_meta[str(order.client_order_id)] = {
            "kind": "ENTRY", "symbol": sym, "intent": pe.intent, "decision_day": pe.decision_day,
            "open_ts": ts, "ask": ask}
        self._ev(ts, "ENTRY_SUBMIT", sym, qty=qty)
        self._d_orders_submitted += 1
        self.submit_order(order)

    def _execute_exit(self, sym: str, day: pd.Timestamp, ts: int, bid: float) -> None:
        reason = self._d_pending_exit.pop(sym)
        if sym not in self._d_ledger.positions:         # a gap-through stop already closed it
            self._log(day, sym, "EXIT_SKIPPED_ALREADY_FLAT", reason=reason)
            return
        pos = self._d_ledger.positions[sym]
        stop = self._d_stop_order.get(sym)
        if stop is not None and stop.is_open:
            self.cancel_order(stop)
        order = self.order_factory.market(self._d_inst[sym].id, OrderSide.SELL,
                                          Quantity.from_int(pos.qty), reduce_only=True)
        self._d_order_meta[str(order.client_order_id)] = {
            "kind": "EXIT_SIGNAL", "symbol": sym, "reason": reason, "open_ts": ts, "bid": bid}
        self._ev(ts, "EXIT_SUBMIT", sym, qty=pos.qty, reason=reason)
        self._d_orders_submitted += 1
        self.submit_order(order)

    # ---- fills -------------------------------------------------------------------------
    def on_order_filled(self, ev) -> None:
        coid = str(ev.client_order_id)
        meta = self._d_order_meta.get(coid)
        sym = self._d_sym_by_inst[ev.instrument_id]
        day = day_from_ns(ev.ts_event)
        px, qty = ev.last_px.as_double(), int(ev.last_qty)
        side = "BUY" if ev.order_side == OrderSide.BUY else "SELL"
        self._ev(ev.ts_event, "FILL", sym, side=side, qty=qty, px=px, order_kind=(meta or {}).get("kind", "STOP"))
        led = self._d_ledger
        if meta is None:                                                   # resting stop order
            meta = {"kind": "EXIT_STOP", "symbol": sym}
        kind = meta["kind"]
        if kind == "ENTRY":
            self._d_committed.pop(sym, None)
            if side != "BUY":
                raise ExecutionInvariantError("entry order filled as SELL")
            # ---- THE TIMING INVARIANT: an entry may only fill at the open quote of the expected session
            oq = self._d_open_quote.get((sym, day))
            if oq is None or ev.ts_event != oq[0] or ev.ts_event != meta["open_ts"]:
                raise ExecutionInvariantError(
                    f"ENTRY {sym} filled at ts {ev.ts_event}, not at the {day.date()} open quote")
            if abs(px - oq[2]) > 1e-9:
                raise ExecutionInvariantError(f"ENTRY {sym} price {px} != open ask {oq[2]}")
            if ev.ts_event == ist_ns(day, CLOSE_TIME):
                raise ExecutionInvariantError("entry filled at a bar close")
            if not day > meta["decision_day"]:
                raise ExecutionInvariantError("entry filled on/before its signal day")
            intent: EntryIntent = meta["intent"]
            stop = ceil_tick(self._d_strategy.initial_stop(px, intent.atr), self._d_a.tick_size)
            ref_open = float(self._d_bars[sym].at[day, "open"])
            led.apply_fill(Fill(sym, "BUY", qty, px, day, ev.ts_event, "ENTRY", str(ev.trade_id), coid, ref_open),
                           atr=intent.atr, stop=stop, signal_day=meta["decision_day"], signal_close=intent.ref_close)
            so = self.order_factory.stop_market(
                self._d_inst[sym].id, OrderSide.SELL, Quantity.from_int(qty),
                Price(stop, PRICE_PRECISION), time_in_force=TimeInForce.GTC, reduce_only=True)
            self._d_order_meta[str(so.client_order_id)] = {"kind": "EXIT_STOP", "symbol": sym}
            self._d_stop_order[sym] = so
            self._ev(ev.ts_event, "STOP_SUBMIT", sym, stop=stop)
            self._d_orders_submitted += 1
            self.submit_order(so)
            self._log(day, sym, "ENTRY_FILLED", price=px, qty=qty, stop=stop, ref_open=ref_open)
        else:
            if side != "SELL":
                raise ExecutionInvariantError("exit order filled as BUY")
            if kind == "EXIT_SIGNAL":
                oq = self._d_open_quote.get((sym, day))
                if oq is None or ev.ts_event != oq[0]:
                    raise ExecutionInvariantError(f"signal EXIT {sym} not at the open quote")
            else:  # stop fill must happen inside its session window: open quote .. close bar
                if not (ist_ns(day, OPEN_TIME) <= ev.ts_event <= ist_ns(day, CLOSE_TIME)):
                    raise ExecutionInvariantError(f"stop fill {sym} outside session window")
            if kind == "EXIT_STOP" and sym in led.positions:
                ref = led.positions[sym].stop                      # measured against the stop level
            else:
                ref = float(self._d_bars[sym].at[day, "open"])     # signal exit: measured against the open
            led.apply_fill(Fill(sym, "SELL", qty, px, day, ev.ts_event, kind, str(ev.trade_id), coid, ref))
            so = self._d_stop_order.pop(sym, None)
            if kind == "EXIT_SIGNAL" and so is not None and so.is_open:
                self.cancel_order(so)
            self._log(day, sym, f"{kind}_FILLED", price=px, qty=qty)

    def on_order_denied(self, ev) -> None:
        meta = self._d_order_meta.get(str(ev.client_order_id), {})
        raise ExecutionInvariantError(f"order DENIED {meta.get('kind')} {meta.get('symbol')}: {ev.reason}")

    def on_order_rejected(self, ev) -> None:
        meta = self._d_order_meta.get(str(ev.client_order_id), {})
        raise ExecutionInvariantError(f"order REJECTED {meta.get('kind')} {meta.get('symbol')}: {ev.reason}")

    # ---- the close: decide for tomorrow --------------------------------------------------
    def _on_session_close(self, event) -> None:
        day = pd.Timestamp(event.name.rsplit("-", 1)[-1])
        led, st = self._d_ledger, self._d_strategy
        self._ev(event.ts_event, "ALERT", day=day)
        closes = {s: float(df.at[day, "close"]) for s, df in self._d_bars.items() if day in df.index}
        led.pay_dividends(day)                            # cash only: engine reconciliation compares gross_cash
        led.mark(day, closes)
        eng_cash, eng_pos = self._engine_state()
        led.reconcile(eng_cash, eng_pos, where=f"close {day.date()}")

        # (a) trailing stops: computed from the close, effective from the next session
        for sym in list(led.positions):
            if sym not in closes:
                continue
            view = led.position_view(sym)
            new = ceil_tick(st.next_stop(day, view, closes[sym]), self._d_a.tick_size)
            if new > view.stop + 1e-9:
                order = self._d_stop_order.get(sym)
                if order is None or not order.is_open:
                    raise ExecutionInvariantError(f"{sym}: ledger holds a position but its stop is not live")
                led.set_stop(sym, new)
                if self._modify_stop(order, new):
                    self._ev(event.ts_event, "STOP_MODIFY", sym, stop=new)
                    self._log(day, sym, "STOP_RAISED", stop=new)

        # (a2) dividends: entitlement is decided by what is held at THIS close; levels follow the mechanical ex-date drop
        self._accrue_dividends(day, event.ts_event)

        # (b) signal exits (execute at the next open). Corporate-action guard (announced demerger/delisting) wins.
        for sym in list(led.positions):
            if sym in self._d_pending_exit:
                continue
            reason = (self._d_exit_override(sym, day) if self._d_exit_override else None) \
                or st.exit_reason(day, led.position_view(sym))
            if reason:
                self._d_pending_exit[sym] = reason
                self._log(day, sym, "EXIT_PLANNED", reason=reason)

        # (c) stale pending entries (their session passed without a quote) expire
        for sym, pe in list(self._d_pending_entry.items()):
            if pe.expected_day <= day:
                del self._d_pending_entry[sym]
                self._log(day, sym, "ENTRY_EXPIRED_NO_SESSION", expected=pe.expected_day)

        # (d) new entries
        nxt = self._d_next.get(day)
        cands = st.candidates(day)
        if self._d_entry_filter and cands:
            kept = []
            for c in cands:
                why = self._d_entry_filter(c.symbol, day)
                if why:
                    self._log(day, c.symbol, "ENTRY_BLOCKED", reason=why)
                else:
                    kept.append(c)
            cands = kept
        snap = led.snapshot(day)
        if cands:
            if nxt is None:
                for c in cands:
                    self._log(day, c.symbol, "SIGNAL_NO_NEXT_SESSION", score=c.score)
                return
            pend = {s: p.intent.reserved_cash for s, p in self._d_pending_entry.items()}
            snap = type(snap)(snap.day, snap.equity, snap.cash, snap.exposure, snap.n_open, snap.held, pend)
            intents, rejects = allocate(
                cands, snap, self._d_limits, st, self._d_cost.buy_cost_rate(day.date()),
                lambda s: self._d_adv(s, day))
            for c in cands:
                self._log(day, c.symbol, "SIGNAL", score=c.score, atr=c.atr, ref_close=c.ref_close)
            for r in rejects:
                self._log(day, r.symbol, "ENTRY_REJECTED", reason=r.reason, detail=r.detail)
            for it in intents:
                self._d_pending_entry[it.symbol] = _PendingEntry(it, day, nxt)
                self._log(day, it.symbol, "ENTRY_PLANNED", qty=it.qty, binding=it.binding,
                          reserved=round(it.reserved_cash, 2), expected_day=nxt)

    def _accrue_dividends(self, day: pd.Timestamp, ts: int) -> None:
        """Accrue entitlements for ex-dates falling before the next session (held at THIS close) and lower stop levels."""
        led = self._d_ledger
        nxt = self._d_next.get(day)
        for dv in self._d_dividends:
            key = (dv.symbol, dv.ex_date)
            if key in self._d_div_done:
                continue
            ex = pd.Timestamp(dv.ex_date)
            if ex <= day:
                self._d_div_done.add(key)                 # before this window / already past: not ours to accrue
                continue
            if nxt is None or ex > nxt:
                continue
            self._d_div_done.add(key)
            pay = pd.Timestamp(dv.pay_date) if dv.pay_date else ex + pd.Timedelta(days=self._d_div_lag)
            amt = led.accrue_dividend(dv.symbol, ex, dv.amount_exec, pay)
            if amt:
                self._log(day, dv.symbol, "DIVIDEND_ACCRUED", ex_date=ex, amount=round(amt, 4), pay_day=pay)
                if self._d_adj_div_stops:
                    new = led.adjust_levels_for_dividend(dv.symbol, dv.amount_exec)
                    order = self._d_stop_order.get(dv.symbol)
                    if new is not None and order is not None and order.is_open:
                        new = ceil_tick(new, self._d_a.tick_size)
                        led.set_stop(dv.symbol, new)
                        if self._modify_stop(order, new):
                            self._ev(ts, "STOP_MODIFY", dv.symbol, stop=new)
                            self._log(day, dv.symbol, "STOP_ADJUSTED_FOR_DIVIDEND", stop=new)
                        else:
                            self._log(day, dv.symbol, "STOP_UNCHANGED_AFTER_DIVIDEND", stop=new)

    def on_stop(self) -> None:
        pass


def run_nautilus_backtest(
    *,
    strategy: Strategy,
    bars: dict[str, pd.DataFrame],
    sessions: list[pd.Timestamp],
    limits: RiskLimits,
    cost_model: CostModel,
    assumptions: ExecutionAssumptions,
    initial_cash: float,
    adv_lookup: Callable[[str, pd.Timestamp], float | None] = lambda s, d: None,
    entry_filter: Callable[[str, pd.Timestamp], str | None] | None = None,
    exit_override: Callable[[str, pd.Timestamp], str | None] | None = None,
    dividends: list | None = None,
    dividend_lag_days: int = 30,
    dividend_withholding_pct: float = 0.0,
    adjust_stops_for_dividends: bool = True,
) -> EngineRun:
    """Run one deterministic backtest. `bars` hold ONLY the evaluation window; `sessions` is the master
    calendar (benchmark dates) inside that window."""
    sessions = sorted(sessions)
    instruments = {s: make_instrument(s, assumptions.tick_size) for s in bars}
    ledger = Ledger(initial_cash, cost_model, stop_slippage_bps=assumptions.stop_slippage_bps)
    ledger.dividend_withholding_pct = dividend_withholding_pct

    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    try:
        engine.add_venue(
            venue=VENUE, oms_type=OmsType.NETTING, account_type=AccountType.CASH, base_currency=INR,
            starting_balances=[Money(initial_cash, INR)],
            fee_model=ZeroFeeModel(),                                 # fees are owned by the ledger
            bar_execution=True, bar_adaptive_high_low_ordering=(assumptions.bar_ordering == "adaptive"),
            reject_stop_orders=False,
        )
        for inst in instruments.values():
            engine.add_instrument(inst)
        data, meta = build_events(bars, instruments, assumptions)
        engine.add_data(data)
        driver = DailyDriver(
            strategy=strategy, ledger=ledger, limits=limits, cost_model=cost_model, assumptions=assumptions,
            bars=bars, instruments=instruments, sessions=sessions, adv_lookup=adv_lookup,
            entry_filter=entry_filter, exit_override=exit_override, dividends=dividends,
            dividend_lag_days=dividend_lag_days, adjust_stops_for_dividends=adjust_stops_for_dividends)
        engine.add_strategy(driver)
        engine.run()
        # ---- final reconciliation against the engine
        acct = engine.portfolio.account(VENUE)
        eng_cash = acct.balance_total(INR).as_double()
        eng_pos = {driver._d_sym_by_inst[p.instrument_id]: int(p.signed_qty) for p in engine.cache.positions_open()}
        ledger.reconcile(eng_cash, eng_pos, where="end of run")
        stray = [o for o in engine.cache.orders_open()
                 if driver._d_sym_by_inst[o.instrument_id] not in ledger.positions]
        if stray:
            raise ReconciliationError(f"{len(stray)} open orders without a position: {stray[:3]}")
        pending_stops = {driver._d_sym_by_inst[o.instrument_id] for o in engine.cache.orders_open()}
        if pending_stops != set(ledger.positions):
            raise ReconciliationError(f"resting stops {pending_stops} != open positions {set(ledger.positions)}")
        decisions = pd.DataFrame(driver.d_decisions)
        return EngineRun(ledger, decisions, driver.d_events, assumptions, eng_cash, sessions,
                         driver._d_orders_submitted, meta)
    finally:
        engine.dispose()
