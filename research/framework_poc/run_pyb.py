import math, pandas as pd, numpy as np
import pybroker as pb
from pybroker import Strategy, StrategyConfig, PriceType, FeeMode
from scenarios import *
from run_common import compare

def run(sc, truncate=None):
    rows = []
    for sym, df in sc.bars.items():
        d = df if truncate is None else df.iloc[:truncate]
        x = d.reset_index(); x["symbol"] = sym; rows.append(x)
    data = pd.concat(rows, ignore_index=True)[["date", "symbol", "open", "high", "low", "close", "volume"]]
    rank = {s: i for i, s in enumerate(sc.bars)}
    state = {"eq": {}, "cash_res": {}}
    def fn(ctx):
        sym = ctx.symbol; dt = pd.Timestamp(ctx.dt).normalize()
        idx = list(DATES).index(dt)
        state["eq"][dt] = float(ctx.total_equity)
        if sym in sc.signals.get(idx, []) and not ctx.long_pos():
            atr = sc.atr[sym]
            q = min(math.floor(float(ctx.total_equity) * RISK / (STOP_K * atr)), math.floor(float(ctx.cash) / float(ctx.close[-1])))
            if q <= 0: return
            ctx.buy_shares = q
            ctx.buy_fill_price = PriceType.OPEN
            ctx.score = -rank[sym]
            ctx.stop_loss = STOP_K * atr                 # points below fill
            ctx.stop_trailing = TRAIL_M * atr
    cfg = StrategyConfig(initial_cash=sc.cash, buy_delay=1, sell_delay=1, exit_on_last_bar=False,
                         fee_mode=FeeMode.ORDER_PERCENT if sc.costs else None, fee_amount=0.1 if sc.costs else 0,
                         max_long_positions=None)
    st = Strategy(data, DATES[0], DATES[-1] if truncate is None else DATES[truncate - 1], cfg)
    st.add_execution(fn, list(sc.bars))
    res = st.backtest(calc_bootstrap=False, disable_parallel=True) if "disable_parallel" in Strategy.backtest.__code__.co_varnames else st.backtest(calc_bootstrap=False)
    return res, state

def trades_of(res):
    o = res.orders
    out = {}
    for _, r in o.sort_values("date").iterrows():
        i = list(DATES).index(pd.Timestamp(r["date"]).normalize())
        if r["type"] == "buy": out[r["symbol"]] = [r["symbol"], i, float(r["fill_price"]), int(r["shares"]), None, None]
        else: out[r["symbol"]][4], out[r["symbol"]][5] = i, float(r["fill_price"])
    return list(out.values())

if __name__ == "__main__":
    for k, sc in scenarios().items():
        try:
            res, state = run(sc)
            tr = trades_of(res)
            iss = compare(sc, tr, None)
            print(f"{k:4s} {'PASS' if not iss else 'DIFF'} trades={[(t[0],t[1],round(t[2],2),t[3],t[4],None if t[5] is None else round(t[5],2)) for t in tr]}")
            for i in iss: print("       -", i)
        except Exception as e:
            import traceback; print(k, "ERROR", type(e).__name__, str(e)[:300]); traceback.print_exc(limit=2)
