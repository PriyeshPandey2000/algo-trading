"""CRITICAL INVARIANT: execution timing of the open-quote + daily-bar adapter, proven on the pinned
NautilusTrader 1.231.0. Do not weaken these tests; if a Nautilus bump breaks one, results are unsafe."""

from __future__ import annotations

import copy

import pytest
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import INR
from nautilus_trader.model.data import Bar
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

from execution import scenarios as S
from india_algo.execution.nautilus.data import (
    ALERT_TIME,
    CLOSE_TIME,
    OPEN_TIME,
    bar_type_for,
    build_events,
    day_from_ns,
    ist_ns,
    make_instrument,
)
from india_algo.execution.nautilus.driver import VENUE, ZeroFeeModel

SC = S.build()


def ev(er, kind, **match):
    return [e for e in er.events if e["kind"] == kind and all(e.get(k) == v for k, v in match.items())]


# ---- 1. a signal at close T can never fill at close T ----------------------------------
def test_signal_at_close_T_fills_at_open_T_plus_1():
    er = S.run(SC["S1"])
    entry = [f for f in er.ledger.fills if f["kind"] == "ENTRY"][0]
    assert entry["day"] == S.DATES[3] and entry["price"] == 101.0      # open d3, NOT close d2 (=100)
    assert entry["ts_ns"] == ist_ns(S.DATES[3], OPEN_TIME)
    t = er.ledger.trades[0]
    assert t["signal_day"] == S.DATES[2] and t["entry_day"] > t["signal_day"]


def test_no_entry_fill_ever_coincides_with_a_bar_close():
    for name in ("S1", "S2", "S3", "S8"):
        er = S.run(SC[name])
        close_ts = {m.ts for m in er.meta if m.kind == "BAR"}
        for f in er.ledger.fills:
            if f["kind"] == "ENTRY":
                assert f["ts_ns"] not in close_ts, name
                assert day_from_ns(f["ts_ns"]) > min(S.DATES[2], day_from_ns(f["ts_ns"]))


class _NaiveBarStrategy(Strategy):
    """The trap: submit a market order from the daily bar's own close event."""

    def __init__(self, inst):
        super().__init__()
        self.i, self.fills, self.sent = inst, [], False

    def on_start(self):
        self.subscribe_bars(bar_type_for(self.i))

    def on_bar(self, bar: Bar):
        if not self.sent:
            self.sent = True
            self.submit_order(self.order_factory.market(self.i.id, OrderSide.BUY, Quantity.from_int(10)))

    def on_order_filled(self, e):
        self.fills.append((e.last_px.as_double(), e.ts_event))


def test_canary_naive_bar_submission_WOULD_fill_at_the_signal_close():
    """Documents WHY the adapter exists: raw Nautilus fills a bar-close-submitted market order at that
    same close. If this canary ever fails, Nautilus semantics changed and the adapter must be re-proven."""
    inst = make_instrument("N", 0.05)
    eng = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    eng.add_venue(venue=VENUE, oms_type=OmsType.NETTING, account_type=AccountType.CASH, base_currency=INR,
                  starting_balances=[Money(1_000_000, INR)], fee_model=ZeroFeeModel(), bar_execution=True)
    eng.add_instrument(inst)
    d0, d1 = S.DATES[0], S.DATES[1]
    bt = bar_type_for(inst)
    q = Quantity.from_int(1_000_000)
    eng.add_data([
        Bar(bt, Price(99, 2), Price(101, 2), Price(98, 2), Price(100, 2), q, ist_ns(d0, CLOSE_TIME), ist_ns(d0, CLOSE_TIME)),
        Bar(bt, Price(105, 2), Price(106, 2), Price(104, 2), Price(105, 2), q, ist_ns(d1, CLOSE_TIME), ist_ns(d1, CLOSE_TIME)),
    ])
    st = _NaiveBarStrategy(inst)
    eng.add_strategy(st)
    eng.run()
    eng.dispose()
    px, ts = st.fills[0]
    assert px == 100.0 and ts == ist_ns(d0, CLOSE_TIME)      # filled AT the close that produced the signal


# ---- 2. entry fills at the open and uses nothing later in T+1 --------------------------
def _entry(er):
    f = [f for f in er.ledger.fills if f["kind"] == "ENTRY"][0]
    return (f["day"], f["ts_ns"], f["price"], f["qty"])


