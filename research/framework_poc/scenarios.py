"""Shared PoC scenarios: synthetic OHLCV (labelled SYNTHETIC, never market data) + hand-computed expectations.

Common rule set every framework adapter must implement (the SPEC):
  * signal known at close of day T (given explicitly in `signals`, rank order = list order)
  * qty = min(floor(equity_T * risk / (stop_k * ATR)), floor(cash_remaining_T / close_T))   [equity at close T]
  * market BUY filled at OPEN of next session with data (T+1)
  * stop = fill - stop_k*ATR, active from the fill session onward (resting stop order)
  * after each close: stop = max(stop, highest_close_since_entry - trail_m*ATR), active next session
  * gap through stop => fill at OPEN (not stop price); otherwise fill at stop price
Charges (when costs=True): brokerage 20/order + STT 0.1% on BOTH sides + stamp 0.015% on BUY only.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import numpy as np
import pandas as pd

DATES = pd.bdate_range("2024-01-01", periods=12)   # d0..d11  (Mon 2024-01-01 .. Tue 2024-01-16)
RISK, STOP_K, TRAIL_M = 0.005, 2.0, 3.0


def d(i):
    return DATES[i]


def mk(rows, drop=()):
    """rows: list of (o,h,l,c) for d0.. ; drop: indices to omit (missing candle)."""
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=DATES[: len(rows)])
    df["volume"] = 1_000_000
    df = df.drop(index=[DATES[i] for i in drop])
    df.index.name = "date"
    return df


def flat(n, px=100.0):
    return [(px, px + 1, px - 1, px)] * n


@dataclass
class Scenario:
    name: str
    desc: str
    bars: dict
    atr: dict
    signals: dict            # day index -> list of symbols (rank order)
    cash: float = 1_000_000.0
    costs: bool = False
    expected_trades: list = field(default_factory=list)   # (sym, entry_idx, entry_px, qty, exit_idx|None, exit_px|None)
    note: str = ""


def charges(qty, px, side):
    c = 20.0 + qty * px * 0.001
    if side == "buy":
        c += qty * px * 0.00015
    return c


def scenarios():
    S = {}
    # --- S1: signal close d2 (close 100), fill must be OPEN d3 (101), qty 1250 from risk, trailing stop exit d7 at 100
    A = flat(2) + [(100, 101, 99, 100)]                       # d0,d1 flat; d2 close 100 (signal)
    A += [(101, 102, 100, 102),   # d3 entry @101; stop 97; low 100>97. hc=102 -> trail 96 -> stop stays 97
          (102, 104, 101, 104),   # d4 hc=104 -> trail 98 -> stop 98
          (104, 106, 103, 106),   # d5 hc=106 -> trail 100 -> stop 100
          (106, 107, 105, 106),   # d6 stop 100
          (105, 105.5, 99, 100.5),# d7 low 99<=100, open 105>100 -> exit at stop 100
          (100.5, 101, 100, 100.5), (100.5, 101, 100, 100.5), (100.5, 101, 100, 100.5), (100.5, 101, 100, 100.5)]
    S["S1"] = Scenario("S1 close-T signal/open-T+1 fill, risk sizing, trailing stop", "", {"A": mk(A)}, {"A": 2.0},
                       {2: ["A"]}, expected_trades=[("A", 3, 101.0, 1250, 7, 100.0)])
    S["S7"] = Scenario("S7 transaction costs entry+exit", "", {"A": mk(A)}, {"A": 2.0}, {2: ["A"]}, costs=True,
                       expected_trades=[("A", 3, 101.0, 1250, 7, 100.0)])
    # --- S2: three signals, ample cash
    flat3 = lambda: mk(flat(2) + [(100, 101, 99, 100)] + [(100, 101, 99, 100)] * 9)
    S["S2"] = Scenario("S2 simultaneous signals, ample cash", "", {k: flat3() for k in "ABC"}, {k: 2.0 for k in "ABC"},
                       {2: ["A", "B", "C"]},
                       expected_trades=[("A", 3, 100.0, 1250, None, None), ("B", 3, 100.0, 1250, None, None),
                                        ("C", 3, 100.0, 1250, None, None)])
    # --- S3: cash 100k, ATR .4 -> risk qty 625 (62.5k each). rank A>B>C: A 625, B 375 (cash-limited), C none
    tight = lambda: mk([(100, 100.5, 99.5, 100)] * 12)     # lows stay above the 0.4*2 stop (99.2)
    S["S3"] = Scenario("S3 insufficient cash, rank priority", "", {k: tight() for k in "ABC"}, {k: 0.4 for k in "ABC"},
                       {2: ["A", "B", "C"]}, cash=100_000.0,
                       expected_trades=[("A", 3, 100.0, 625, None, None), ("B", 3, 100.0, 375, None, None)])
    # --- S5: gap-down through stop: fill d3 @100, stop 96, d5 opens 90 -> exit at 90
    G = flat(2) + [(100, 101, 99, 100), (100, 101, 99, 100), (99, 100, 98, 99), (90, 91, 88, 89)] + [(89, 90, 88, 89)] * 6
    S["S5"] = Scenario("S5 stop after overnight gap", "", {"A": mk(G)}, {"A": 2.0}, {2: ["A"]},
                       expected_trades=[("A", 3, 100.0, 1250, 5, 90.0)])
    # --- S8: missing candle for B on d5; B stop (96) hit d6 (open 97>96, low 95) -> exit 96 on d6
    B = flat(2) + [(100, 101, 99, 100), (100, 101, 99, 100), (99, 100, 98, 99), (99, 100, 98, 99),
                   (97, 98, 95, 96.5)] + [(96.5, 97, 96, 96.5)] * 5
    S["S8"] = Scenario("S8 missing candle (B has no d5 bar)", "", {"A": mk(G[:3] + [(100, 101, 99, 100)] * 9), "B": mk(B, drop=[5])},
                       {"A": 2.0, "B": 2.0}, {2: ["A", "B"]},
                       expected_trades=[("A", 3, 100.0, 1250, None, None), ("B", 3, 100.0, 1250, 6, 96.0)],
                       note="B must not crash portfolio; B stale-marked on d5; stop evaluated d6")
    # --- S8b: signal for B on d4 but B has no d5 bar -> our rule: order cancelled (no fill d5; not d6)
    B2 = flat(2) + [(100, 101, 99, 100)] * 10
    S["S8b"] = Scenario("S8b signal then next session has no candle", "", {"A": mk(flat(12)), "B": mk(B2, drop=[5])},
                        {"A": 2.0, "B": 2.0}, {4: ["B"]}, expected_trades=[],
                        note="OUR rule: day order expires when stock has no bar next session (no fill on d6)")
    # --- S11: entry-day low pierces stop (fill d3 @100, stop 96, d3 low 95) -> exit SAME day at 96
    H = flat(2) + [(100, 101, 99, 100), (100, 101, 95, 97)] + [(97, 98, 96, 97)] * 8
    S["S11"] = Scenario("S11 stop pierced on entry day", "", {"A": mk(H)}, {"A": 2.0}, {2: ["A"]},
                        expected_trades=[("A", 3, 100.0, 1250, 3, 96.0)])
    return S


def oracle_equity(sc: Scenario):
    """Expected daily equity at each close using EXPECTED fills (independent of any framework)."""
    cash = sc.cash
    qty = {}
    idx = list(DATES)
    eq = {}
    fills = []
    for t in sc.expected_trades:
        sym, ei, epx, q, xi, xpx = t
        fills.append((ei, "buy", sym, epx, q))
        if xi is not None:
            fills.append((xi, "sell", sym, xpx, q))
    for i, dt in enumerate(idx):
        for (fi, side, sym, px, q) in sorted(f for f in fills if f[0] == i):
            cost = charges(q, px, side) if sc.costs else 0.0
            if side == "buy":
                cash -= q * px + cost
                qty[sym] = qty.get(sym, 0) + q
            else:
                cash += q * px - cost
                qty[sym] -= q
        mtm = 0.0
        for sym, q in qty.items():
            bars = sc.bars[sym]
            hist = bars.loc[:dt, "close"]
            if len(hist):
                mtm += q * hist.iloc[-1]     # stale mark if bar missing
        eq[dt] = cash + mtm
    return pd.Series(eq)
