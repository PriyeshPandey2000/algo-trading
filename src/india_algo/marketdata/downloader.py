"""Incremental download orchestration (broker-agnostic: depends only on HistoricalDataProvider).

Key safeguards:
* Skip a symbol if its stored snapshot was taken after the latest session's candle was final
  (avoids duplicate API requests).
* Incremental updates re-fetch an overlap window and compare it with stored data. If the
  provider's numbers for old dates changed (retroactive corporate-action adjustment), the
  stored history is archived and fully refetched. Adjusted and unadjusted prices are never
  stitched together.
* Auth and rate-limit errors abort the whole run (continuing could get the account blocked);
  per-symbol errors are recorded and the run continues.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum

import pandas as pd

from india_algo.brokers.base import (
    AuthError,
    BrokerError,
    HistoricalDataProvider,
    RateLimitError,
)
from india_algo.config import DataSettings
from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.validation import ValidationReport, validate_daily
from india_algo.timeutil import candle_final_time, latest_final_session, now_ist

log = logging.getLogger(__name__)


class Outcome(StrEnum):
    DOWNLOADED = "downloaded"
    UPDATED = "updated"
    SKIPPED_FRESH = "skipped_fresh"
    RESTATED_REFETCHED = "restated_refetched"
    NO_DATA = "no_data"
    FAILED = "failed"


@dataclass
class SymbolResult:
    symbol: str
    outcome: Outcome
    rows: int = 0
    report: ValidationReport | None = None
    error: str = ""


@dataclass
class SyncSummary:
    results: list[SymbolResult] = field(default_factory=list)
    aborted: str | None = None


def find_restatement(
    existing: pd.DataFrame, new: pd.DataFrame, tolerance: float
) -> tuple[bool, int, float]:
    """Compare overlapping dates. Returns (restated, n_overlap, max_rel_close_diff)."""
    m = existing[["date", "close"]].merge(new[["date", "close"]], on="date", suffixes=("_old", "_new"))
    if m.empty:
        return False, 0, 0.0
    rel = ((m["close_new"] - m["close_old"]).abs() / m["close_old"]).max()
    return bool(rel > tolerance), len(m), float(rel)


def _combine(existing: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    out = pd.concat([existing, new], ignore_index=True)
    return out.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)


class HistoryDownloader:
    def __init__(
        self,
        provider: HistoricalDataProvider,
        store: ParquetStore,
        cfg: DataSettings,
        *,
        now: Callable[[], datetime] = now_ist,
    ) -> None:
        self._p = provider
        self._store = store
        self._cfg = cfg
        self._now = now

    def sync(
        self,
        symbol: str,
        *,
        force: bool = False,
        years: int | None = None,
        reference_dates: pd.DatetimeIndex | None = None,
        is_index: bool = False,
    ) -> SymbolResult:
        now = self._now()
        end: date = latest_final_session(now)
        start_full = end - timedelta(days=int((years or self._cfg.history_years) * 365.25))
        existing = self._store.read(symbol)
        meta = self._store.read_meta(symbol)

        if existing is not None and meta is not None and not force:
            fetched = datetime.fromisoformat(meta.fetched_at)
            if fetched >= candle_final_time(end):
                return SymbolResult(symbol, Outcome.SKIPPED_FRESH, len(existing),
                                    self._validate(existing, symbol, reference_dates, is_index, now))

        # Backfill only if the caller now wants a longer horizon than previously requested.
        # (first_date is NOT used: recently listed stocks legitimately start late.)
        req = meta.requested_start if meta else ""
        needs_backfill = existing is not None and (
            not req or start_full < date.fromisoformat(req) - timedelta(days=10)
        )
        if existing is None or needs_backfill or force:
            fetch_start = start_full
        else:
            fetch_start = max(start_full, existing["date"].iloc[-1].date()
                              - timedelta(days=self._cfg.overlap_days))

        new = self._p.fetch_daily(symbol, fetch_start, end)
        if new.empty and existing is None:
            return SymbolResult(symbol, Outcome.NO_DATA)

        outcome = Outcome.DOWNLOADED
        merged = new
        if existing is not None:
            restated, n, rel = find_restatement(existing, new, self._cfg.restate_tolerance)
            if restated:
                log.warning(
                    "provider restated history (likely corporate-action adjustment); refetching all",
                    extra={"symbol": symbol, "overlap_rows": n, "max_rel_diff": round(rel, 4)},
                )
                self._store.archive(symbol, "restated")
                if fetch_start != start_full:
                    new = self._p.fetch_daily(symbol, start_full, end)
                merged, outcome = new, Outcome.RESTATED_REFETCHED
            else:
                merged = existing if new.empty else _combine(existing, new)
                outcome = Outcome.DOWNLOADED if force else Outcome.UPDATED
        if merged.empty:
            return SymbolResult(symbol, Outcome.NO_DATA)

        report = self._validate(merged, symbol, reference_dates, is_index, now)
        notes = "validation: " + (",".join(sorted(report.codes())) or "clean")
        requested = min(start_full, date.fromisoformat(req)) if req and not force else start_full
        self._store.write(symbol, merged, now, notes=notes, requested_start=requested.isoformat())
        log.info("stored", extra={"symbol": symbol, "outcome": outcome.value, "rows": len(merged)})
        return SymbolResult(symbol, outcome, len(merged), report)

    def _validate(self, df, symbol, reference_dates, is_index, now) -> ValidationReport:
        return validate_daily(
            df, symbol, reference_dates=reference_dates, is_index=is_index,
            jump_down=self._cfg.jump_flag_down, jump_up=self._cfg.jump_flag_up,
            max_missing_ratio=self._cfg.max_missing_ratio,
            expected_last=pd.Timestamp(latest_final_session(now)),
        )

    def sync_all(
        self, benchmark: str, symbols: list[str], *, force: bool = False, years: int | None = None
    ) -> SyncSummary:
        """Sync benchmark first (its dates form the reference calendar), then each symbol."""
        summary = SyncSummary()
        ref: pd.DatetimeIndex | None = None
        order = [(benchmark, True), *[(s, False) for s in symbols if s != benchmark]]
        for sym, is_index in order:
            try:
                res = self.sync(sym, force=force, years=years, reference_dates=ref, is_index=is_index)
            except (AuthError, RateLimitError) as e:
                summary.aborted = f"{type(e).__name__} on {sym}: {e}"
                log.error("aborting run", extra={"symbol": sym, "reason": summary.aborted})
                return summary
            except BrokerError as e:
                log.error("symbol failed", extra={"symbol": sym, "err": str(e)})
                res = SymbolResult(sym, Outcome.FAILED, error=f"{type(e).__name__}: {e}")
            summary.results.append(res)
            if is_index and res.outcome is not Outcome.FAILED:
                bdf = self._store.read(sym)
                if bdf is not None:
                    ref = pd.DatetimeIndex(bdf["date"])
        return summary
