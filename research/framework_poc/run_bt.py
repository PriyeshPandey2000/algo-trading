import backtrader as bt, pandas as pd, math, sys
from scenarios import *
from run_common import compare

class IndiaComm(bt.CommInfoBase):
    params = (("stocklike", True), ("commtype", bt.CommInfoBase.COMM_FIXED),)
    def _getcommission(self, size, price, pseudoexec):
        v = abs(size) * price
        c = 20 + v * 0.001
        if size > 0: c += v * 0.00015
        return c

class Strat(bt.Strategy):
    params = dict(sc=None)
    def __init__(self):
        self.sc = self.p.sc
        self.pos = {}       # sym -> dict(stop_order, stop, hc, atr, qty)
        self.trades, self.equity, self.pending = [], {}, {}
        self.master = self.datas[0]
    def log_trade(self, sym, side, o):
        dt = bt.num2date(o.executed.dt).date()
        idx = list(DATES.date).index(dt)
        if side == "buy": self.trades.append([sym, idx, o.executed.price, int(o.executed.size), None, None])
        else:
            for t in self.trades:
                if t[0] == sym and t[4] is None: t[4], t[5] = idx, o.executed.price
    def notify_order(self, o):
        sym = o.data._name
        if o.status == o.Completed:
            if o.isbuy():
                self.log_trade(sym, "buy", o)
                st = self.pos[sym]; st["qty"] = int(o.executed.size)
                st["stop"] = o.executed.price - STOP_K * st["atr"]
                st["hc"] = o.executed.price
                st["stop_order"] = self.sell(data=o.data, size=st["qty"], exectype=bt.Order.Stop, price=st["stop"])
            else:
                self.log_trade(sym, "sell", o); self.pos.pop(sym, None)
        elif o.status in (o.Margin, o.Rejected, o.Canceled) and o.isbuy():
            self.pos.pop(sym, None); self.trades_rej = getattr(self, "trades_rej", []) + [(sym, o.getstatusname())]
    def next(self):
        mdt = self.master.datetime.date(0)
        today_idx = list(DATES.date).index(mdt)
        # 0) day-order expiry emulation: pending entry on a feed with no bar this session -> cancel
        if getattr(self.sc, "expire_day_orders", False):
            for sym, st in list(self.pos.items()):
                d = self.getdatabyname(sym)
                if st.get("buy_order") is not None and "stop_order" not in st and d.datetime.date(0) != mdt:
                    self.cancel(st["buy_order"]); st["buy_order"] = None
        # 1) trailing update at close T (only feeds that actually have a bar today)
        for d in self.datas:
            sym = d._name; st = self.pos.get(sym)
            if not st or "stop_order" not in st or st["stop_order"] is None: continue
            if d.datetime.date(0) != mdt: continue          # stale feed: no bar today
            st["hc"] = max(st["hc"], d.close[0])
            new = max(st["stop"], st["hc"] - TRAIL_M * st["atr"])
            if new > st["stop"] + 1e-12:
                self.cancel(st["stop_order"]); st["stop"] = new
                st["stop_order"] = self.sell(data=d, size=st["qty"], exectype=bt.Order.Stop, price=new)
        # 2) equity at close T
        eq = self.broker.getvalue(); self.equity[pd.Timestamp(mdt)] = eq
        # 3) signals
        cash_left = self.broker.getcash() - sum(p.get("reserved", 0) for p in self.pos.values())
        for sym in self.sc.signals.get(today_idx, []):
            d = self.getdatabyname(sym)
            if sym in self.pos or d.datetime.date(0) != mdt: continue
            atr = self.sc.atr[sym]; close = d.close[0]
            q = min(math.floor(eq * RISK / (STOP_K * atr)), math.floor(cash_left / close))
            if q <= 0: continue
            self.pos[sym] = {"atr": atr, "reserved": q * close}
            cash_left -= q * close
            valid = None
            if getattr(self.sc, "expire_day_orders", False):
                nxt = [x for x in DATES if x > pd.Timestamp(mdt)]
                valid = nxt[0].to_pydatetime().replace(hour=23, minute=59) if nxt else None
            self.pos[sym]["buy_order"] = self.buy(data=d, size=q)

def run(sc, truncate=None):
    cer = bt.Cerebro(stdstats=False)
    cer.broker.setcash(sc.cash)
    if sc.costs: cer.broker.addcommissioninfo(IndiaComm())
    for sym, df in sc.bars.items():
        df = df if truncate is None else df.iloc[:truncate]
        cer.adddata(bt.feeds.PandasData(dataname=df, openinterest=-1), name=sym)
    cer.addstrategy(Strat, sc=sc)
    res = cer.run()[0]
    cash_chg = cer.broker.getvalue()
    return res.trades, pd.Series(res.equity), res

def lookahead(sc_name="S1"):
    S = scenarios(); sc = S[sc_name]
    full, eqf, _ = run(sc)
    tr, eqt, _ = run(sc, truncate=6)                 # data ends d5; position still open
    same_entry = full[0][:4] == tr[0][:4]
    same_eq = (eqf.iloc[:6] - eqt.iloc[:6]).abs().max() < 1e-9
    # mutate the FUTURE (d6+) wildly; everything up to d5 must be identical
    import copy
    sc2 = copy.deepcopy(sc); df = sc2.bars["A"]; df.iloc[6:, :4] = df.iloc[6:, :4] * 0.5
    tr2, eq2, _ = run(sc2)
    same_mut = tr2[0][:4] == full[0][:4] and (eq2.iloc[:6] - eqf.iloc[:6]).abs().max() < 1e-9
    print("LOOKAHEAD truncation: entry same =", same_entry, "| equity same =", bool(same_eq), "| future-mutation invariant =", bool(same_mut))

if __name__ == "__main__":
    S0 = scenarios(); S0["S8b"].expire_day_orders = True
    S = S0
    lookahead()
    for k, sc in S.items():
        try:
            tr, eq, res = run(sc)
            iss = compare(sc, [t for t in tr], eq)
            print(f"{k:4s} {'PASS' if not iss else 'DIFF'} trades={[(t[0],t[1],round(t[2],2),t[3],t[4],None if t[5] is None else round(t[5],2)) for t in tr]} {getattr(res,'trades_rej','')}")
            for i in iss: print("       -", i)
        except Exception as e:
            import traceback; print(k, "ERROR", type(e).__name__, e); traceback.print_exc(limit=3)
