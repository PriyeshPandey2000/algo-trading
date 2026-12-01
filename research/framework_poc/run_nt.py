import math, sys, warnings
import pandas as pd
from decimal import Decimal
from scenarios import *
from run_common import compare

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.backtest.models import FeeModel
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import INR
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import Equity
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

VENUE = Venue("XNSE")
SLIP = 0.0   # fractional half-spread applied to the open quote (bid=open*(1-SLIP), ask=open*(1+SLIP))
IST_OFFSET = pd.Timedelta(hours=5, minutes=30)

class IndiaFee(FeeModel):
    def get_commission(self, order, fill_qty, fill_px, instrument):
        v = float(fill_qty) * float(fill_px)
        c = 20 + v * 0.001
        if order.side == OrderSide.BUY: c += v * 0.00015
        return Money(round(c, 2), INR)

def ts(dt, hh, mm):   # IST wall time -> ns UTC
    return int((pd.Timestamp(dt) + pd.Timedelta(hours=hh, minutes=mm) - IST_OFFSET).tz_localize("UTC").value)

def make_instrument(sym):
    return Equity(InstrumentId.from_str(f"{sym}.XNSE"), Symbol(sym), INR, 2, Price.from_str("0.01"),
                  Quantity.from_int(1), ts_event=0, ts_init=0)

def build_data(sc, instruments, mode, truncate=None):
    data = []
    for sym, df in sc.bars.items():
        df = df if truncate is None else df.iloc[:truncate]
        inst = instruments[sym]; bt = BarType.from_str(f"{sym}.XNSE-1-DAY-LAST-EXTERNAL")
        for dt, r in df.iterrows():
            data.append(Bar(bt, Price(r.open, 2), Price(r.high, 2), Price(r.low, 2), Price(r.close, 2),
                            Quantity.from_int(int(r.volume)), ts(dt, 15, 30), ts(dt, 15, 30)))
            if mode in ("ticks", "hybrid"):     # ticks: O,L,H,C quotes; hybrid: only the open quote
                seq = ((9, 15, r.open), (11, 0, r.low), (13, 0, r.high), (15, 29, r.close)) if mode == "ticks" else ((9, 15, r.open),)
                for (hh, mm, px) in seq:
                    q = Quantity.from_int(1_000_000)
                    data.append(QuoteTick(inst.id, Price(px*(1-SLIP), 2), Price(px*(1+SLIP), 2), q, q, ts(dt, hh, mm), ts(dt, hh, mm)))
    return sorted(data, key=lambda x: x.ts_init)   # stable: ticks before the 15:30 bar

