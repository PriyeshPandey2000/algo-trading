"""Daily OHLCV -> Nautilus data, and the session timestamp convention.

Per stock-session we emit exactly TWO events:
  09:15:00 IST  QuoteTick  bid/ask around the session OPEN        (the only price visible at the open)
  15:30:00 IST  Bar (1-DAY) full OHLCV                           (matched by Nautilus bar logic)
and the driver schedules a decision alert at 15:30:00.001 IST (strictly after every bar of the day).

Why this shape (proved by tests/execution):
  * Submitting from on_bar(T) fills at close T  -> look-ahead. We never do that.
  * Decisions are taken at the alert (after the close), orders are submitted on the NEXT
    session's open quote, so the fill can only use the open of T+1.
  * The day's high/low are processed only at 15:30, i.e. AFTER the open fill, so a stop created by
    an entry fill can see that day's low but nothing earlier than the fill.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd
from nautilus_trader.model.currencies import INR
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import Equity
from nautilus_trader.model.objects import Price, Quantity

from india_algo.execution.nautilus.assumptions import ExecutionAssumptions
from india_algo.timeutil import IST

OPEN_TIME = (9, 15, 0, 0)
CLOSE_TIME = (15, 30, 0, 0)
ALERT_TIME = (15, 30, 0, 1_000_000)     # +1 ms after the close (ns resolution below)
# Nautilus stops advancing its clock at data exhaustion, so the LAST session's close alert would never
# fire. One inert sentinel quote a minute after the final close keeps the clock running; the driver
# ignores it (it can neither fill nor trigger anything: bid=ask=that stock's last close).
SENTINEL_TIME = (15, 31, 0, 0)
VENUE_NAME = "XNSE"
PRICE_PRECISION = 2
_BIG = Quantity.from_int(1_000_000)


def ist_ns(day: pd.Timestamp, t: tuple[int, int, int, int]) -> int:
    hh, mm, ss, ns = t
    ts = pd.Timestamp(day.date(), tz=IST) + pd.Timedelta(hours=hh, minutes=mm, seconds=ss)
    return int(ts.tz_convert("UTC").value) + ns


def day_from_ns(ns: int) -> pd.Timestamp:
    """IST session date (naive, midnight) of a UTC nanosecond timestamp."""
    return pd.Timestamp(ns, tz="UTC").tz_convert(IST).normalize().tz_localize(None)


def round_tick(price: float, tick: float) -> float:
    return round(round(price / tick) * tick, PRICE_PRECISION)


def ceil_tick(price: float, tick: float) -> float:
    return round(math.ceil(round(price / tick, 9)) * tick, PRICE_PRECISION)


def make_instrument(symbol: str, tick: float) -> Equity:
    raw = symbol.split(":", 1)[-1]                  # 'NSE:SBIN-EQ' -> 'SBIN-EQ'
    return Equity(
        instrument_id=InstrumentId.from_str(f"{raw}.{VENUE_NAME}"),
        raw_symbol=Symbol(raw), currency=INR, price_precision=PRICE_PRECISION,
        price_increment=Price(tick, PRICE_PRECISION), lot_size=Quantity.from_int(1),
        ts_event=0, ts_init=0,
    )


def symbol_key(instrument_id: InstrumentId) -> str:
    """Instrument id -> our symbol key (raw symbol; adapter maps back)."""
    return instrument_id.symbol.value


def bar_type_for(instrument: Equity) -> BarType:
    return BarType.from_str(f"{instrument.id}-1-DAY-LAST-EXTERNAL")


@dataclass(frozen=True)
class SessionEvent:
    ts: int
    kind: str          # 'QUOTE' | 'BAR'
    symbol: str
    day: pd.Timestamp


def build_events(
    bars: dict[str, pd.DataFrame], instruments: dict[str, Equity], a: ExecutionAssumptions
) -> tuple[list, list[SessionEvent]]:
    """Nautilus data objects (sorted by ts_init) plus a plain-python description for tests."""
    h = a.open_half_spread_bps / 1e4
    data: list = []
    meta: list[SessionEvent] = []
    for sym, df in bars.items():
        inst = instruments[sym]
        bt = bar_type_for(inst)
        for day, r in df.iterrows():
            t_open, t_close = ist_ns(day, OPEN_TIME), ist_ns(day, CLOSE_TIME)
            bid = round_tick(r["open"] * (1 - h), a.tick_size)
            ask = round_tick(r["open"] * (1 + h), a.tick_size)
            data.append(QuoteTick(inst.id, Price(bid, PRICE_PRECISION), Price(ask, PRICE_PRECISION),
                                  _BIG, _BIG, t_open, t_open))
            data.append(Bar(bt, Price(r["open"], PRICE_PRECISION), Price(r["high"], PRICE_PRECISION),
                            Price(r["low"], PRICE_PRECISION), Price(r["close"], PRICE_PRECISION),
                            Quantity.from_int(int(r["volume"])), t_close, t_close))
            meta.append(SessionEvent(t_open, "QUOTE", sym, day))
            meta.append(SessionEvent(t_close, "BAR", sym, day))
    if bars:
        last_day = max(df.index.max() for df in bars.values() if len(df))
        sym0 = next(s for s, df in bars.items() if len(df))
        c = float(bars[sym0]["close"].iloc[-1])
        ts = ist_ns(last_day, SENTINEL_TIME)
        data.append(QuoteTick(instruments[sym0].id, Price(c, PRICE_PRECISION), Price(c, PRICE_PRECISION),
                              _BIG, _BIG, ts, ts))
        meta.append(SessionEvent(ts, "SENTINEL", sym0, last_day))
    data.sort(key=lambda x: (x.ts_init, 0 if isinstance(x, QuoteTick) else 1))
    meta.sort(key=lambda e: (e.ts, {"QUOTE": 0, "BAR": 1}.get(e.kind, 2), e.symbol))
    return data, meta
