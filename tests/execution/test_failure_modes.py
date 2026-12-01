"""Fail loudly: any ledger/engine disagreement, denial, or invariant breach must raise."""

from __future__ import annotations

import pytest

from execution import scenarios as S
from india_algo.execution.nautilus import ExecutionInvariantError
from india_algo.portfolio import Ledger, ReconciliationError

SC = S.build()


def test_ledger_engine_mismatch_raises(monkeypatch):
    orig = Ledger._buy

    def bad_buy(self, f, atr, stop, signal_day, signal_close):
        orig(self, f, atr, stop, signal_day, signal_close)
        self.gross_cash -= 1.0                            # silently corrupt our books by Rs1
    monkeypatch.setattr(Ledger, "_buy", bad_buy)
    with pytest.raises(ReconciliationError, match="gross cash"):
        S.run(SC["S1"])


def test_ledger_position_mismatch_raises(monkeypatch):
    orig = Ledger._buy

    def bad_buy(self, f, atr, stop, signal_day, signal_close):
        orig(self, f, atr, stop, signal_day, signal_close)
        self.positions[f.symbol].qty += 1                 # ledger believes it holds one extra share
    monkeypatch.setattr(Ledger, "_buy", bad_buy)
    with pytest.raises(ReconciliationError, match="positions"):
        S.run(SC["S1"])


def test_engine_with_different_cash_than_ledger_fails_at_first_close(monkeypatch):
    from india_algo.execution.nautilus import driver as drv
    real = drv.Money
    monkeypatch.setattr(drv, "Money", lambda amt, cur: real(amt * 0.5, cur))   # engine starts with half the cash
    with pytest.raises(ReconciliationError, match="gross cash"):
        S.run(SC["S1"])


def test_driver_raises_on_order_denied_and_rejected():
    from types import SimpleNamespace

    from india_algo.execution.nautilus.driver import DailyDriver
    drv = DailyDriver(strategy=None, ledger=Ledger(1.0, S.scenario_cost_model()), limits=S.scenario_limits(),
                      cost_model=S.scenario_cost_model(), assumptions=S.zero_slip(), bars={}, instruments={},
                      sessions=[], adv_lookup=lambda s, d: None)
    ev = SimpleNamespace(client_order_id="O-1", reason="NOTIONAL_EXCEEDS_FREE_BALANCE")
    with pytest.raises(ExecutionInvariantError, match="DENIED"):
        drv.on_order_denied(ev)
    with pytest.raises(ExecutionInvariantError, match="REJECTED"):
        drv.on_order_rejected(ev)


def test_nautilus_denies_rather_than_reduces_an_over_cash_order():
    """Platform behaviour we rely on for the no-leverage guarantee (documented, pinned 1.231.0)."""
    import pandas as pd
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.config import LoggingConfig
    from nautilus_trader.model.currencies import INR
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.model.enums import AccountType, OmsType, OrderSide
    from nautilus_trader.model.objects import Money, Price, Quantity
    from nautilus_trader.trading.strategy import Strategy

    from india_algo.execution.nautilus.data import OPEN_TIME, ist_ns, make_instrument
    from india_algo.execution.nautilus.driver import VENUE, ZeroFeeModel

    class Greedy(Strategy):
        def __init__(self, inst):
            super().__init__()
            self.i, self.sent, self.denied, self.filled = inst, False, [], []

        def on_start(self):
            self.subscribe_quote_ticks(self.i.id)

        def on_quote_tick(self, t):
            if not self.sent:
                self.sent = True
                self.submit_order(self.order_factory.market(self.i.id, OrderSide.BUY, Quantity.from_int(2000)))

        def on_order_denied(self, ev):
            self.denied.append(str(ev.reason))

        def on_order_filled(self, ev):
            self.filled.append(int(ev.last_qty))

    inst = make_instrument("G", 0.05)
    eng = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    eng.add_venue(venue=VENUE, oms_type=OmsType.NETTING, account_type=AccountType.CASH, base_currency=INR,
                  starting_balances=[Money(100_000, INR)], fee_model=ZeroFeeModel(), bar_execution=True)
    eng.add_instrument(inst)
    t = ist_ns(pd.Timestamp("2024-01-03"), OPEN_TIME)
    q = Quantity.from_int(10**6)
    eng.add_data([QuoteTick(inst.id, Price(100, 2), Price(100, 2), q, q, t, t)])    # 2000 x 100 = 200k > 100k cash
    s = Greedy(inst)
    eng.add_strategy(s)
    eng.run()
    eng.dispose()
    assert s.filled == [] and s.denied and "NOTIONAL_EXCEEDS_FREE_BALANCE" in s.denied[0]
