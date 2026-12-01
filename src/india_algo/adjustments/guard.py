"""Corporate-action guard: no holding through demergers/delistings, using ONLY what was announced by `day`.

Look-ahead control: an action is visible on day D only if announce_date <= D. When announce_date is missing the action is
assumed announced `assumed_notice_days` before its ex_date (and counted in `assumed_notice_count` for disclosure).
"""

from __future__ import annotations

from datetime import timedelta

import pandas as pd

from india_algo.adjustments.actions import ActionKind, CorporateAction

GUARDED = (ActionKind.DEMERGER, ActionKind.DELISTING)


class CorporateActionGuard:
    def __init__(
        self,
        actions: list[CorporateAction],
        sessions: list[pd.Timestamp],
        *,
        guard_sessions: int = 2,
        entry_block_sessions: int = 5,
        assumed_notice_days: int = 7,
    ) -> None:
        self._acts: dict[str, list[tuple[pd.Timestamp, pd.Timestamp, CorporateAction]]] = {}
        self.assumed_notice_count = 0
        for a in actions:
            if a.kind not in GUARDED:
                continue
            ex = pd.Timestamp(a.ex_date)
            if a.announce_date is None:
                ann = ex - timedelta(days=assumed_notice_days)
                self.assumed_notice_count += 1
            else:
                ann = pd.Timestamp(a.announce_date)
            self._acts.setdefault(a.symbol, []).append((ann, ex, a))
        self._sessions = sorted(sessions)
        self._idx = {d: i for i, d in enumerate(self._sessions)}
        self.guard_sessions, self.entry_block_sessions = guard_sessions, entry_block_sessions

    def _ahead(self, day: pd.Timestamp, n: int) -> pd.Timestamp:
        i = self._idx.get(day)
        if i is None:
            return day + timedelta(days=n)
        return self._sessions[min(i + n, len(self._sessions) - 1)] if i + n < len(self._sessions) else pd.Timestamp.max

    def _visible(self, symbol: str, day: pd.Timestamp):
        return [(ann, ex, a) for ann, ex, a in self._acts.get(symbol, []) if ann <= day and ex > day]

    def blocks_entry(self, symbol: str, day: pd.Timestamp) -> str | None:
        horizon = self._ahead(day, self.entry_block_sessions)
        for _ann, ex, a in self._visible(symbol, day):
            if ex <= horizon:
                return f"{a.kind.value} announced, effective {ex.date()}"
        return None

    def must_exit(self, symbol: str, day: pd.Timestamp) -> str | None:
        horizon = self._ahead(day, self.guard_sessions)
        for _ann, ex, a in self._visible(symbol, day):
            if ex <= horizon:
                return f"CORPORATE_ACTION_{a.kind.value}"
        return None