class Strat(Strategy):
    def __init__(self, sc, instruments, mode):
        super().__init__()
        self.sc, self.inst, self.mode = sc, instruments, mode
        self.ps, self.pending_entry, self.fl, self.eqh = {}, {}, [], {}
        self.master_dates = sorted(set().union(*[set(df.index) for df in sc.bars.values()]))
    def on_start(self):
        for sym, inst in self.inst.items():
            self.subscribe_bars(BarType.from_str(f"{sym}.XNSE-1-DAY-LAST-EXTERNAL"))
            if self.mode in ("ticks", "hybrid"): self.subscribe_quote_ticks(inst.id)
    def _date(self, ns): return (pd.Timestamp(ns, tz="UTC") + IST_OFFSET).normalize().tz_localize(None)
    def _equity(self):
        acct = self.portfolio.account(VENUE)
        cash = float(acct.balance_total(INR).as_double())
        exp = sum(float(self.portfolio.net_exposure(i.id, ) .as_double()) if self.portfolio.net_exposure(i.id) is not None else 0.0
                  for i in self.inst.values())
        return cash, exp
    def on_bar(self, bar):
        sym = bar.bar_type.instrument_id.symbol.value
        dt = self._date(bar.ts_event)
        # trailing update at close T
        st = self.ps.get(sym)
        if st and st.get("stop_order") is not None and st.get("filled"):
            st["hc"] = max(st["hc"], bar.close.as_double())
            new = max(st["stop"], st["hc"] - TRAIL_M * st["atr"])
            if new > st["stop"] + 1e-12:
                st["stop"] = new
                self.modify_order(st["stop_order"], trigger_price=Price(new, 2))
        if sym != self.sc_master(): return          # act once per session, on master symbol's bar
        cash, exp = self._equity()
        self.eqh[dt] = (cash, exp)
        idx = list(DATES).index(dt)
        cash_left = cash - sum(p["reserved"] for p in self.pending_entry.values())
        for s in self.sc.signals.get(idx, []):
            if s in self.ps: continue
            c = self.sc.bars[s].loc[dt, "close"] if dt in self.sc.bars[s].index else None
            if c is None: continue
            atr = self.sc.atr[s]
            q = min(math.floor(cash * RISK / (STOP_K * atr)), math.floor(cash_left / c))
            if q <= 0: continue
            cash_left -= q * c
            self.ps[s] = {"atr": atr, "qty": q}
            self.pending_entry[s] = {"qty": q, "reserved": q * c, "signal_date": dt}
            if self.mode == "bar":      # naive: submit right now on the close event
                self._submit_buy(s, q)
    def sc_master(self): return list(self.sc.bars)[0]
    def _submit_buy(self, s, q):
        o = self.order_factory.market(self.inst[s].id, OrderSide.BUY, Quantity.from_int(q))
        self.submit_order(o)
    def on_quote_tick(self, tick):
        sym = tick.instrument_id.symbol.value
        pe = self.pending_entry.get(sym)
        if pe is None: return
        dt = self._date(tick.ts_event)
        nxt = [d for d in self.master_dates if d > pe["signal_date"]][0]
        del self.pending_entry[sym]
        if dt != nxt:                    # our rule: day order expires if stock has no bar next session
            self.ps.pop(sym, None); return
        self._submit_buy(sym, pe["qty"])
    def on_order_denied(self, ev):
        self.denied = getattr(self, "denied", []) + [(ev.instrument_id.symbol.value, str(ev.reason))]
    def on_order_rejected(self, ev):
        self.denied = getattr(self, "denied", []) + [(ev.instrument_id.symbol.value, "REJ " + str(ev.reason))]
    def on_order_filled(self, ev):
        sym = ev.instrument_id.symbol.value
        self.fl.append((sym, self._date(ev.ts_event), ev.order_side.name, float(ev.last_px), int(ev.last_qty), float(ev.commission.as_double())))
        st = self.ps.get(sym)
        if ev.order_side == OrderSide.BUY and st is not None and not st.get("filled"):
            st.update(filled=True, stop=float(ev.last_px) - STOP_K * st["atr"], hc=float(ev.last_px))
            o = self.order_factory.stop_market(ev.instrument_id, OrderSide.SELL, Quantity.from_int(st["qty"]),
                                               trigger_price=Price(st["stop"], 2), time_in_force=TimeInForce.GTC)
            st["stop_order"] = o; self.submit_order(o)
        elif ev.order_side == OrderSide.SELL:
            self.ps.pop(sym, None)

def run(sc, mode="ticks", truncate=None, verbose=False):
    eng = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    eng.add_venue(venue=VENUE, oms_type=OmsType.NETTING, account_type=AccountType.CASH, base_currency=INR,
                  starting_balances=[Money(sc.cash, INR)], fee_model=IndiaFee() if sc.costs else None,
                  bar_execution=(mode in ("bar", "hybrid")), reject_stop_orders=False)
    inst = {s: make_instrument(s) for s in sc.bars}
    for i in inst.values(): eng.add_instrument(i)
    eng.add_data(build_data(sc, inst, mode, truncate))
    strat = Strat(sc, inst, mode); eng.add_strategy(strat)
    eng.run()
    fills = strat.fl
    trades = {}
    for sym, dt, side, px, q, comm in fills:
        i = list(DATES).index(dt)
        if side == "BUY": trades[sym] = [sym, i, px, q, None, None]
        else: trades[sym][4], trades[sym][5] = i, px
    eng.dispose()
    return list(trades.values()), strat

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "ticks"
    S = scenarios()
    for k, sc in S.items():
        try:
            tr, st = run(sc, mode)
            eq = pd.Series({d: c + e for d, (c, e) in st.eqh.items()})
            iss = compare(sc, tr, None)
            print(f"{k:4s} {'PASS' if not iss else 'DIFF'} trades={[(t[0],t[1],t[2],t[3],t[4],t[5]) for t in tr]}")
            for i in iss: print("       -", i)
            if k in ("S1", "S7"): print("       equity (cash, net_exposure):", [(d.strftime('%m-%d'), round(c), round(e)) for d,(c,e) in list(st.eqh.items())[2:9]])
            if getattr(st, "denied", None): print("       DENIED/REJECTED:", st.denied)
            if k == "S7": print("       commissions:", [round(f[5], 4) for f in st.fl])
        except Exception as e:
            import traceback; print(k, "ERROR", type(e).__name__, e); traceback.print_exc(limit=4)
