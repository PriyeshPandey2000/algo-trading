"""Run one backtest: strategy features -> Nautilus execution -> ledger -> metrics (all net of costs)."""

from __future__ import annotations

import hashlib
import json
import platform
from dataclasses import asdict

import nautilus_trader
import pandas as pd

from india_algo.backtesting import metrics as M
from india_algo.backtesting.config import BacktestSettings
from india_algo.backtesting.data import MarketData
from india_algo.backtesting.result import BacktestResult
from india_algo.costs import CostModel, load_cost_schedule
from india_algo.execution.nautilus import run_nautilus_backtest
from india_algo.strategies.momentum_breakout import MomentumBreakout


def build_cost_model(settings: BacktestSettings) -> CostModel:
    as_of = settings.costs.as_of if settings.costs.mode == "current" else None
    return CostModel(load_cost_schedule(settings.costs.schedule_path), strict=settings.costs.strict, as_of=as_of)


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, default=str, sort_keys=True).encode()).hexdigest()


def build_strategy(settings: BacktestSettings, md: MarketData) -> MomentumBreakout:
    """Signals from the SIGNAL view; prices/ATR/stops expressed in EXEC units (see docs/CORPORATE_ACTIONS_DESIGN.md)."""
    if md.signal_bars is not None:
        return MomentumBreakout(settings.strategy, md.signal_bars, md.benchmark, exec_bars=md.bars)
    return MomentumBreakout(settings.strategy, md.bars, md.benchmark)


CA_POLICY = [
    "Indicators/signals use a total-return adjusted SIGNAL view; fills, stops, sizing and marks use a split/bonus-adjusted "
    "EXEC view without dividend adjustment.",
    "Dividends are credited to portfolio cash exactly once (receivable from ex-date, cash at pay date); "
    "never in a price series.",
    "No position is held through an announced demerger or delisting; entries are blocked near them "
    "(announcement-date based, no look-ahead).",
    "Symbols without documented complete corporate-action coverage are blocked and listed; "
    "blocking never upgrades the data label.",
    "Benchmark is the Nifty 50 PRICE index (no dividends); capital-gains tax and dividend TDS are not modelled.",
]


