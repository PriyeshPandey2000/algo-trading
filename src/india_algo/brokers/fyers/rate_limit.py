"""Client-side rate limiter (per-second, per-minute, per-day) for FYERS Data APIs.

FYERS Standard plan: 5/s, 50/min, 5000/day; Prime: 10/s, 500/min, 500000/day
(https://fyers.in/api-docs/v3/getting-started/plans-and-limits/). Exceeding the per-minute
limit more than 3 times in a day blocks the user for the rest of the day, so we run at a
configurable fraction (default 80%) of the published limits.

The daily counter is persisted so separate script runs share one budget.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from india_algo.brokers.base import DailyBudgetExhaustedError
from india_algo.timeutil import IST

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateLimits:
    per_second: int
    per_minute: int
    per_day: int

    def scaled(self, safety: float) -> RateLimits:
        f = lambda n: max(1, math.floor(n * safety))  # noqa: E731
        return RateLimits(f(self.per_second), f(self.per_minute), f(self.per_day))


DATA_API_LIMITS = {
    "standard": RateLimits(5, 50, 5_000),
    "prime": RateLimits(10, 500, 500_000),
}


class RateLimiter:
    def __init__(
        self,
        limits: RateLimits,
        *,
        usage_file: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        today: Callable[[], str] = lambda: datetime.now(IST).date().isoformat(),
    ) -> None:
        self.limits = limits
        self._clock = clock
        self._sleep = sleep
        self._today = today
        self._usage_file = usage_file
        self._lock = threading.Lock()
        self._sec: deque[float] = deque()
        self._min: deque[float] = deque()
        self._day = self._today()
        self._day_count = self._load_day_count()

    # -- persistence -------------------------------------------------------------------
    def _load_day_count(self) -> int:
        if not self._usage_file or not self._usage_file.exists():
            return 0
        try:
            d = json.loads(self._usage_file.read_text())
            return int(d["count"]) if d.get("date") == self._day else 0
        except (ValueError, KeyError, OSError):
            log.warning("rate-limit usage file unreadable; assuming 0 used today")
            return 0

    def _save_day_count(self) -> None:
        if not self._usage_file:
            return
        self._usage_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._usage_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"date": self._day, "count": self._day_count}))
        tmp.replace(self._usage_file)

    @property
    def used_today(self) -> int:
        return self._day_count

    # -- core ---------------------------------------------------------------------------
    def acquire(self) -> None:
        """Block until a request may be sent. Raises if the daily budget is exhausted."""
        while True:
            with self._lock:
                today = self._today()
                if today != self._day:
                    self._day, self._day_count = today, 0
                if self._day_count >= self.limits.per_day:
                    raise DailyBudgetExhaustedError(
                        f"daily request budget {self.limits.per_day} exhausted"
                    )
                now = self._clock()
                while self._sec and now - self._sec[0] >= 1.0:
                    self._sec.popleft()
                while self._min and now - self._min[0] >= 60.0:
                    self._min.popleft()
                wait = 0.0
                if len(self._sec) >= self.limits.per_second:
                    wait = max(wait, 1.0 - (now - self._sec[0]))
                if len(self._min) >= self.limits.per_minute:
                    wait = max(wait, 60.0 - (now - self._min[0]))
                if wait <= 0:
                    self._sec.append(now)
                    self._min.append(now)
                    self._day_count += 1
                    self._save_day_count()
                    return
            self._sleep(wait + 0.001)