def test_entry_is_invariant_to_later_information_in_the_entry_session():
    base = _entry(S.run(SC["S1"]))
    sc = copy.deepcopy(SC["S1"])
    d3 = S.DATES[3]
    df = sc.bars["A"]
    df.loc[d3, "high"] = 160.0            # rewrite what happens AFTER the open on entry day
    df.loc[d3, "close"] = 150.0
    df.loc[d3, "low"] = 100.0
    assert _entry(S.run(sc)) == base


def test_entry_is_invariant_to_all_future_sessions():
    base = _entry(S.run(SC["S1"]))
    sc = copy.deepcopy(SC["S1"])
    df = sc.bars["A"]
    df.iloc[4:, :4] = df.iloc[4:, :4] * 0.3            # destroy every later session
    assert _entry(S.run(sc)) == base


def test_truncation_invariance_of_fills_and_equity():
    sc = SC["S1"]
    full = S.run(sc)
    cut = {"A": sc.bars["A"].iloc[:6]}
    part = S.run(sc, bars=cut)
    f_full = [(f["day"], f["side"], f["price"], f["qty"]) for f in full.ledger.fills if f["day"] <= S.DATES[5]]
    f_part = [(f["day"], f["side"], f["price"], f["qty"]) for f in part.ledger.fills]
    assert f_full == f_part
    e_full = [r["equity"] for r in full.ledger.equity_rows][:6]
    e_part = [r["equity"] for r in part.ledger.equity_rows]
    assert e_full == pytest.approx(e_part)


# ---- 3. stops: next-day opening gap ----------------------------------------------------
def test_existing_stop_triggers_on_next_days_opening_gap():
    er = S.run(SC["S5"])
    exit_fill = [f for f in er.ledger.fills if f["side"] == "SELL"][0]
    assert exit_fill["day"] == S.DATES[5]
    assert exit_fill["price"] == 90.0                      # the OPEN, not the 96 stop
    assert exit_fill["ts_ns"] == ist_ns(S.DATES[5], OPEN_TIME)   # triggered by the open quote, not by the bar
    assert er.ledger.trades[0]["initial_stop"] == 96.0


def test_gap_exit_uses_open_bid_with_spread():
    er = S.run(SC["S5"], assumptions=S.zero_slip(open_half_spread_bps=5.0))
    exit_fill = [f for f in er.ledger.fills if f["side"] == "SELL"][0]
    assert exit_fill["price"] == 89.95                      # 90*(1-5bps)=89.955 -> nearest 0.05


# ---- 4. newly entered position can hit its stop the same day ----------------------------
def test_entry_day_stop_scenario_and_event_ordering():
    er = S.run(SC["S11"])
    t = er.ledger.trades[0]
    assert t["entry_day"] == t["exit_day"] == S.DATES[3] and t["exit_price_engine"] == 96.0
    d = S.DATES[3]
    open_ts, close_ts = ist_ns(d, OPEN_TIME), ist_ns(d, CLOSE_TIME)
    quote = ev(er, "QUOTE", symbol="A")
    quote_d3 = [e for e in quote if e["ns"] == open_ts][0]
    entry_fill = ev(er, "FILL", symbol="A", order_kind="ENTRY")[0]
    stop_submit = ev(er, "STOP_SUBMIT", symbol="A")[0]
    stop_fill = ev(er, "FILL", symbol="A", order_kind="EXIT_STOP")[0]
    # strict causal chain: open quote < entry fill <= stop submission < stop fill <= bar close
    assert quote_d3["ns"] <= entry_fill["ns"] <= stop_submit["ns"] < stop_fill["ns"] <= close_ts
    assert entry_fill["ns"] == open_ts and stop_fill["ns"] == close_ts   # stop found by the bar, after the open


def test_entry_day_stop_never_uses_range_before_the_entry():
    """The day's low (95) is below the stop (96) but the stop exists only after the fill at the open;
    sessions BEFORE the entry (d2 low 99) cannot trigger anything, and the exit is the SAME session."""
    er = S.run(SC["S11"])
    sell = [f for f in er.ledger.fills if f["side"] == "SELL"][0]
    buy = [f for f in er.ledger.fills if f["side"] == "BUY"][0]
    assert sell["ts_ns"] > buy["ts_ns"]
    # no sell happened on the signal day or earlier
    assert all(f["day"] >= S.DATES[3] for f in er.ledger.fills)


