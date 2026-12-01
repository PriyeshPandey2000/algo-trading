"""Deterministic scripted strategy used by the execution scenario suite and conformance tests.

Signals, ATR and exits are given explicitly so execution behaviour can be tested in isolation from
indicator maths. Stop rules mirror the momentum strategy (fixed ATR stop, close-based ATR trail).
"""

from __future__ import annotations

import pandas as pd

from india_algo.strategies.base import Candidate, PositionView


class ScriptedStrategy:
    name = "scripted"

    def __init__(
        self,
        signals: dict[pd.Timestamp, list[str]],
        atr: dict[str, float],
        closes: dict[str, pd.Series],
        *,
        stop_mult: float = 2.0,
        trail_mult: float | None = 3.0,
        exits: dict[tuple[str, pd.Timestamp], str] | None = None,
        max_hold: int | None = None,
    ) -> None:
        self.signals, self.atr, self.closes = signals, atr, closes
        self.stop_mult, self.trail_mult = stop_mult, trail_mult
        self.exits = exits or {}
        self.max_hold = max_hold

    def candidates(self, day: pd.Timestamp) -> list[Candidate]:
        out = []
        n = len(self.signals.get(day, []))
        for rank, sym in enumerate(self.signals.get(day, [])):
            if day in self.closes[sym].index:
                out.append(Candidate(sym, float(n - rank), self.atr[sym], float(self.closes[sym].at[day])))
        return out

    def atr_on(self, symbol: str, day: pd.Timestamp) -> float | None:
        return self.atr.get(symbol)

    def exit_reason(self, day: pd.Timestamp, pos: PositionView) -> str | None:
        if (pos.symbol, day) in self.exits:
            return self.exits[(pos.symbol, day)]
        if self.max_hold is not None and pos.bars_held >= self.max_hold:
            return "TIME"
        return None

    def initial_stop(self, fill_price: float, atr: float) -> float:
        return fill_price - self.stop_mult * atr

    def next_stop(self, day: pd.Timestamp, pos: PositionView, close: float) -> float:
        if self.trail_mult is None:
            return pos.stop
        hc = max(pos.highest_close, close)
        return max(pos.stop, hc - self.trail_mult * self.atr[pos.symbol])
