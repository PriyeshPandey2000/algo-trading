"""Framework-agnostic strategy contract.

A strategy answers four questions, using ONLY information available at the close of day T:
  1. candidates(T)           which stocks signal an entry (ranked best-first)?
  2. exit_reason(T, pos)     should an open position be closed at the next open?
  3. initial_stop(fill, atr) where does the protective stop start (set after the fill)?
  4. next_stop(T, pos, ...)  how does the stop move at the close (never down)?

Nothing here knows about Nautilus, orders or cash. Execution happens at the NEXT session's open
(entries / signal exits) or intraday via the resting stop; that is the execution layer's job.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import pandas as pd


@dataclass(frozen=True)
class Candidate:
    symbol: str
    score: float          # higher = better; used for ranking only
    atr: float            # ATR at the signal close (defines stop distance)
    ref_close: float      # signal-day close (sizing reference; actual fill is next open)


@dataclass(frozen=True)
class PositionView:
    symbol: str
    qty: int
    entry_price: float
    entry_day: pd.Timestamp
    stop: float
    initial_stop: float
    highest_close: float
    bars_held: int        # completed sessions since entry, including the entry session
    atr_at_entry: float


class Strategy(Protocol):
    name: str

    def candidates(self, day: pd.Timestamp) -> list[Candidate]: ...

    def exit_reason(self, day: pd.Timestamp, pos: PositionView) -> str | None: ...

    def initial_stop(self, fill_price: float, atr: float) -> float: ...

    def next_stop(self, day: pd.Timestamp, pos: PositionView, close: float) -> float: ...

    def atr_on(self, symbol: str, day: pd.Timestamp) -> float | None: ...
