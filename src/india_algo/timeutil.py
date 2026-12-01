"""Time helpers. All market logic is in Asia/Kolkata (IST); never naive local time."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# NSE cash session closes 15:30 IST. Buffer lets the exchange/FYERS finalise the daily candle.
MARKET_CLOSE = time(15, 30)
CANDLE_FINAL_BUFFER = timedelta(minutes=15)

# FYERS access tokens expire daily at 06:30 IST (authentication docs).
TOKEN_EXPIRY_TIME = time(6, 30)


def now_ist() -> datetime:
    return datetime.now(IST)


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetime not allowed; attach a timezone")
    return dt.astimezone(IST)


def epoch_to_ist_date(epoch: int | float) -> date:
    """Convert a FYERS candle epoch to the IST calendar date of the session."""
    return datetime.fromtimestamp(float(epoch), tz=IST).date()


def candle_final_time(session: date) -> datetime:
    """Earliest instant at which `session`'s daily candle is complete."""
    return datetime.combine(session, MARKET_CLOSE, tzinfo=IST) + CANDLE_FINAL_BUFFER


def latest_final_session(now: datetime) -> date:
    """Most recent *weekday* whose daily candle is final at `now`.

    Exchange holidays are deliberately NOT modelled (no authoritative holiday source is
    bundled). On a holiday this returns the holiday; callers only use it to decide whether
    a cached snapshot is fresh enough to skip a refetch, where the error direction is safe.
    """
    now = to_ist(now)
    d = now.date()
    while True:
        if d.weekday() < 5 and candle_final_time(d) <= now:
            return d
        d -= timedelta(days=1)


def next_token_expiry(issued_at: datetime) -> datetime:
    """Next 06:30 IST strictly after `issued_at`."""
    issued = to_ist(issued_at)
    candidate = datetime.combine(issued.date(), TOKEN_EXPIRY_TIME, tzinfo=IST)
    if candidate <= issued:
        candidate += timedelta(days=1)
    return candidate
