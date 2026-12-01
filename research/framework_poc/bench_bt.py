import time, math, numpy as np, pandas as pd, resource, backtrader as bt
N, D = 100, 1250
rng = np.random.default_rng(1); dates = pd.bdate_range("2021-12-01", periods=D)
class S(bt.Strategy):
    def __init__(self): self.pos = {}; self.n = 0
    def next(self):
        for d in self.datas:
            self.n += 1
            s = d._name
            if s not in self.pos and rng.random() < 0.002: self.buy(data=d, size=100); self.pos[s] = 1
            elif s in self.pos and rng.random() < 0.05: self.sell(data=d, size=100); self.pos.pop(s)
cer = bt.Cerebro(stdstats=False); cer.broker.setcash(10_000_000)
t0 = time.time()
for i in range(N):
    c = 100 * np.cumprod(1 + rng.normal(0.0003, 0.015, D)); o = np.r_[100, c[:-1]] * (1 + rng.normal(0, 0.004, D))
    df = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.005, "low": np.minimum(o, c) * 0.995, "close": c, "volume": 1e6}, index=dates)
    cer.adddata(bt.feeds.PandasData(dataname=df, openinterest=-1), name=f"S{i:03d}")
cer.addstrategy(S); t1 = time.time(); r = cer.run()[0]; 
print(f"BACKTRADER {N} symbols x {D} days: build {t1-t0:.1f}s | cerebro.run {time.time()-t1:.1f}s | callbacks {r.n} | peak RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1e6:.2f} GB")
