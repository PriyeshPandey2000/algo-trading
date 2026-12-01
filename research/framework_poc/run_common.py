import sys, json
import pandas as pd
from scenarios import *

def norm(trades):
    out=[]
    for t in sorted(trades, key=lambda x:(x[1], x[0])):
        out.append(tuple(t))
    return out

def compare(sc, got_trades, got_equity, got_charges=None, tol=1e-6):
    """Return list of human-readable discrepancies vs oracle."""
    issues=[]
    exp = {(t[0]): t for t in sc.expected_trades}
    got = {t[0]: t for t in got_trades}
    for sym in sorted(set(exp)|set(got)):
        e, g = exp.get(sym), got.get(sym)
        if e is None: issues.append(f"UNEXPECTED trade {g}"); continue
        if g is None: issues.append(f"MISSING trade {e}"); continue
        for name, a, b in (("entry_idx", e[1], g[1]), ("entry_px", e[2], g[2]), ("qty", e[3], g[3]), ("exit_idx", e[4], g[4]), ("exit_px", e[5], g[5])):
            if a is None and b is None: continue
            if a is None or b is None or (isinstance(a,(int,float)) and abs(a-b)>1e-6) or (not isinstance(a,(int,float)) and a!=b):
                issues.append(f"{sym}.{name}: expected {a} got {b}")
    if got_equity is not None:
        oe = oracle_equity(sc)
        ge = got_equity.reindex(oe.index)
        diff = (ge - oe).abs()
        if diff.isna().any(): issues.append(f"equity missing days: {list(diff[diff.isna()].index.strftime('%m-%d'))[:5]}")
        elif diff.max() > 0.5: 
            i = diff.idxmax(); issues.append(f"equity max diff {diff.max():.2f} on {i:%m-%d} (exp {oe[i]:.2f} got {ge[i]:.2f})")
    return issues
