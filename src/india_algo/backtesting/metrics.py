"""Performance metrics. Definitions (all documented, none hidden):

  CAGR            (final/initial)^(1/years) - 1, years = calendar days between first and last mark / 365.25
  Sharpe          mean(daily excess return)/std(daily return) * sqrt(252)   [excess vs risk_free_annual/252]
  Sortino         mean(daily excess)/downside deviation * sqrt(252); downside dev = sqrt(mean(min(excess,0)^2))
  Calmar          CAGR / |max drawdown|
  Profit factor   sum(net P&L of winners) / |sum(net P&L of losers)| (None if no losers)
  Expectancy      mean net P&L per closed trade (currency) and mean net P&L / initial risk (R multiple)
  Exposure        mean over sessions of positions_value / equity
  Turnover        (sum of buy + sell notional) / 2 / mean equity / years   (annualised one-way)
  Net returns     from the equity curve AFTER all charges and stop slippage; "gross" lines are labelled.
Metrics on short samples are statistically weak: `warnings` explains when.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _years(idx: pd.DatetimeIndex) -> float:
    return max((idx[-1] - idx[0]).days / 365.25, 1e-9)


def drawdown_series(equity: pd.Series) -> pd.Series:
    return equity / equity.cummax() - 1.0


def max_drawdown_duration(equity: pd.Series) -> int:
    peak, longest, cur = -np.inf, 0, 0
    for v in equity.to_numpy():
        if v >= peak:
            peak, cur = v, 0
        else:
            cur += 1
            longest = max(longest, cur)
    return longest


def equity_metrics(equity: pd.Series, initial_cash: float, rf_annual: float = 0.0) -> dict:
    eq = equity.astype(float)
    start = pd.concat([pd.Series([initial_cash], index=[eq.index[0] - pd.Timedelta(days=1)]), eq])
    rets = start.pct_change().dropna()
    yrs = _years(start.index)
    total = eq.iloc[-1] / initial_cash - 1
    cagr = (eq.iloc[-1] / initial_cash) ** (1 / yrs) - 1 if eq.iloc[-1] > 0 else -1.0
    excess = rets - rf_annual / TRADING_DAYS
    sd = rets.std(ddof=1) if len(rets) > 1 else float("nan")
    sharpe = excess.mean() / sd * math.sqrt(TRADING_DAYS) if sd and sd > 0 else float("nan")
    dd = np.sqrt((np.minimum(excess, 0.0) ** 2).mean()) if len(excess) else float("nan")
    sortino = excess.mean() / dd * math.sqrt(TRADING_DAYS) if dd and dd > 0 else float("nan")
    dd_s = drawdown_series(start)
    mdd = float(dd_s.min())
    return {
        "start": eq.index[0].date().isoformat(), "end": eq.index[-1].date().isoformat(),
        "sessions": int(len(eq)), "years": round(yrs, 3),
        "initial_equity": float(initial_cash), "final_equity": float(eq.iloc[-1]),
        "total_return_pct": total * 100, "cagr_pct": cagr * 100,
        "annual_vol_pct": float(sd * math.sqrt(TRADING_DAYS) * 100) if sd == sd else float("nan"),
        "sharpe": float(sharpe), "sortino": float(sortino),
        "max_drawdown_pct": mdd * 100,
        "max_drawdown_duration_sessions": max_drawdown_duration(start),
        "calmar": float(cagr / abs(mdd)) if mdd < 0 else float("nan"),
        "best_day_pct": float(rets.max() * 100), "worst_day_pct": float(rets.min() * 100),
    }


def trade_metrics(trades: pd.DataFrame, equity: pd.DataFrame, fills: pd.DataFrame, initial_cash: float) -> dict:
    n = len(trades)
    out: dict = {"n_trades": n}
    yrs = _years(pd.DatetimeIndex(equity["date"]))
    if n:
        net = trades["net_pnl"]
        wins, losses = net[net > 0], net[net <= 0]
        risk = (trades["entry_price"] - trades["initial_stop"]) * trades["qty"]
        out.update({
            "win_rate_pct": float((net > 0).mean() * 100),
            "avg_win": float(wins.mean()) if len(wins) else 0.0,
            "avg_loss": float(losses.mean()) if len(losses) else 0.0,
            "profit_factor": float(wins.sum() / abs(losses.sum())) if losses.sum() < 0 else None,
            "expectancy_per_trade": float(net.mean()),
            "expectancy_R": float((net / risk.where(risk > 0)).mean()),
            "avg_holding_sessions": float(trades["bars_held"].mean()),
            "avg_holding_calendar_days": float((trades["exit_day"] - trades["entry_day"]).dt.days.mean()),
            "gross_pnl": float(trades["gross_pnl"].sum()),
            "stop_slippage": float(trades["stop_slippage"].sum()),
            "total_charges": float(trades["total_charges"].sum()),
            "net_pnl": float(net.sum()),
            "exits_by_reason": trades["exit_reason"].value_counts().to_dict(),
        })
    else:
        out.update({"win_rate_pct": float("nan"), "profit_factor": None, "expectancy_per_trade": float("nan"),
                    "gross_pnl": 0.0, "stop_slippage": 0.0, "total_charges": 0.0, "net_pnl": 0.0})
    exposure = (equity["positions_value"] / equity["equity"]).mean()
    notional = float((fills["qty"] * fills["price"]).sum()) if len(fills) else 0.0
    out["exposure_pct"] = float(exposure * 100)
    out["time_in_market_pct"] = float((equity["n_positions"] > 0).mean() * 100)
    out["turnover_annual_x"] = notional / 2 / float(equity["equity"].mean()) / yrs
    out["traded_notional"] = notional
    return out


def _period_returns(equity: pd.Series, initial_cash: float, rule: str) -> pd.Series:
    """Return per calendar period; the first period is measured from the initial cash (no phantom bucket)."""
    last = equity.resample(rule).last().dropna()
    prev = last.shift(1)
    prev.iloc[0] = initial_cash
    return last / prev - 1


def monthly_returns(equity: pd.Series, initial_cash: float) -> pd.DataFrame:
    r = _period_returns(equity, initial_cash, "ME")
    return pd.DataFrame({"year": r.index.year, "month": r.index.month, "return_pct": r.values * 100})


def annual_returns(equity: pd.Series, initial_cash: float) -> pd.DataFrame:
    r = _period_returns(equity, initial_cash, "YE")
    return pd.DataFrame({"year": r.index.year, "return_pct": r.values * 100})


def benchmark_comparison(equity: pd.Series, bench_close: pd.Series, initial_cash: float, rf_annual: float) -> dict:
    """Nifty 50 PRICE index buy-and-hold over the same sessions (no dividends; see DATA_LIMITATIONS)."""
    b = bench_close.reindex(equity.index).ffill().dropna()
    if len(b) < 3:
        return {"available": False}
    # Rebase at the first session so both series share the SAME starting mark (strategy equity at the first
    # close is ~initial cash because entries need a next session); both then compound from initial_cash.
    beq = equity.iloc[0] * b / b.iloc[0]
    bm = equity_metrics(beq, initial_cash, rf_annual)
    sm = equity_metrics(equity, initial_cash, rf_annual)
    sr = equity.pct_change().dropna()
    br = beq.pct_change().dropna()
    j = pd.concat([sr, br], axis=1, join="inner").dropna()
    j.columns = ["s", "b"]
    ok = len(j) > 2 and j["b"].var() > 0
    beta = float(np.cov(j["s"], j["b"], ddof=1)[0, 1] / np.var(j["b"], ddof=1)) if ok else float("nan")
    corr = float(j["s"].corr(j["b"])) if len(j) > 2 else float("nan")
    alpha = float((j["s"].mean() - beta * j["b"].mean()) * TRADING_DAYS * 100) if beta == beta else float("nan")
    return {"available": True, "benchmark": bm, "excess_cagr_pct": sm["cagr_pct"] - bm["cagr_pct"],
            "beta": beta, "correlation": corr, "alpha_annual_pct": alpha,
            "note": "price index buy-and-hold; excludes dividends; strategy is not fully invested"}


def statistical_warnings(n_trades: int, years: float) -> list[str]:
    w = []
    if n_trades < 30:
        w.append(f"only {n_trades} trades: win rate / expectancy are statistically meaningless (<30)")
    elif n_trades < 100:
        w.append(f"{n_trades} trades: wide confidence intervals; treat metrics as indicative at best")
    if years < 3:
        w.append(f"sample is {years:.1f} years: fewer than 3 years cannot cover multiple market regimes")
    elif years < 8:
        w.append(f"sample is {years:.1f} years (Standard plan gives ~5y daily): essentially one regime; "
                 "regime-robustness cannot be established")
    w.append("single backtest path; no confidence interval, no multiple-testing correction")
    return w
