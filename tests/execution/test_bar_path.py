"""Intrabar high/low sequence: what the pinned Nautilus does, and why our results do not depend on it."""

from __future__ import annotations

import pandas as pd
import pytest
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import INR
from nautilus_trader.model.data import Bar, QuoteTick
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

from execution import scenarios as S
from india_algo.execution.nautilus.data import CLOSE_TIME, OPEN_TIME, bar_type_for, ist_ns, make_instrument
from india_algo.execution.nautilus.driver import VENUE, ZeroFeeModel

SC = S.build()


class _Probe(Strategy):
    def __init__(self, inst, lim, stp):
        super().__init__()
        self.i, self.lim, self.stp, self.done, self.seq = inst, lim, stp, False, []

    def on_start(self):
        self.subscribe_quote_ticks(self.i.id)

    def on_quote_tick(self, t):
        if not self.done:
            self.done = True
            self.submit_order(self.order_factory.market(self.i.id, OrderSide.BUY, Quantity.from_int(10)))

    def on_order_filled(self, ev):
        if ev.order_side == OrderSide.BUY:
            q = Quantity.from_int(5)
            self.submit_order(self.order_factory.limit(self.i.id, OrderSide.SELL, q, Price(self.lim, 2), reduce_only=True))
            self.submit_order(self.order_factory.stop_market(self.i.id, OrderSide.SELL, q, Price(self.stp, 2), reduce_only=True))
        else:
            self.seq.append(ev.order_type.name)


def _probe(o, h, lo, c, adaptive, lim, stp):
    day = pd.Timestamp("2024-01-03")
    inst = make_instrument("P", 0.05)
    eng = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    eng.add_venue(venue=VENUE, oms_type=OmsType.NETTING, account_type=AccountType.CASH, base_currency=INR,
                  starting_balances=[Money(1_000_000, INR)], fee_model=ZeroFeeModel(), bar_execution=True,
                  bar_adaptive_high_low_ordering=adaptive, reject_stop_orders=False)
    eng.add_instrument(inst)
    q = Quantity.from_int(1_000_000)
    t0, t1 = ist_ns(day, OPEN_TIME), ist_ns(day, CLOSE_TIME)
    eng.add_data([QuoteTick(inst.id, Price(o, 2), Price(o, 2), q, q, t0, t0),
                  Bar(bar_type_for(inst), Price(o, 2), Price(h, 2), Price(lo, 2), Price(c, 2),
                      Quantity.from_int(10**6), t1, t1)])
    s = _Probe(inst, lim, stp)
    eng.add_strategy(s)
    eng.run()
    eng.dispose()
    return s.seq


def test_pinned_nautilus_bar_path_FIXED_is_open_high_low_close():
    # high-side limit is reached BEFORE the low-side stop regardless of where the open sits
    assert _probe(92, 110, 90, 100, False, 105, 91) == ["LIMIT", "STOP_MARKET"]
    assert _probe(108, 110, 90, 100, False, 109, 95) == ["LIMIT", "STOP_MARKET"]


def test_pinned_nautilus_bar_path_ADAPTIVE_follows_open_proximity():
    assert _probe(92, 110, 90, 100, True, 105, 91) == ["STOP_MARKET", "LIMIT"]    # open nearer low: O,L,H,C
    assert _probe(108, 110, 90, 100, True, 109, 95) == ["LIMIT", "STOP_MARKET"]   # open nearer high: O,H,L,C


@pytest.mark.parametrize("name", [k for k in SC])
def test_results_are_identical_under_both_bar_orderings(name):
    """Long-only with protective sell stops updated only at the close: the stop is hit iff the session
    low <= stop, whichever of high/low comes first. (A profit target or intrabar trailing stop WOULD make
    the sequence matter; if either is ever added, use the conservative low-before-high path and extend this.)"""
    def digest(er):
        return ([(f["symbol"], f["side"], f["qty"], f["price"], f["day"], f["ts_ns"]) for f in er.ledger.fills],
                [round(r["equity"], 6) for r in er.ledger.equity_rows])
    a = digest(S.run(SC[name], assumptions=S.zero_slip(bar_ordering="fixed")))
    b = digest(S.run(SC[name], assumptions=S.zero_slip(bar_ordering="adaptive")))
    assert a == b
