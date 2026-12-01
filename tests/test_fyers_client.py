"""Rate limiter, error mapping, SDK wrapper, history provider, auth (all with fakes; no network)."""

from __future__ import annotations

import os
import stat
from datetime import date

import pandas as pd
import pytest
from conftest import epoch_for, ist

from india_algo.brokers.base import (
    AuthError,
    BrokerError,
    DailyBudgetExhaustedError,
    InvalidRequestError,
    PermissionDeniedError,
    RateLimitError,
    SymbolError,
    TransientError,
)
from india_algo.brokers.fyers.auth import FyersAuth, TokenExpiredError, TokenRecord, TokenStore
from india_algo.brokers.fyers.client import FyersClient
from india_algo.brokers.fyers.errors import raise_for_response
from india_algo.brokers.fyers.history import FyersHistoryProvider, candles_to_frame, chunk_ranges
from india_algo.brokers.fyers.rate_limit import DATA_API_LIMITS, RateLimiter, RateLimits
from india_algo.config import FyersCredentials


# ---- rate limiter ---------------------------------------------------------------------
class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.slept: list[float] = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def test_limiter_per_second_blocks_then_proceeds():
    c = FakeClock()
    rl = RateLimiter(RateLimits(2, 100, 1000), clock=c.now, sleep=c.sleep)
    for _ in range(2):
        rl.acquire()
    assert c.slept == []
    rl.acquire()  # 3rd within same second must wait ~1s
    assert c.slept and 0.99 <= c.slept[0] <= 1.1


def test_limiter_per_minute_window():
    c = FakeClock()
    rl = RateLimiter(RateLimits(100, 3, 1000), clock=c.now, sleep=c.sleep)
    for _ in range(3):
        rl.acquire()
    rl.acquire()
    assert sum(c.slept) >= 59.9


def test_limiter_daily_budget_and_persistence(tmp_path):
    f = tmp_path / "u.json"
    kw = dict(usage_file=f, clock=FakeClock().now, sleep=lambda s: None, today=lambda: "2026-12-01")
    rl = RateLimiter(RateLimits(100, 100, 2), **kw)
    rl.acquire()
    rl.acquire()
    with pytest.raises(DailyBudgetExhaustedError):
        rl.acquire()
    rl2 = RateLimiter(RateLimits(100, 100, 2), **kw)  # new process, same day => remembers
    assert rl2.used_today == 2
    rl3 = RateLimiter(RateLimits(100, 100, 2), **{**kw, "today": lambda: "2026-12-02"})
    assert rl3.used_today == 0


def test_limits_scaled_with_safety():
    s = DATA_API_LIMITS["standard"].scaled(0.8)
    assert (s.per_second, s.per_minute, s.per_day) == (4, 40, 4000)
    assert DATA_API_LIMITS["standard"].scaled(0.01).per_second == 1


# ---- error mapping --------------------------------------------------------------------
@pytest.mark.parametrize("code,exc", [
    (-8, AuthError), (-16, AuthError), (-17, AuthError), (401, AuthError),
    (403, PermissionDeniedError), (-429, RateLimitError), (-360, RateLimitError),
    (-300, SymbolError), (-50, InvalidRequestError), (503, TransientError), (-999, BrokerError),
])
def test_error_mapping(code, exc):
    with pytest.raises(exc) as ei:
        raise_for_response({"s": "error", "code": code, "message": "m"})
    assert ei.value.code == code


def test_ok_and_no_data_pass():
    raise_for_response({"s": "ok", "code": 200, "candles": []})
    raise_for_response({"s": "no_data", "candles": []})
    with pytest.raises(TransientError):
        raise_for_response("<html>502</html>")


# ---- SDK wrapper ----------------------------------------------------------------------
class FakeSDK:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.place_order_called = False

    def history(self, data=None):
        self.calls += 1
        r = self.script.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def place_order(self, data=None):  # must never be reachable
        self.place_order_called = True


def make_client(script, **kw):
    sdk = FakeSDK(script)
    sleeps: list[float] = []
    rl = RateLimiter(RateLimits(1000, 1000, 1000), sleep=lambda s: None)
    c = FyersClient("APP-100", "tok-0123456789abcdef", rl, sdk_factory=lambda *_: sdk,
                    sleep=sleeps.append, **kw)
    return c, sdk, sleeps