def test_entry_day_low_above_stop_does_not_exit():
    er = S.run(SC["S1"])                      # d3 low 100 > stop 97
    t = er.ledger.trades[0]
    assert t["exit_day"] == S.DATES[7] and t["bars_held"] >= 4


# ---- 5. no duplicate fills --------------------------------------------------------------
@pytest.mark.parametrize("name", list(SC))
def test_no_duplicate_fills(name):
    er = S.run(SC[name])
    ids = [f["trade_id"] for f in er.ledger.fills]
    assert len(ids) == len(set(ids))
    per_symbol = {}
    for f in er.ledger.fills:
        per_symbol.setdefault(f["symbol"], []).append(f["side"])
    for sym, sides in per_symbol.items():
        assert sides.count("BUY") <= 1 and sides.count("SELL") <= 1, (name, sym, sides)
    assert len(er.ledger.fills) == len(er.ledger.trades) * 2 + len(er.ledger.positions)


def test_exit_signal_and_gap_stop_at_same_open_gives_one_sell():
    er = S.run(SC["S12"])
    sells = [f for f in er.ledger.fills if f["side"] == "SELL"]
    assert len(sells) == 1 and sells[0]["price"] == 90.0
    events = set(er.decisions["event"])
    assert "EXIT_PLANNED" in events


# ---- 6. timestamps -----------------------------------------------------------------------
def test_event_and_init_timestamps_are_ordered_for_every_session():
    sc = SC["S8"]
    syms = {s: make_instrument(s, 0.05) for s in sc.bars}
    data, meta = build_events(sc.bars, syms, S.zero_slip())
    for obj in data:
        assert obj.ts_event <= obj.ts_init
    sessions = sorted(set().union(*[set(d.index) for d in sc.bars.values()]))
    for sym, df in sc.bars.items():
        days = list(df.index)
        for i, d in enumerate(days):
            q = [m.ts for m in meta if m.symbol == sym and m.day == d and m.kind == "QUOTE"][0]
            b = [m.ts for m in meta if m.symbol == sym and m.day == d and m.kind == "BAR"][0]
            alert = ist_ns(d, ALERT_TIME)
            assert q == ist_ns(d, OPEN_TIME) < b == ist_ns(d, CLOSE_TIME) < alert
            if i + 1 < len(days):
                nq = [m.ts for m in meta if m.symbol == sym and m.day == days[i + 1] and m.kind == "QUOTE"][0]
                assert alert < nq
    # data list sorted by ts_init, quotes before bars at equal time
    ts = [o.ts_init for o in data]
    assert ts == sorted(ts)
    assert [m.ts for m in meta] == sorted(m.ts for m in meta)
    assert day_from_ns(ist_ns(sessions[0], OPEN_TIME)) == sessions[0]


def test_engine_event_stream_is_time_ordered_and_alert_follows_all_bars():
    er = S.run(SC["S2"])
    ns = [e["ns"] for e in er.events]
    assert ns == sorted(ns)
    for d in S.DATES:
        bars = [e["ns"] for e in er.events if e["kind"] == "BAR" and day_from_ns(e["ns"]) == d]
        alert = [e["ns"] for e in er.events if e["kind"] == "ALERT" and e["day"] == d]
        assert alert and all(b < alert[0] for b in bars)


# ---- 7. determinism ----------------------------------------------------------------------
@pytest.mark.parametrize("name", ["S1", "S3", "S8", "S12"])
def test_repeated_runs_are_deterministic(name):
    def digest(er):
        fills = [(f["symbol"], f["side"], f["qty"], f["price"], f["day"], f["ts_ns"], f["kind"]) for f in er.ledger.fills]
        eq = [(r["date"], round(r["equity"], 6), round(r["cash"], 6)) for r in er.ledger.equity_rows]
        return fills, eq, er.decisions
    (f1, e1, d1), (f2, e2, d2) = digest(S.run(SC[name])), digest(S.run(SC[name]))
    assert f1 == f2 and e1 == e2
    assert d1.equals(d2)                                   # NaN-aware equality
