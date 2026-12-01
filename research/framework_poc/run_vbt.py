import numpy as np, pandas as pd, math, copy
import vectorbt as vbt
from vectorbt.portfolio.enums import StopExitPrice, StopEntryPrice
from scenarios import *
from run_common import compare

def run(sc, truncate=None, trailing="none"):
    syms = list(sc.bars)
    idx = DATES if truncate is None else DATES[:truncate]
    px = {f: pd.DataFrame({s: sc.bars[s][f].reindex(idx) for s in syms}) for f in ("open", "high", "low", "close")}
    entries = pd.DataFrame(False, index=idx, columns=syms)
    for i, ss in sc.signals.items():
        if i < len(idx):
            for s in ss: entries.loc[idx[i], s] = True
    atr = pd.Series(sc.atr)
    # orders land on T+1 (shift), filled at that bar's OPEN
    ent = entries.shift(1, fill_value=False)
    qty = np.floor(sc.cash * RISK / (STOP_K * atr[syms].values))
    size = pd.DataFrame(np.tile(qty, (len(idx), 1)), index=idx, columns=syms)
    # signal-bar close used for cash-cap in oracle rule; vbt allow_partial clips to cash at fill price instead
    sl = pd.DataFrame(np.nan, index=idx, columns=syms)
    for s in syms:
        sl[s] = np.where(ent[s], STOP_K * atr[s] / px["open"][s], np.nan)
    fees = pd.DataFrame(np.where(ent, 0.001 + 0.00015, 0.001), index=idx, columns=syms) if sc.costs else 0.0
    kw = dict(open=px["open"], high=px["high"], low=px["low"], price=px["open"], size=size, size_type="amount",
              sl_stop=sl, stop_entry_price=StopEntryPrice.FillPrice, stop_exit_price=StopExitPrice.StopMarket,
              fees=fees, fixed_fees=20.0 if sc.costs else 0.0, init_cash=sc.cash, cash_sharing=True, group_by=True,
              allow_partial=True, accumulate=False, ffill_val_price=True)
    if trailing == "tsl":
        kw["sl_trail"] = True
        kw["sl_stop"] = sl.copy().where(ent, np.nan) * (TRAIL_M / STOP_K)
    pf = vbt.Portfolio.from_signals(px["close"], ent, False, **kw)
    return pf

def trades_of(pf, sc):
    rec = pf.trades.records_readable if hasattr(pf.trades, "records_readable") else pf.trades.readable
    out = []
    for _, r in rec.iterrows():
        sym = r["Column"] if "Column" in rec else r.iloc[1]
        ei = list(DATES).index(pd.Timestamp(r["Entry Timestamp"])); xi = None if str(r["Status"]) == "Open" else list(DATES).index(pd.Timestamp(r["Exit Timestamp"]))
        out.append([sym, ei, float(r["Avg Entry Price"]), int(r["Size"]), xi, None if xi is None else float(r["Avg Exit Price"])])
    return out

if __name__ == "__main__":
    S = scenarios()
    for k, sc in S.items():
        try:
            pf = run(sc)
            tr = trades_of(pf, sc)
            eq = pf.value()
            iss = compare(sc, tr, eq)
            print(f"{k:4s} {'PASS' if not iss else 'DIFF'} trades={[(t[0],t[1],round(t[2],2),t[3],t[4],None if t[5] is None else round(t[5],2)) for t in tr]}")
            for i in iss: print("       -", i)
        except Exception as e:
            import traceback; print(k, "ERROR", type(e).__name__, e); traceback.print_exc(limit=3)