def test_client_blocks_non_allowlisted_methods():
    c, sdk, _ = make_client([])
    with pytest.raises(PermissionError):
        c.call("place_order", {"symbol": "NSE:SBIN-EQ"})
    assert not sdk.place_order_called


def test_client_retries_transient_then_succeeds():
    ok = {"s": "ok", "code": 200, "candles": []}
    c, sdk, sleeps = make_client([ConnectionError("boom"), ValueError("html"), ok])
    assert c.call("history", {"symbol": "x"}) == ok
    assert sdk.calls == 3 and len(sleeps) == 2


def test_client_gives_up_after_max_retries():
    c, sdk, _ = make_client([ConnectionError("x")] * 3, max_retries=2)
    with pytest.raises(TransientError):
        c.call("history", {})
    assert sdk.calls == 3


def test_client_rate_limit_retried_once_after_long_backoff():
    rl_err = {"s": "error", "code": -429, "message": "slow"}
    ok = {"s": "ok", "code": 200}
    c, sdk, sleeps = make_client([rl_err, ok], rate_limit_backoff_s=65)
    c.call("history", {})
    assert 65 in sleeps
    c2, sdk2, _ = make_client([rl_err, rl_err, ok])
    with pytest.raises(RateLimitError):
        c2.call("history", {})
    assert sdk2.calls == 2  # second -429 aborts; never hammer


@pytest.mark.parametrize("resp,exc", [({"s": "error", "code": -16}, AuthError),
                                      ({"s": "error", "code": -300}, SymbolError),
                                      ({"s": "error", "code": -50}, InvalidRequestError)])
def test_client_does_not_retry_permanent_errors(resp, exc):
    c, sdk, _ = make_client([resp, {"s": "ok", "code": 200}])
    with pytest.raises(exc):
        c.call("history", {})
    assert sdk.calls == 1


def test_client_daily_budget_propagates():
    sdk = FakeSDK([])
    rl = RateLimiter(RateLimits(10, 10, 1), sleep=lambda s: None)
    c = FyersClient("A-100", "tok-0123456789abcdef", rl, sdk_factory=lambda *_: sdk)
    rl.acquire()
    with pytest.raises(DailyBudgetExhaustedError):
        c.call("history", {})
    assert sdk.calls == 0


# ---- history provider -----------------------------------------------------------------
def test_chunk_ranges_cover_with_shared_boundary():
    r = chunk_ranges(date(2021, 1, 1), date(2026, 1, 1), 360)
    assert r[0][0] == date(2021, 1, 1) and r[-1][1] == date(2026, 1, 1)
    assert all((b - a).days <= 359 for a, b in r)
    assert all(r[i][1] == r[i + 1][0] for i in range(len(r) - 1))
    assert chunk_ranges(date(2025, 1, 1), date(2025, 1, 1), 360) == [(date(2025, 1, 1),) * 2]
    with pytest.raises(ValueError):
        chunk_ranges(date(2025, 2, 1), date(2025, 1, 1), 360)


def test_candles_to_frame_parses_sorts_dedupes():
    c = [[epoch_for(date(2024, 1, 3)), 11, 12, 10, 11.5, 100],
         [epoch_for(date(2024, 1, 2)), 10, 11, 9, 10.5, 90],
         [epoch_for(date(2024, 1, 3)), 11, 12, 10, 11.6, 101]]  # dup date: last wins
    df = candles_to_frame(c)
    assert list(df["date"].dt.strftime("%Y-%m-%d")) == ["2024-01-02", "2024-01-03"]
    assert df.loc[1, "close"] == 11.6 and str(df["volume"].dtype) == "int64"
    assert candles_to_frame([]).empty
    with pytest.raises(InvalidRequestError):
        candles_to_frame([[1, 2, 3]])


class FakeFyersClient:
    def __init__(self, by_range):
        self.by_range = by_range
        self.payloads = []

    def call(self, method, payload=None):
        assert method == "history"
        self.payloads.append(payload)
        return {"s": "ok", "code": 200, "candles": self.by_range(payload)}


def test_provider_payload_chunking_and_drops_unfinished_candle():
    def cands(p):
        days = [date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2)]
        return [[epoch_for(d), 1, 2, 1, 1.5, 10] for d in days]

    fc = FakeFyersClient(cands)
    # now = Dec 2 12:00 IST -> Dec 2 candle is still forming and must be dropped
    prov = FyersHistoryProvider(fc, chunk_days=360, now=lambda: ist(2026, 12, 2, 12, 0))
    df = prov.fetch_daily("NSE:SBIN-EQ", date(2026, 11, 1), date(2026, 12, 2))
    assert list(df["date"].dt.strftime("%m-%d")) == ["11-30", "12-01"]
    p = fc.payloads[0]
    assert p == {"symbol": "NSE:SBIN-EQ", "resolution": "1D", "date_format": "1",
                 "range_from": "2026-11-01", "range_to": "2026-12-02"}


