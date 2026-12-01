"""Performance metrics by hand."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from india_algo.backtesting import metrics as M

IDX = pd.bdate_range("2024-01-01", periods=4)


def test_equity_metrics_known_values():
    eq = pd.Series([110.0, 99.0, 120.0, 120.0], index=IDX)
    m = M.equity_metrics(eq, 100.0)
    assert m["total_return_pct"] == pytest.approx(20.0)
    assert m["max_drawdown_pct"] == pytest.approx(-10.0)                  # 99/110 - 1
    assert m["max_drawdown_duration_sessions"] == 1
    yrs = (IDX[-1] - (IDX[0] - pd.Timedelta(days=1))).days / 365.25
    assert m["cagr_pct"] == pytest.approx((1.2 ** (1 / yrs) - 1) * 100)
    assert m["calmar"] == pytest.approx(m["cagr_pct"] / 10.0)
    r = pd.Series([0.10, -0.10, 120 / 99 - 1, 0.0])
    assert m["sharpe"] == pytest.approx(r.mean() / r.std(ddof=1) * math.sqrt(252))
    dd = math.sqrt((r.clip(upper=0) ** 2).mean())
    assert m["sortino"] == pytest.approx(r.mean() / dd * math.sqrt(252))


def test_risk_free_rate_lowers_sharpe():
    eq = pd.Series(100 * (1.001 ** pd.Series(range(1, 60))).values, index=pd.bdate_range("2024-01-01", periods=59))
    eq.iloc[::7] *= 0.999
    a, b = M.equity_metrics(eq, 100.0, 0.0), M.equity_metrics(eq, 100.0, 0.07)
    assert b["sharpe"] < a["sharpe"]


def trades_df():
    n = [300.0, -100.0, 100.0, -200.0]
    return pd.DataFrame({
        "net_pnl": n, "gross_pnl": [x + 10 for x in n], "stop_slippage": 1.0, "total_charges": 9.0,
        "entry_price": 100.0, "initial_stop": 96.0, "qty": 25, "bars_held": [10, 20, 30, 40],
        "entry_day": pd.Timestamp("2024-01-02"), "exit_day": pd.Timestamp("2024-01-12"),
        "exit_reason": ["SIGNAL", "EXIT_STOP", "SIGNAL", "EXIT_STOP"]})


def test_trade_metrics_by_hand():
    eq = pd.DataFrame({"date": IDX, "positions_value": [50.0, 0, 50, 0], "equity": [100.0] * 4,
                       "n_positions": [1, 0, 1, 0]})
    fills = pd.DataFrame({"qty": [10, 10], "price": [100.0, 110.0]})
    t = M.trade_metrics(trades_df(), eq, fills, 100.0)
    assert t["n_trades"] == 4 and t["win_rate_pct"] == 50.0
    assert t["avg_win"] == 200.0 and t["avg_loss"] == -150.0
    assert t["profit_factor"] == pytest.approx(400 / 300)
    assert t["expectancy_per_trade"] == 25.0
    assert t["expectancy_R"] == pytest.approx(25.0 / 100.0)               # initial risk = 4*25 = 100
    assert t["avg_holding_sessions"] == 25.0 and t["net_pnl"] == 100.0
    assert t["exposure_pct"] == 25.0 and t["time_in_market_pct"] == 50.0
    assert t["traded_notional"] == 2100.0
    assert t["turnover_annual_x"] == pytest.approx(2100 / 2 / 100.0 / M._years(pd.DatetimeIndex(IDX)))


def test_trade_metrics_no_trades_and_no_losers():
    eq = pd.DataFrame({"date": IDX, "positions_value": 0.0, "equity": 100.0, "n_positions": 0})
    t = M.trade_metrics(pd.DataFrame(), eq, pd.DataFrame(), 100.0)
    assert t["n_trades"] == 0 and t["profit_factor"] is None and t["net_pnl"] == 0.0
    only_wins = trades_df().assign(net_pnl=[1.0, 2.0, 3.0, 4.0])
    assert M.trade_metrics(only_wins, eq, pd.DataFrame({"qty": [], "price": []}), 100.0)["profit_factor"] is None


def test_monthly_and_annual_returns():
    d = pd.bdate_range("2023-12-18", periods=30)
    eq = pd.Series(100.0, index=d)
    eq[d >= "2024-01-02"] = 110.0
    eq[d >= "2024-01-25"] = 99.0
    mo = M.monthly_returns(eq, 100.0)
    row = lambda y, m: mo[(mo.year == y) & (mo.month == m)].return_pct.iloc[0]   # noqa: E731
    assert row(2023, 12) == pytest.approx(0.0) and row(2024, 1) == pytest.approx(-1.0)
    an = M.annual_returns(eq, 100.0)
    assert an[an.year == 2024].return_pct.iloc[0] == pytest.approx(-1.0)


def test_benchmark_comparison_identical_series():
    eq = pd.Series(100 * (1 + pd.Series([0.01, -0.02, 0.015, 0.0, 0.01, -0.005, 0.02, 0.01])).cumprod().values,
                   index=pd.bdate_range("2024-01-01", periods=8))
    b = M.benchmark_comparison(eq, eq.copy(), 100.0, 0.0)
    assert b["beta"] == pytest.approx(1.0) and b["correlation"] == pytest.approx(1.0)
    assert b["excess_cagr_pct"] == pytest.approx(0.0, abs=1e-6)
    assert M.benchmark_comparison(eq, pd.Series(dtype=float), 100.0, 0.0)["available"] is False


def test_statistical_warnings_flag_weak_samples():
    w = M.statistical_warnings(12, 1.5)
    assert any("meaningless" in x for x in w) and any("fewer than 3 years" in x for x in w)
    assert any("single backtest path" in x for x in M.statistical_warnings(500, 12))


def test_period_returns_have_no_phantom_bucket_before_the_first_session():
    d = pd.bdate_range("2024-01-02", periods=60)
    eq = pd.Series(1_000_000.0, index=d)
    eq[d >= "2024-01-15"] = 1_010_000.0
    mo, an = M.monthly_returns(eq, 1_000_000.0), M.annual_returns(eq, 1_000_000.0)
    assert set(mo.year) == {2024} and list(an.year) == [2024]
    assert mo.iloc[0].return_pct == pytest.approx(1.0) or mo.iloc[0].return_pct > 0     # first month from initial cash
    assert len(mo) == len(set(zip(d.year, d.month, strict=True)))
