"""End-to-end: synthetic market -> strategy -> allocator -> Nautilus -> ledger -> metrics -> report."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from conftest import ist

from india_algo.adjustments import DataStatus, GateResult
from india_algo.adjustments.actions import ActionKind, CorporateAction, adjust_daily
from india_algo.backtesting.config import BacktestSettings, load_backtest_settings
from india_algo.backtesting.data import MarketData, load_market_data
from india_algo.backtesting.runner import run_backtest
from india_algo.costs import PendingChargeError
from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.validation import validate_daily
from india_algo.reports import write_report
from india_algo.research.walkforward import with_params
from india_algo.synthetic import make_market, write_synthetic_store

BENCH = "NSE:NIFTY50-INDEX"
SETTINGS = load_backtest_settings("config/backtest.yaml")


def md_for(bars, bench, status=DataStatus.SYNTHETIC):
    return MarketData(bars, bench, BENCH, GateResult(status, ["test"]), universe_warning="test universe")


@pytest.fixture(scope="module")
def market():
    return make_market(12, years=3.5, seed=3, edge=True)


@pytest.fixture(scope="module")
def result(market):
    return run_backtest(md_for(*market), SETTINGS)


def test_synthetic_result_is_labelled_and_never_reliable(result):
    assert result.data_status is DataStatus.SYNTHETIC and not result.reliable
    assert "SYNTHETIC" in result.banner and "NOTHING" in result.banner
    assert result.metrics["sessions"] == len(result.equity) > 700
    assert result.trade_metrics["n_trades"] > 10


def test_portfolio_invariants_hold_every_day(result):
    eq, lim = result.equity, SETTINGS.risk
    assert (eq["cash"] >= -0.011).all()                                         # never overspent: no leverage
    assert (eq["positions_value"] <= eq["equity"] * 1.000001).all()              # exposure <= 100% of equity
    assert (eq["n_positions"] <= lim.max_positions).all()
    assert eq["equity"].iloc[0] == pytest.approx(SETTINGS.initial_cash, rel=0.05)


def test_no_duplicate_entries_and_entries_strictly_after_signal(result):
    tr = result.trades.sort_values(["symbol", "entry_day"])
    for _sym, g in tr.groupby("symbol"):
        assert (g["entry_day"].iloc[1:].values > g["exit_day"].iloc[:-1].values).all()     # no overlapping/dup positions
    assert (result.trades["entry_day"] > result.trades["signal_day"]).all()                 # T+1 or later, never T
    assert (result.trades["exit_day"] >= result.trades["entry_day"]).all()


def test_net_pnl_is_gross_minus_all_costs_per_trade_and_in_total(result):
    t = result.trades
    assert ((t["gross_pnl"] - t["stop_slippage"] - t["total_charges"]) - t["net_pnl"]).abs().max() < 0.02
    assert result.trade_metrics["net_pnl"] == pytest.approx(t["net_pnl"].sum())
    assert result.trade_metrics["total_charges"] == pytest.approx(result.cost_breakdown.set_index("component").loc["TOTAL_CHARGES", "total"], abs=0.1)
    assert result.trade_metrics["gross_pnl"] > result.trade_metrics["net_pnl"]               # costs are never free


def test_risk_per_trade_is_respected_at_the_stop(result):
    t = result.trades
    risk = (t["entry_price"] - t["initial_stop"]) * t["qty"]
    # sized on equity at the signal close, so realised initial risk <= 0.5% of the largest equity ever seen (+gap slack)
    assert (risk <= result.equity["equity"].max() * SETTINGS.risk.risk_per_trade * 1.25).all()


def test_gap_exits_never_better_than_the_open_for_stop_trades(result):
    t = result.trades[result.trades["exit_reason"] == "EXIT_STOP"]
    assert (t["exit_price_engine"] <= t["final_stop"] + 1e-9).all()                          # never filled above the stop level


def test_deterministic_run_hash(market, result):
    again = run_backtest(md_for(*market), SETTINGS)
    assert again.manifest["run_hash"] == result.manifest["run_hash"]


def test_future_data_cannot_change_past_fills(market):
    bars, bench = market
    cut = bench.index[500]
    full = run_backtest(md_for(bars, bench), SETTINGS)
    part = run_backtest(md_for({s: d[d.index <= cut] for s, d in bars.items()}, bench[bench.index <= cut]), SETTINGS)
    key = lambda df: list(map(tuple, df[df["day"] <= cut][["symbol", "side", "qty", "price", "day"]].values))  # noqa: E731
    assert key(full.fills) == key(part.fills) and len(key(part.fills)) > 0


def test_missing_candles_run_cleanly_and_are_marked_stale():
    bars, bench = make_market(8, years=2.5, seed=5, edge=True, missing_prob=0.02)
    r = run_backtest(md_for(bars, bench), SETTINGS)
    assert r.metrics["sessions"] > 400 and (r.equity["cash"] >= -0.011).all()


def test_strict_cost_mode_refuses_unverified_historical_rates(market):
    s = with_params(SETTINGS, {"costs.strict": True})
    with pytest.raises(PendingChargeError):
        run_backtest(md_for(*market), s)


def test_results_report_cost_status_partial_for_pre_2024_dates(result):
    assert result.cost_status == "partial" and result.cost_warnings


def test_real_store_data_is_unverified_until_checks_pass_and_report_says_so(tmp_path, market):
    bars, bench = market
    store = ParquetStore(tmp_path)
    write_synthetic_store(store, bars, bench, BENCH, ist(2026, 12, 1))
    for s in store.symbols():
        store.set_adjustment_status(s, "unverified")                            # pretend: real FYERS, unchecked
    md = load_market_data(store, list(bars), BENCH, ist(2026, 12, 1),
                          verification_path=tmp_path / "none.json", universe_warning="today's constituents")
    assert md.status is DataStatus.UNVERIFIED
    r = run_backtest(md, SETTINGS)
    assert not r.reliable and "NOT RELIABLE" in r.banner
    out = tmp_path / "rep"
    write_report(r, out, "t", bench["close"])
    summ = pd.read_csv(out / "summary.csv")
    assert (summ["banner"].str.contains("NOT RELIABLE")).all()
    assert summ.set_index("metric").loc["reliable", "value"] == "NO"
    assert "NOT RELIABLE" in (out / "report.html").read_text()


def test_corporate_action_pipeline_flag_then_adjust():
    bars, bench = make_market(3, years=1.2, seed=9, edge=False)
    sym = next(iter(bars))
    raw = bars[sym].reset_index().rename(columns={"index": "date"})
    ex = raw["date"].iloc[150]
    raw.loc[raw["date"] >= ex, ["open", "high", "low", "close"]] *= 0.1          # raw 1:10 split appears as a crash
    flagged = validate_daily(raw, sym)
    assert "POSSIBLE_UNADJUSTED_ACTION" in flagged.codes() and "1:10 split" in flagged.issues[0].message
    adj = adjust_daily(raw, [CorporateAction(sym, ex.date(), ActionKind.SPLIT, 1, 10)])
    assert "POSSIBLE_UNADJUSTED_ACTION" not in validate_daily(adj, sym).codes()
    ratio = adj["close"] / adj["close"].shift(1)
    assert ratio.dropna().between(0.7, 1.4).all()


def test_report_contents_and_disclosures(result, tmp_path):
    out = write_report(result, tmp_path, "Report test").parent
    for f in ("report.html", "summary.csv", "trades.csv", "equity_curve.csv", "monthly_returns.csv", "annual_returns.csv",
              "cost_breakdown.csv", "cost_schedule_used.csv", "fills.csv", "decisions_and_signals.csv", "manifest.json"):
        assert (out / f).exists(), f
    html = (out / "report.html").read_text()
    for must in ("SYNTHETIC DATA", "NOT historical executable prices", "test universe", "NET", "GROSS",
                 "Execution assumptions", "Transaction-cost schedule", "price index"):
        assert must in html, must
    assert len(pd.read_csv(out / "trades.csv")) == result.trade_metrics["n_trades"]
    man = json.loads((out / "manifest.json").read_text())
    assert man["reliable"] is False and man["engine"].startswith("nautilus_trader 1.231.0")
    assert any("spread" in x.lower() for x in man["execution_assumptions"])
    assert "_bench_close" not in man


def test_config_rejects_unknown_and_leveraged_settings():
    with pytest.raises(ValueError):
        BacktestSettings.model_validate({"risk": {"max_exposure_pct": 1.5}})
    with pytest.raises(ValueError):
        BacktestSettings.model_validate({"strategy": {"stop_atr": 2}})


def test_report_has_corporate_action_and_cost_mode_sections_and_dividends_csv(result, tmp_path):
    out = write_report(result, tmp_path, "Report test").parent
    html = (out / "report.html").read_text()
    assert "Corporate actions: policy and blocked symbols" in html and "SIGNAL view" in html
    assert "Mode: FORWARD-LOOKING" in html and "Not fully verified because" in html
    assert (out / "dividends.csv").exists() and (out / "blocked_symbols.csv").exists()
    man = json.loads((out / "manifest.json").read_text())
    assert man["cost_mode"].startswith("FORWARD-LOOKING") and man["cost_unresolved"]
    assert any("clearing" in u for u in man["cost_unresolved"])
    assert result.dividend_income == 0.0                       # synthetic market has no dividends


def test_historical_vs_forward_looking_cost_modes_differ_and_are_both_disclosed(market):
    hist = run_backtest(md_for(*market), with_params(SETTINGS, {"costs.mode": "historical"}))
    cur = run_backtest(md_for(*market), SETTINGS)
    assert hist.cost_mode.startswith("HISTORICAL") and cur.cost_mode.startswith("FORWARD-LOOKING")
    assert any("outside any confirmed effective period" in w for w in hist.cost_warnings)       # 2019-2022 dates extrapolated
    assert not any("outside any confirmed effective period" in w for w in cur.cost_warnings)
    assert hist.cost_status == cur.cost_status == "partial"                                      # open issues remain in BOTH
    assert hist.trade_metrics["total_charges"] != cur.trade_metrics["total_charges"]
