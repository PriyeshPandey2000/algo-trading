import time, math, numpy as np, pandas as pd, resource
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import INR
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import Equity
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy
N, D = 100, 1250
rng = np.random.default_rng(1)
dates = pd.bdate_range("2021-12-01", periods=D)
V = Venue("XNSE")
def ts(dt, hh, mm): return int((pd.Timestamp(dt) + pd.Timedelta(hours=hh, minutes=mm) - pd.Timedelta(hours=5, minutes=30)).tz_localize("UTC").value)
t0 = time.time()
insts, data = {}, []
for i in range(N):
    s = f"S{i:03d}"; inst = Equity(InstrumentId.from_str(f"{s}.XNSE"), Symbol(s), INR, 2, Price.from_str("0.01"), Quantity.from_int(1), ts_event=0, ts_init=0); insts[s] = inst
    c = 100 * np.cumprod(1 + rng.normal(0.0003, 0.015, D)); o = np.r_[100, c[:-1]] * (1 + rng.normal(0, 0.004, D))
    h = np.maximum(o, c) * 1.005; l = np.minimum(o, c) * 0.995
    bt = BarType.from_str(f"{s}.XNSE-1-DAY-LAST-EXTERNAL"); q = Quantity.from_int(1_000_000)
    for k, d in enumerate(dates):
        data.append(QuoteTick(inst.id, Price(o[k], 2), Price(o[k], 2), q, q, ts(d, 9, 15), ts(d, 9, 15)))
        data.append(Bar(bt, Price(o[k], 2), Price(h[k], 2), Price(l[k], 2), Price(c[k], 2), q, ts(d, 15, 30), ts(d, 15, 30)))
data.sort(key=lambda x: x.ts_init)
t_build = time.time() - t0
class S(Strategy):
    def __init__(self): super().__init__(); self.n = 0; self.pend = {}; self.pos = {}
    def on_start(self):
        for s, i in insts.items():
            self.subscribe_bars(BarType.from_str(f"{s}.XNSE-1-DAY-LAST-EXTERNAL")); self.subscribe_quote_ticks(i.id)
    def on_bar(self, bar):
        self.n += 1; s = bar.bar_type.instrument_id.symbol.value
        if s not in self.pos and s not in self.pend and rng.random() < 0.002: self.pend[s] = 100
        if s in self.pos and rng.random() < 0.05: self.submit_order(self.order_factory.market(bar.bar_type.instrument_id, OrderSide.SELL, Quantity.from_int(self.pos.pop(s))))
    def on_quote_tick(self, t):
        s = t.instrument_id.symbol.value
        if s in self.pend:
            q = self.pend.pop(s); self.pos[s] = q; self.submit_order(self.order_factory.market(t.instrument_id, OrderSide.BUY, Quantity.from_int(q)))
eng = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
eng.add_venue(venue=V, oms_type=OmsType.NETTING, account_type=AccountType.CASH, base_currency=INR, starting_balances=[Money(10_000_000, INR)], bar_execution=True, reject_stop_orders=False)
for i in insts.values(): eng.add_instrument(i)
eng.add_data(data); st = S(); eng.add_strategy(st)
t1 = time.time(); eng.run(); t_run = time.time() - t1
print(f"NAUTILUS  {N} symbols x {D} days: data build {t_build:.1f}s | engine.run {t_run:.1f}s | bar callbacks {st.n} | peak RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1e6:.2f} GB")