def run_backtest(
    md: MarketData,
    settings: BacktestSettings,
    *,
    strategy: MomentumBreakout | None = None,
    cost_model: CostModel | None = None,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
) -> BacktestResult:
    strategy = strategy or build_strategy(settings, md)
    cost_model = cost_model or build_cost_model(settings)
    start = start if start is not None else (pd.Timestamp(settings.start) if settings.start else None)
    end = end if end is not None else (pd.Timestamp(settings.end) if settings.end else None)
    sessions = md.sessions(start, end)
    if len(sessions) < 5:
        raise ValueError("evaluation window has fewer than 5 sessions")
    lo, hi = sessions[0], sessions[-1]
    bars = {s: df.loc[lo:hi] for s, df in md.bars.items()}
    bars = {s: df for s, df in bars.items() if len(df)}

    ca = settings.corporate_actions
    guard = md.make_guard(
        sessions,
        guard_sessions=ca.guard_sessions,
        entry_block_sessions=ca.entry_block_sessions,
        assumed_notice_days=ca.assumed_notice_days,
    )

    def entry_filter(sym: str, day: pd.Timestamp) -> str | None:
        if md.eligibility is not None:
            why = md.eligibility.reason(sym, day)
            if why:
                return f"BLOCKED {why}"
        return guard.blocks_entry(sym, day) if guard else None

    def exit_override(sym: str, day: pd.Timestamp) -> str | None:
        return guard.must_exit(sym, day) if guard else None

    divs = [d for d in md.dividends if d.symbol in bars]
    er = run_nautilus_backtest(
        strategy=strategy,
        bars=bars,
        sessions=sessions,
        limits=settings.risk.to_limits(),
        cost_model=cost_model,
        assumptions=settings.execution,
        initial_cash=settings.initial_cash,
        adv_lookup=strategy.adv_on,
        entry_filter=entry_filter,
        exit_override=exit_override,
        dividends=divs,
        dividend_lag_days=ca.dividend_payment_lag_days,
        dividend_withholding_pct=ca.dividend_withholding_pct,
        adjust_stops_for_dividends=ca.adjust_stops_for_dividends,
    )
    led = er.ledger

    equity = pd.DataFrame(led.equity_rows)
    trades = pd.DataFrame(led.trades)
    fills = pd.DataFrame(led.fills)
    open_pos = pd.DataFrame(
        [
            {
                "symbol": p.symbol,
                "qty": p.qty,
                "entry_day": p.entry_day,
                "entry_price": p.entry_price,
                "last_close": p.last_close,
                "unrealised_pnl": (p.last_close - p.entry_price) * p.qty,
                "stop": p.stop,
                "bars_held": p.bars_held,
            }
            for p in led.positions.values()
        ]
    )

    eq_series = equity.set_index("date")["equity"]
    m = M.equity_metrics(eq_series, settings.initial_cash, settings.risk_free_annual)
    tm = M.trade_metrics(trades, equity, fills, settings.initial_cash) if len(equity) else {}
    last_day = equity["date"].iloc[-1]
    liq = led.liquidation_cost_estimate(last_day)
    tm["open_positions_at_end"] = len(led.positions)
    tm["hypothetical_exit_charges_on_open_positions"] = liq
    tm["net_equity_after_hypothetical_liquidation_charges"] = float(eq_series.iloc[-1] - liq)
    spread_cost = 0.0
    if len(fills):
        e = fills[fills["kind"] == "ENTRY"]
        x = fills[fills["kind"] == "EXIT_SIGNAL"]
        spread_cost = float(
            ((e["price"] - e["ref_price"]) * e["qty"]).sum() + ((x["ref_price"] - x["price"]) * x["qty"]).sum()
        )
    gap_shortfall = 0.0
    if len(trades):
        gs = trades[(trades["exit_reason"] == "EXIT_STOP") & (trades["exit_price_engine"] < trades["final_stop"])]
        gap_shortfall = float(((gs["final_stop"] - gs["exit_price_engine"]) * gs["qty"]).sum())
    tm["spread_cost_vs_open"] = spread_cost
    tm["gap_shortfall_vs_stop_level"] = gap_shortfall
    tm["gross_total_return_pct_simple"] = tm.get("gross_pnl", 0.0) / settings.initial_cash * 100
    tm["net_total_return_pct"] = m["total_return_pct"]

    bench = M.benchmark_comparison(eq_series, md.benchmark["close"], settings.initial_cash, settings.risk_free_annual)
    cost_rows = pd.DataFrame(
        [{"component": k, "total": v} for k, v in led.total_charges.as_dict().items()]
        + [
            {"component": "TOTAL_CHARGES", "total": led.total_charges.total},
            {"component": "stop_slippage_(ledger)", "total": led.stop_slippage_total},
        ]
    )

    manifest = {
        "run_hash": _hash({"fills": led.fills, "equity": equity.to_dict("records")}),
        "settings": json.loads(settings.model_dump_json()),
        "window": [lo.date().isoformat(), hi.date().isoformat()],
        "n_symbols": len(bars),
        "benchmark": md.benchmark_symbol,
        "data_hashes": md.hashes,
        "engine": f"nautilus_trader {nautilus_trader.__version__}",
        "python": platform.python_version(),
        "cost_schedule": cost_model.schedule.name,
        "cost_mode": cost_model.mode,
        "reconciliation": "ledger == engine (cash, positions) at every session close and at end of run",
        "corporate_actions": {
            "n_actions": len(md.actions),
            "n_dividends": len(divs),
            "blocked_symbols": sorted(md.eligibility.blocked_symbols()) if md.eligibility else [],
        },
    }
    return BacktestResult(
        equity=equity,
        trades=trades,
        fills=fills,
        decisions=er.decisions,
        open_positions=open_pos,
        metrics=m,
        trade_metrics=tm,
        benchmark=bench,
        monthly=M.monthly_returns(eq_series, settings.initial_cash),
        annual=M.annual_returns(eq_series, settings.initial_cash),
        cost_breakdown=cost_rows,
        cost_disclosure=cost_model.disclosure(),
        cost_status=cost_model.overall_status(),
        cost_warnings=sorted(cost_model.warnings),
        cost_mode=cost_model.mode,
        cost_unresolved=cost_model.unresolved(),
        ca_blocks=(md.eligibility.lines() if md.eligibility is not None else []),
        ca_policy=[
            *CA_POLICY,
            *(
                [
                    f"{guard.assumed_notice_count} guarded action(s) lacked announce_date: assumed announced "
                    f"{ca.assumed_notice_days} days before ex_date"
                ]
                if guard and guard.assumed_notice_count
                else []
            ),
            *md.ca_notes,
        ],
        dividends=pd.DataFrame(led.dividend_events),
        dividend_income=float(led.dividend_cash_total + sum(r["amount"] for r in led.dividend_receivable)),
        execution_disclosure=settings.execution.disclosure(),
        data_status=md.status,
        data_reasons=md.gate.reasons,
        universe_warning=md.universe_warning,
        statistical_warnings=M.statistical_warnings(tm.get("n_trades", 0), m["years"]),
        manifest=manifest,
    )


def settings_hash(settings: BacktestSettings) -> str:
    return _hash(asdict(settings) if hasattr(settings, "__dataclass_fields__") else json.loads(settings.model_dump_json()))
