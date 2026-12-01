"""Conservative demerger EVENT POLICY for the first swing-trading backtests.

Why: a demerger changes the parent's price basis but no verified market-price adjustment factor exists. The published tax
cost-allocation fraction is NOT one, and a market-implied ex-date factor would absorb unrelated market movement. So the
price history is left raw and the event is handled by exclusion instead of by adjustment:

  1. known effective dates: every DEMERGER action in the feed (complete or not: none is price-adjusted under this policy)
  2. entries are blocked from `entry_block_before_sessions` before the event until the post-event warm-up is over
  3. no position is held through the event (the corporate-action guard forces the exit; `verify_no_position_across`
     proves it after the run)
  4. at the event the symbol's indicators are RESET (the strategy computes features per segment) and the first signal is
     allowed only after `warmup_sessions` fresh sessions (the session of the signal included)
  5. parent and child histories are never joined (the child is its own symbol from its own first session; a rename
     stitched by lineage is cut again at the event)
  6. everything excluded is reported (windows, blocked entries, forced exits)

Clean pre-event and post-event periods stay usable: only [event - before, event + warmup) is excluded, never the stock.
Look-ahead note: the pre-event entry block uses the effective date, which issuers announce weeks ahead (record-date
notices); the forced exit uses the announce-date-based guard. Events without an announce date assume
`assumed_notice_days` (disclosed in the run report).
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from india_algo.adjustments.actions import ActionKind, CorporateAction

EVENT_KINDS = (ActionKind.DEMERGER,)


@dataclass(frozen=True)
class EventWindow:
    symbol: str
    event_date: pd.Timestamp  # ex-date as published
    kind: str
    reset_date: pd.Timestamp | None  # first session on/after the event: indicators restart here
    block_from: pd.Timestamp | None  # first excluded session
    first_signal_day: pd.Timestamp | None  # first session whose close may produce a signal again (None: beyond the data)
    note: str = ""


class EventPolicy:
    def __init__(
        self,
        actions: list[CorporateAction],
        sessions: list[pd.Timestamp],
        *,
        entry_block_before_sessions: int = 5,
        warmup_sessions: int = 50,
    ) -> None:
        if warmup_sessions < 1 or entry_block_before_sessions < 1:
            # >= 1 is essential: a signal at the close of the session BEFORE the event fills at the event's open, i.e. sized
            # (ATR, stop distance) on the pre-event price basis but filled on the post-event one.
            raise ValueError("warmup_sessions and entry_block_before_sessions must both be >= 1")
        self.before, self.warmup = entry_block_before_sessions, warmup_sessions
        self._sessions = sorted(pd.Timestamp(s) for s in sessions)
        self._idx = {d: i for i, d in enumerate(self._sessions)}
        self.windows: list[EventWindow] = []
        seen: set[tuple[str, pd.Timestamp]] = set()
        for a in sorted(actions, key=lambda x: (x.symbol, x.ex_date)):
            if a.kind not in EVENT_KINDS:
                continue
            ex = pd.Timestamp(a.ex_date)
            if (a.symbol, ex) in seen:
                continue
            seen.add((a.symbol, ex))
            self.windows.append(self._window(a.symbol, ex, a.kind.value))

    # ---- construction ----------------------------------------------------------------------------------
    def _first_on_or_after(self, ex: pd.Timestamp) -> int | None:
        for i, d in enumerate(self._sessions):
            if d >= ex:
                return i
        return None

    def _window(self, symbol: str, ex: pd.Timestamp, kind: str) -> EventWindow:
        i = self._first_on_or_after(ex)
        if i is None:  # event after the last session of the data: only the pre-event block can matter
            start = max(0, len(self._sessions) - self.before) if self._sessions else 0
            return EventWindow(
                symbol, ex, kind, None, self._sessions[start] if self._sessions else None, None, "event after data end"
            )
        block_from = self._sessions[max(0, i - self.before)]
        sig = i + self.warmup - 1
        first_signal = self._sessions[sig] if sig < len(self._sessions) else None
        return EventWindow(symbol, ex, kind, self._sessions[i], block_from, first_signal)

    # ---- queries ---------------------------------------------------------------------------------------
    def reset_dates(self) -> dict[str, list[pd.Timestamp]]:
        out: dict[str, list[pd.Timestamp]] = {}
        for w in self.windows:
            if w.reset_date is not None:
                out.setdefault(w.symbol, []).append(w.reset_date)
        return out

    def blocks_entry(self, symbol: str, day: pd.Timestamp) -> str | None:
        """Reason string when a signal produced at the close of `day` must not become an entry."""
        for w in self.windows:
            if w.symbol != symbol or w.block_from is None or day < w.block_from:
                continue
            if w.first_signal_day is None or day < w.first_signal_day:
                return (
                    f"EVENT_POLICY {w.kind} {w.event_date.date()}: excluded {w.block_from.date()}..{self._last_excluded(w)}"
                )
        return None

    def _last_excluded(self, w: EventWindow) -> str:
        if w.first_signal_day is None:
            return "end of data"
        i = self._idx[w.first_signal_day]
        return self._sessions[i - 1].date().isoformat() if i > 0 else w.first_signal_day.date().isoformat()

    # ---- reporting / proof -----------------------------------------------------------------------------
    def windows_frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "symbol": w.symbol,
                    "kind": w.kind,
                    "event_date": w.event_date.date(),
                    "excluded_from": None if w.block_from is None else w.block_from.date(),
                    "reset_date": None if w.reset_date is None else w.reset_date.date(),
                    "first_signal_day": None if w.first_signal_day is None else w.first_signal_day.date(),
                    "note": w.note,
                }
                for w in self.windows
            ],
            columns=["symbol", "kind", "event_date", "excluded_from", "reset_date", "first_signal_day", "note"],
        )

    def verify_no_position_across(self, trades: pd.DataFrame, open_positions: pd.DataFrame | None = None) -> list[str]:
        """Violations: a trade whose [entry_day, exit_day] contains an event date of its symbol (or a still-open position
        that was entered before an event inside the run). Empty list = the invariant holds."""
        bad: list[str] = []
        by: dict[str, list[pd.Timestamp]] = {}
        for w in self.windows:
            by.setdefault(w.symbol, []).append(w.event_date)
        if trades is not None and len(trades):
            for r in trades.itertuples():
                for ev in by.get(r.symbol, []):
                    if pd.Timestamp(r.entry_day) < ev <= pd.Timestamp(r.exit_day):
                        held = f"{pd.Timestamp(r.entry_day).date()}..{pd.Timestamp(r.exit_day).date()}"
                        bad.append(f"{r.symbol}: held {held} across {ev.date()}")
        if open_positions is not None and len(open_positions) and self._sessions:
            last = self._sessions[-1]
            for r in open_positions.itertuples():
                for ev in by.get(r.symbol, []):
                    if pd.Timestamp(r.entry_day) < ev <= last:
                        bad.append(
                            f"{r.symbol}: open position entered {pd.Timestamp(r.entry_day).date()} spans event {ev.date()}"
                        )
        return bad