def test_provider_multi_chunk_dedupes_boundary_and_clips_window():
    all_days = pd.bdate_range("2024-01-01", "2025-12-31")

    def cands(p):
        lo, hi = pd.Timestamp(p["range_from"]), pd.Timestamp(p["range_to"])
        return [[epoch_for(d.date()), 1, 2, 1, 1.5, 10] for d in all_days if lo <= d <= hi]

    fc = FakeFyersClient(cands)
    prov = FyersHistoryProvider(fc, chunk_days=100, now=lambda: ist(2026, 6, 1, 20, 0))
    df = prov.fetch_daily("NSE:X-EQ", date(2024, 1, 1), date(2025, 12, 31))
    assert len(fc.payloads) > 3
    assert df["date"].is_unique and len(df) == len(all_days)


# ---- auth -----------------------------------------------------------------------------
class FakeSession:
    def __init__(self, resp):
        self.resp, self.token = resp, None

    def generate_authcode(self):
        return "https://api-t1.fyers.in/api/v3/generate-authcode?client_id=APP-100&state=ST"

    def set_token(self, t):
        self.token = t

    def generate_token(self):
        return self.resp


CREDS = FyersCredentials.from_env({"FYERS_APP_ID": "APP-100", "FYERS_SECRET_KEY": "sekret-value-1",
                                   "FYERS_REDIRECT_URI": "http://127.0.0.1:8080/"})


def test_extract_auth_code_checks_state():
    url = "http://127.0.0.1:8080/?s=ok&code=200&auth_code=AC123&state=GOOD"
    assert FyersAuth.extract_auth_code(url, "GOOD") == "AC123"
    with pytest.raises(AuthError, match="state mismatch"):
        FyersAuth.extract_auth_code(url, "OTHER")
    with pytest.raises(AuthError, match="auth_code"):
        FyersAuth.extract_auth_code("http://x/?state=GOOD&message=denied", "GOOD")


def test_complete_login_stores_token_0600_and_expires_0630(tmp_path):
    resp = {"s": "ok", "code": 200, "access_token": "ACCESS-TOKEN-VALUE-12345",
            "refresh_token": "REFRESH-VALUE-98765"}
    store = TokenStore(tmp_path / "state" / "tok.json")
    a = FyersAuth(CREDS, store, session_factory=lambda *_: FakeSession(resp),
                  now=lambda: ist(2026, 12, 1, 10, 0))
    rec = a.complete_login("AC123")
    assert rec.expires_at == ist(2026, 12, 2, 6, 30)
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    assert "REFRESH-VALUE-98765" not in store.path.read_text()  # refresh token not persisted
    assert "ACCESS-TOKEN-VALUE-12345" not in repr(rec)
    assert a.get_valid_token() == "ACCESS-TOKEN-VALUE-12345"


def test_expired_or_missing_token_refused(tmp_path):
    store = TokenStore(tmp_path / "tok.json")
    a = FyersAuth(CREDS, store, session_factory=lambda *_: FakeSession({}),
                  now=lambda: ist(2026, 12, 2, 7, 0))
    with pytest.raises(TokenExpiredError):
        a.get_valid_token()
    store.save(TokenRecord("T" * 30, ist(2026, 12, 1, 10), ist(2026, 12, 2, 6, 30)))
    with pytest.raises(TokenExpiredError, match="expired"):
        a.get_valid_token()
    # inside 5-min safety margin is also refused
    a2 = FyersAuth(CREDS, store, session_factory=lambda *_: FakeSession({}),
                   now=lambda: ist(2026, 12, 2, 6, 27))
    with pytest.raises(TokenExpiredError):
        a2.get_valid_token()


def test_token_exchange_failure_raises_without_secret(tmp_path):
    resp = {"s": "error", "code": -352, "message": "invalid app id"}
    a = FyersAuth(CREDS, TokenStore(tmp_path / "t.json"), session_factory=lambda *_: FakeSession(resp))
    with pytest.raises(AuthError, match="-352"):
        a.complete_login("AC")
