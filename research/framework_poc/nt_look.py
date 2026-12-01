import copy, run_nt
from scenarios import *
sc = scenarios()["S1"]
full, sf = run_nt.run(sc, "hybrid")
tr, st = run_nt.run(sc, "hybrid", truncate=6)
print("truncation: same entry =", full[0][:4] == tr[0][:4], "| no exit yet in truncated =", tr[0][4] is None)
sc2 = copy.deepcopy(sc); df = sc2.bars["A"]; df.iloc[6:, :4] = df.iloc[6:, :4] * 0.5
tr2, s2 = run_nt.run(sc2, "hybrid")
print("future-mutation invariant: entry same =", tr2[0][:4] == full[0][:4])
# own accounting equity vs oracle (framework portfolio lags one bar inside on_bar)
import pandas as pd
cash = {d: c for d, (c, e) in sf.eqh.items()}
print("framework cash by day (S1):", {d.strftime('%m-%d'): round(v) for d, v in list(cash.items())[2:9]})
