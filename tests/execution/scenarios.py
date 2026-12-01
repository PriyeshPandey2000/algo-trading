"""Permanent execution scenario suite (SYNTHETIC OHLCV; hand-computed expectations; not market data).

Rules every run must obey (the SPEC):
  signal known at close T -> order submitted at the NEXT session's open -> fill at that open (+spread)
  stop = fill - 2*ATR resting from the fill; after each close stop = max(stop, highest close - 3*ATR)
  a stop is hit if the session low <= stop: fill at the stop (+slippage) unless the open gapped through,
  in which case fill at the open (bid).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from india_algo.costs import ChargeStatus, CostModel, CostSchedule
from india_algo.costs.schedule import ChargePeriod, Component
from india_algo.execution.nautilus import ExecutionAssumptions, run_nautilus_backtest
from india_algo.risk import RiskLimits
from india_algo.strategies import ScriptedStrategy

DATES = pd.bdate_range("2024-01-01", periods=12)     # d0..d11 (Mon 2024-01-01 ..)
RISK, STOP_K, TRAIL_M = 0.005, 2.0, 3.0


def mk(rows, drop=()):
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=DATES[: len(rows)])
    df["volume"] = 1_000_000
    df = df.drop(index=[DATES[i] for i in drop])
    df.index.name = "date"
    return df


def flat(n, px=100.0):
    return [(px, px + 1, px - 1, px)] * n


def tight(n=12):
    return [(100, 100.5, 99.5, 100)] * n


def scenario_cost_model() -> CostModel:
    """Simple, transparent schedule so oracles are hand-checkable:
    Rs20/order flat + STT 0.1% on BOTH sides + stamp 0.015% on BUY (same for intraday)."""
    def comp(values):
        return Component(description="scenario", periods=[ChargePeriod(
            values=values, status=ChargeStatus.VERIFIED_BROKER, source="test", retrieved=DATES[0].date())])
    sch = CostSchedule(name="scenario", components={
        "brokerage": comp({"flat_per_order": 20.0, "delivery_pct": 1.0, "intraday_pct": 1.0}),
        "stt": comp({"delivery_buy": 0.001, "delivery_sell": 0.001, "intraday_buy": 0.001, "intraday_sell": 0.001}),
        "exchange_txn": comp({"rate": 0.0}), "ipft": comp({"per_crore": 0.0}), "sebi": comp({"per_crore": 0.0}),
        "stamp": comp({"delivery_buy": 0.00015, "intraday_buy": 0.00015}),
        "gst": comp({"rate": 0.0}), "dp": comp({"flat_per_scrip": 0.0, "gst_applies": 0.0}),
        "clearing": comp({"rate": 0.0}),
    })
    return CostModel(sch)


def scenario_limits(**kw) -> RiskLimits:
    base = dict(risk_per_trade=RISK, max_positions=10, max_exposure_pct=1.0, max_position_pct=1.0,
                cash_buffer_pct=0.0, gap_buffer_pct=0.0, max_adv_participation=None)
    base.update(kw)
    return RiskLimits(**base)


def zero_slip(**kw) -> ExecutionAssumptions:
    base = dict(open_half_spread_bps=0.0, stop_slippage_bps=0.0, tick_size=0.05)
    base.update(kw)
    return ExecutionAssumptions(**base)


@dataclass
class Scenario:
    name: str
    bars: dict
    atr: dict
    signals: dict                      # day index -> symbols in rank order
    cash: float = 1_000_000.0
    exits: dict = field(default_factory=dict)      # (symbol, day idx) -> reason
    # expected: (symbol, entry_idx, entry_px, qty, exit_idx|None, exit_px|None)
    expected: list = field(default_factory=list)


def build() -> dict[str, Scenario]:
    S: dict[str, Scenario] = {}
    A = flat(2) + [(100, 101, 99, 100)]
    A += [(101, 102, 100, 102), (102, 104, 101, 104), (104, 106, 103, 106), (106, 107, 105, 106),
          (105, 105.5, 99, 100.5), (100.5, 101, 100, 100.5), (100.5, 101, 100, 100.5),
          (100.5, 101, 100, 100.5), (100.5, 101, 100, 100.5)]
    S["S1"] = Scenario("signal close d2 -> fill open d3; trailing stop exit d7", {"A": mk(A)}, {"A": 2.0},
                       {2: ["A"]}, expected=[("A", 3, 101.0, 1250, 7, 100.0)])
    flat3 = lambda: mk(flat(2) + [(100, 101, 99, 100)] * 10)  # noqa: E731
    S["S2"] = Scenario("three simultaneous signals, ample cash", {k: flat3() for k in "ABC"},
                       {k: 2.0 for k in "ABC"}, {2: ["A", "B", "C"]},
                       expected=[("A", 3, 100.0, 1250, None, None), ("B", 3, 100.0, 1250, None, None),
                                 ("C", 3, 100.0, 1250, None, None)])
    S["S3"] = Scenario("insufficient cash: rank priority and cash-limited quantity",
                       {k: mk(tight()) for k in "ABC"}, {k: 0.4 for k in "ABC"}, {2: ["A", "B", "C"]},
                       cash=100_000.0)       # expectations derived in the test from the documented formula
    G = flat(2) + [(100, 101, 99, 100), (100, 101, 99, 100), (99, 100, 98, 99), (90, 91, 88, 89)] + [(89, 90, 88, 89)] * 6
    S["S5"] = Scenario("existing stop triggers on the next day's opening gap (open 90 < stop 96)", {"A": mk(G)},
                       {"A": 2.0}, {2: ["A"]}, expected=[("A", 3, 100.0, 1250, 5, 90.0)])
    B = flat(2) + [(100, 101, 99, 100), (100, 101, 99, 100), (99, 100, 98, 99), (99, 100, 98, 99),
                   (97, 98, 95, 96.5)] + [(96.5, 97, 96, 96.5)] * 5
    S["S8"] = Scenario("missing candle: B has no d5 bar, stop hit d6",
                       {"A": mk(flat(2) + [(100, 101, 99, 100)] * 10), "B": mk(B, drop=[5])},
                       {"A": 2.0, "B": 2.0}, {2: ["A", "B"]},
                       expected=[("A", 3, 100.0, 1250, None, None), ("B", 3, 100.0, 1250, 6, 96.0)])
    S["S8b"] = Scenario("signal on d4 but B has no d5 bar: order must expire, never fill on d6",
                        {"A": mk(flat(12)), "B": mk(flat(2) + [(100, 101, 99, 100)] * 10, drop=[5])},
                        {"A": 2.0, "B": 2.0}, {4: ["B"]}, expected=[])
    H = flat(2) + [(100, 101, 99, 100), (100, 101, 95, 97)] + [(97, 98, 96, 97)] * 8
    S["S11"] = Scenario("new position pierces its stop on the entry day (open 100, stop 96, low 95)",
                        {"A": mk(H)}, {"A": 2.0}, {2: ["A"]}, expected=[("A", 3, 100.0, 1250, 3, 96.0)])
    # exit signal planned on d4 close (executes d5 open) while d5 also gaps through the stop
    X = flat(2) + [(100, 101, 99, 100), (100, 101, 99, 100), (99, 100, 98, 99), (90, 91, 88, 89)] + [(89, 90, 88, 89)] * 6
    S["S12"] = Scenario("exit signal AND gap-through-stop at the same open: exactly one sell",
                        {"A": mk(X)}, {"A": 2.0}, {2: ["A"]}, exits={("A", 4): "TEST_EXIT"},
                        expected=[("A", 3, 100.0, 1250, 5, 90.0)])
    return S


def run(sc: Scenario, *, assumptions: ExecutionAssumptions | None = None, limits: RiskLimits | None = None,
        cost: CostModel | None = None, bars: dict | None = None, sessions=None, **kw):
    bars = bars if bars is not None else sc.bars
    sessions = sessions if sessions is not None else sorted(set().union(*[set(d.index) for d in bars.values()]))
    strat = ScriptedStrategy(
        {DATES[i]: s for i, s in sc.signals.items()}, sc.atr, {s: d["close"] for s, d in bars.items()},
        stop_mult=STOP_K, trail_mult=TRAIL_M,
        exits={(s, DATES[i]): r for (s, i), r in sc.exits.items()})
    return run_nautilus_backtest(
        strategy=strat, bars=bars, sessions=list(sessions), limits=limits or scenario_limits(),
        cost_model=cost or scenario_cost_model(), assumptions=assumptions or zero_slip(),
        initial_cash=sc.cash, **kw)


def trades_view(er) -> list[tuple]:
    """(symbol, entry_idx, entry_px, qty, exit_idx, exit_px) for closed + open positions."""
    out = {}
    idx = {d: i for i, d in enumerate(DATES)}
    for f in er.ledger.fills:
        i = idx[f["day"]]
        if f["side"] == "BUY":
            out[f["symbol"]] = [f["symbol"], i, f["price"], f["qty"], None, None]
        else:
            out[f["symbol"]][4], out[f["symbol"]][5] = i, f["price"]
    return [tuple(v) for v in out.values()]


def oracle_equity(sc: Scenario, cost: CostModel, bars: dict | None = None) -> pd.Series:
    """Expected daily equity from the EXPECTED fills (independent of the engine)."""
    bars = bars or sc.bars
    cash, qty, eq = sc.cash, {}, {}
    for i, dt in enumerate(DATES):
        for (sym, ei, epx, q, xi, xpx) in sc.expected:
            if ei == i:
                cash -= q * epx + cost.leg(dt.date(), "BUY", q, epx, "delivery").total
                qty[sym] = qty.get(sym, 0) + q
            if xi == i:
                prod = "intraday" if ei == xi else "delivery"
                if prod == "intraday":    # scenario schedule: intraday == delivery rates, no reclass delta
                    pass
                cash += q * xpx - cost.leg(dt.date(), "SELL", q, xpx, prod).total
                qty[sym] -= q
        mtm = 0.0
        for sym, q in qty.items():
            hist = bars[sym].loc[:dt, "close"]
            mtm += q * hist.iloc[-1] if len(hist) else 0.0
        eq[dt] = cash + mtm
    return pd.Series(eq)
