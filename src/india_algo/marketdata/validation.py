"""Data-quality checks for daily candles.

No exchange-holiday calendar is bundled (we won't invent one). "Missing candle" detection
therefore uses the benchmark index's session dates as the reference calendar: if NIFTY 50
printed a daily candle on a date and a stock did not, that is a gap (or a suspension).

Corporate actions: FYERS does not document adjustment. A large one-day move is therefore
flagged POSSIBLE_UNADJUSTED_ACTION, with the implied ratio when it looks like a clean
split/bonus ratio. Flags are warnings for human review, not auto-corrections.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

import pandas as pd

from india_algo.brokers.base import DAILY_COLUMNS


class Severity(StrEnum):
    ERROR = "ERROR"
    WARNING = "WARNING"


@dataclass(frozen=True)
class Issue:
    code: str
    severity: Severity
    message: str
    dates: tuple[str, ...] = ()


@dataclass
class ValidationReport:
    symbol: str
    rows: int
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def ok(self) -> bool:
        return not self.errors

    def codes(self) -> set[str]:
        return {i.code for i in self.issues}

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            [(self.symbol, i.severity.value, i.code, i.message, ",".join(i.dates[:10]))
             for i in self.issues],
            columns=["symbol", "severity", "code", "message", "sample_dates"],
        )


# Common split/bonus ratios (new_price / old_price) to annotate suspected unadjusted actions.
_CLEAN_RATIOS = {
    0.5: "1:2 split / 1:1 bonus", 1 / 3: "1:3 split / 2:1 bonus", 0.25: "1:4 split",
    0.2: "1:5 split", 0.1: "1:10 split", 0.02: "1:50 split", 0.01: "1:100 split",
    2 / 3: "1:2 bonus", 0.75: "1:3 bonus", 0.8: "1:4 bonus",
}


def _nearest_clean_ratio(r: float, tol: float = 0.08) -> str | None:
    for k, label in _CLEAN_RATIOS.items():
        if abs(r - k) / k <= tol:
            return label
    return None


def validate_daily(
    df: pd.DataFrame,
    symbol: str,
    *,
    reference_dates: pd.DatetimeIndex | None = None,
    is_index: bool = False,
    jump_down: float = 0.30,
    jump_up: float = 0.50,
    max_missing_ratio: float = 0.02,
    expected_last: pd.Timestamp | None = None,
) -> ValidationReport:
    rep = ValidationReport(symbol=symbol, rows=len(df))
    add = rep.issues.append

    if df.empty:
        add(Issue("EMPTY", Severity.ERROR, "no rows"))
        return rep
    if list(df.columns) != DAILY_COLUMNS:
        add(Issue("SCHEMA", Severity.ERROR, f"columns {list(df.columns)} != {DAILY_COLUMNS}"))
        return rep

    d = df["date"]
    dup = d[d.duplicated(keep=False)]
    if len(dup):
        add(Issue("DUPLICATE_DATES", Severity.ERROR, f"{dup.nunique()} duplicated dates",
                  tuple(dup.dt.strftime("%Y-%m-%d").unique())))
    if not d.is_monotonic_increasing:
        add(Issue("UNSORTED", Severity.ERROR, "dates not ascending"))

    prices = df[["open", "high", "low", "close"]]
    nan_rows = df[df[DAILY_COLUMNS[1:]].isna().any(axis=1)]
    if len(nan_rows):
        add(Issue("NAN_VALUES", Severity.ERROR, f"{len(nan_rows)} rows with NaN",
                  tuple(nan_rows["date"].dt.strftime("%Y-%m-%d"))))
    bad_px = df[(prices <= 0).any(axis=1)]
    if len(bad_px):
        add(Issue("NON_POSITIVE_PRICE", Severity.ERROR, f"{len(bad_px)} rows with price <= 0",
                  tuple(bad_px["date"].dt.strftime("%Y-%m-%d"))))
    hi_bad = df["high"] < df[["open", "close", "low"]].max(axis=1)
    lo_bad = df["low"] > df[["open", "close", "high"]].min(axis=1)
    bad_ohlc = df[hi_bad | lo_bad]
    if len(bad_ohlc):
        add(Issue("OHLC_INCONSISTENT", Severity.ERROR, f"{len(bad_ohlc)} rows violate high/low bounds",
                  tuple(bad_ohlc["date"].dt.strftime("%Y-%m-%d"))))
    if (df["volume"] < 0).any():
        add(Issue("NEGATIVE_VOLUME", Severity.ERROR, "negative volume"))
    if not is_index:
        zero_v = df[df["volume"] == 0]
        if len(zero_v):
            add(Issue("ZERO_VOLUME", Severity.WARNING, f"{len(zero_v)} zero-volume sessions",
                      tuple(zero_v["date"].dt.strftime("%Y-%m-%d"))))

    # Large single-day moves => possible unadjusted split/bonus/demerger (or real shock).
    ratio = df["close"] / df["close"].shift(1)
    jumps = df[(ratio < 1 - jump_down) | (ratio > 1 + jump_up)]
    for i, row in jumps.iterrows():
        r = float(ratio.loc[i])
        label = _nearest_clean_ratio(r)
        extra = f"; ratio ~ {label}" if label else ""
        add(Issue(
            "POSSIBLE_UNADJUSTED_ACTION", Severity.WARNING,
            f"close moved {r - 1:+.1%} on {row['date'].date()}{extra}. Verify against NSE "
            "corporate actions; unadjusted history corrupts returns/indicators.",
            (row["date"].strftime("%Y-%m-%d"),),
        ))

    if reference_dates is not None and not is_index:
        lo, hi = d.min(), d.max()
        ref = reference_dates[(reference_dates >= lo) & (reference_dates <= hi)]
        missing = ref.difference(pd.DatetimeIndex(d))
        if len(ref):
            ratio_m = len(missing) / len(ref)
            if len(missing):
                sev = Severity.ERROR if ratio_m > max_missing_ratio else Severity.WARNING
                add(Issue("MISSING_SESSIONS", sev,
                          f"{len(missing)}/{len(ref)} benchmark sessions missing ({ratio_m:.2%})",
                          tuple(missing.strftime("%Y-%m-%d"))))
        extra_d = pd.DatetimeIndex(d).difference(reference_dates)
        extra_d = extra_d[(extra_d >= reference_dates.min()) & (extra_d <= reference_dates.max())]
        if len(extra_d):
            add(Issue("DATES_NOT_IN_BENCHMARK", Severity.WARNING,
                      f"{len(extra_d)} dates absent from benchmark calendar",
                      tuple(extra_d.strftime("%Y-%m-%d"))))

    if is_index:
        gaps = d.diff().dt.days
        big = df[gaps > 6]
        if len(big):
            add(Issue("CALENDAR_GAP", Severity.WARNING, f"{len(big)} gaps > 6 calendar days",
                      tuple(big["date"].dt.strftime("%Y-%m-%d"))))

    if expected_last is not None and d.max() < expected_last - pd.Timedelta(days=5):
        add(Issue("STALE", Severity.WARNING,
                  f"last candle {d.max().date()} is well before {expected_last.date()} "
                  "(delisted/suspended/renamed symbol?)"))
    return rep
