"""Walk-forward optimisation, sensitivity analysis, cost stress and regime breakdown.

Discipline
  * parameters are chosen ONLY on a fold's training window; the following test window is never used for choice
  * each run starts flat with initial cash (positions are not carried across windows - a stated simplification)
  * OOS test returns are chained to form one out-of-sample equity path
  * objective needs `min_trades` closed trades in training, otherwise that parameter set is skipped
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from india_algo.backtesting import metrics as M
from india_algo.backtesting.config import BacktestSettings
from india_algo.backtesting.data import MarketData
from india_algo.backtesting.result import BacktestResult
from india_algo.backtesting.runner import build_cost_model, build_strategy, run_backtest
from india_algo.costs import CostModel, CostSchedule
from india_algo.research.splits import Fold, Window

Objective = Callable[[BacktestResult], float]


def objective_calmar(r: BacktestResult) -> float:
    v = r.metrics["calmar"]
    return v if v == v else -np.inf


def objective_sharpe(r: BacktestResult) -> float:
    v = r.metrics["sharpe"]
    return v if v == v else -np.inf


OBJECTIVES: dict[str, Objective] = {"calmar": objective_calmar, "sharpe": objective_sharpe}


def with_params(base: BacktestSettings, updates: dict[str, object]) -> BacktestSettings:
    """Apply dotted-path updates, e.g. {'strategy.stop_atr_mult': 2.5, 'risk.max_positions': 8}."""
    d = json.loads(base.model_dump_json())
    for path, v in updates.items():
        cur = d
        *head, last = path.split(".")
        for h in head:
            cur = cur[h]
        if last not in cur:
            raise KeyError(f"unknown parameter {path}")
        cur[last] = v
    return BacktestSettings.model_validate(d)


def parameter_grid(grid: dict[str, list]) -> list[dict[str, object]]:
    keys = list(grid)
    return [dict(zip(keys, vals, strict=True)) for vals in itertools.product(*(grid[k] for k in keys))]


class Runner:
    """Caches the (expensive) strategy features per strategy-parameter set."""

    def __init__(self, md: MarketData) -> None:
        self.md = md
        self._strategies: dict[str, object] = {}

    def run(self, settings: BacktestSettings, window: Window, cost_model: CostModel | None = None) -> BacktestResult:
        key = settings.strategy.model_dump_json()
        if key not in self._strategies:
            self._strategies[key] = build_strategy(settings, self.md)
        return run_backtest(self.md, settings, strategy=self._strategies[key], cost_model=cost_model,
                            start=window.start, end=window.end)


@dataclass
class FoldResult:
    fold: Fold
    chosen: dict[str, object]
    train_score: float
    train_n_trades: int
    test: BacktestResult
    all_train_scores: list[tuple[dict, float, int]] = field(default_factory=list)


@dataclass
class WalkForwardResult:
    folds: list[FoldResult]
    oos_equity: pd.Series
    oos_metrics: dict
    table: pd.DataFrame
    param_frequency: dict[str, dict]
    warnings: list[str]


def walk_forward(runner: Runner, base: BacktestSettings, grid: dict[str, list], folds: list[Fold], *,
                 objective: str = "calmar", min_trades: int = 10) -> WalkForwardResult:
    obj = OBJECTIVES[objective]
    combos = parameter_grid(grid)
    fold_results: list[FoldResult] = []
    for f in folds:
        scored = []
        for c in combos:
            r = runner.run(with_params(base, c), f.train)
            n = r.trade_metrics["n_trades"]
            scored.append((c, obj(r) if n >= min_trades else -np.inf, n))
        best = max(scored, key=lambda t: t[1])
        chosen = best[0]
        test = runner.run(with_params(base, chosen), f.test)          # test window touched ONCE, after choice
        fold_results.append(FoldResult(f, chosen, best[1], best[2], test, scored))
    # chain OOS returns
    rets = []
    for fr in fold_results:
        e = fr.test.equity.set_index("date")["equity"]
        r = e.pct_change()
        r.iloc[0] = e.iloc[0] / fr.test.metrics["initial_equity"] - 1
        rets.append(r)
    chain = pd.concat(rets)
    oos_eq = base.initial_cash * (1 + chain).cumprod()
    oos_m = M.equity_metrics(oos_eq, base.initial_cash, base.risk_free_annual)
    rows = []
    for fr in fold_results:
        m = fr.test.metrics
        rows.append({"fold": fr.fold.index, "train": f"{fr.fold.train.start.date()}..{fr.fold.train.end.date()}",
                     "test": f"{fr.fold.test.start.date()}..{fr.fold.test.end.date()}",
                     "chosen": json.dumps(fr.chosen), f"train_{objective}": fr.train_score,
                     "train_trades": fr.train_n_trades, "test_return_pct": m["total_return_pct"],
                     "test_max_dd_pct": m["max_drawdown_pct"], "test_sharpe": m["sharpe"],
                     "test_trades": fr.test.trade_metrics["n_trades"],
                     "reliable": fr.test.reliable})
    table = pd.DataFrame(rows)
    freq: dict[str, dict] = {}
    for k in grid:
        freq[k] = pd.Series([fr.chosen[k] for fr in fold_results]).value_counts().to_dict()
    warns = []
    n_tr = sum(fr.test.trade_metrics["n_trades"] for fr in fold_results)
    warns.append(f"{len(folds)} folds, {n_tr} OOS trades in total")
    if n_tr < 100:
        warns.append("fewer than 100 OOS trades: out-of-sample statistics are statistically weak")
    if len(folds) < 5:
        warns.append("fewer than 5 folds: stability of chosen parameters cannot be judged")
    if any(max(v.values()) < len(folds) * 0.5 for v in freq.values()):
        warns.append("chosen parameters change fold to fold (unstable optimum)")
    warns.append("each fold starts flat: open positions are not carried across windows")
    return WalkForwardResult(fold_results, oos_eq, oos_m, table, freq, warns)


def sensitivity(runner: Runner, base: BacktestSettings, param: str, values: list, window: Window) -> pd.DataFrame:
    """One-at-a-time sweep. Run on TRAIN/VALIDATION windows only (never the OOS holdout)."""
    rows = []
    for v in values:
        r = runner.run(with_params(base, {param: v}), window)
        m, t = r.metrics, r.trade_metrics
        rows.append({param: v, "cagr_pct": m["cagr_pct"], "max_dd_pct": m["max_drawdown_pct"], "sharpe": m["sharpe"],
                     "calmar": m["calmar"], "n_trades": t["n_trades"], "net_pnl": t.get("net_pnl", 0.0)})
    return pd.DataFrame(rows)


def scale_schedule(sch: CostSchedule, factor: float) -> CostSchedule:
    """Multiply charge amounts (not GST rate / flags) by `factor` to stress costs."""
    skip = {("gst", "rate"), ("dp", "gst_applies")}
    d = json.loads(sch.model_dump_json())
    for comp, c in d["components"].items():
        for p in c["periods"]:
            p["values"] = {k: (v if (comp, k) in skip else v * factor) for k, v in p["values"].items()}
    return CostSchedule.model_validate(d)


def cost_stress(runner: Runner, base: BacktestSettings, window: Window) -> pd.DataFrame:
    """Same strategy/data under worse (or no) frictions. Row 'zero_friction' is the only honest GROSS run."""
    variants = {
        "base": (1.0, 1.0), "zero_friction": (0.0, 0.0), "charges_x2": (2.0, 1.0),
        "slippage_x2": (1.0, 2.0), "charges_x2_slippage_x3": (2.0, 3.0),
    }
    rows = []
    for name, (cf, sf) in variants.items():
        ex = base.execution.model_copy(update={
            "open_half_spread_bps": base.execution.open_half_spread_bps * sf,
            "stop_slippage_bps": base.execution.stop_slippage_bps * sf})
        s = base.model_copy(update={"execution": ex})
        cm = build_cost_model(s)
        cm = CostModel(scale_schedule(cm.schedule, cf), strict=False)
        r = runner.run(s, window, cm)
        rows.append({"variant": name, "charges_x": cf, "slippage_x": sf, "total_return_pct": r.metrics["total_return_pct"],
                     "cagr_pct": r.metrics["cagr_pct"], "max_dd_pct": r.metrics["max_drawdown_pct"],
                     "sharpe": r.metrics["sharpe"], "n_trades": r.trade_metrics["n_trades"],
                     "charges_inr": r.trade_metrics.get("total_charges", 0.0)})
    return pd.DataFrame(rows)


def regime_breakdown(result: BacktestResult, bench_close: pd.Series, sma: int = 200) -> pd.DataFrame:
    """Strategy daily returns split by benchmark regime (above/below its own SMA). Descriptive only."""
    eq = result.equity.set_index("date")["equity"]
    r = eq.pct_change().dropna()
    ma = bench_close.rolling(sma, min_periods=sma).mean()
    reg = pd.Series(np.where(bench_close > ma, "benchmark_above_sma", "benchmark_below_sma"), index=bench_close.index)
    reg[ma.isna()] = "warmup"
    reg = reg.reindex(r.index)
    rows = []
    for name, grp in r.groupby(reg):
        rows.append({"regime": name, "sessions": len(grp), "mean_daily_pct": grp.mean() * 100,
                     "compounded_pct": ((1 + grp).prod() - 1) * 100,
                     "worst_day_pct": grp.min() * 100})
    return pd.DataFrame(rows)


def bootstrap_expectancy_ci(trades: pd.DataFrame, n: int = 2000, seed: int = 11, alpha: float = 0.05) -> dict:
    """Percentile bootstrap of mean net P&L per trade. Wide interval straddling 0 => no demonstrated edge."""
    if len(trades) < 5:
        return {"n_trades": len(trades), "ci": None, "note": "too few trades"}
    rng = np.random.default_rng(seed)
    x = trades["net_pnl"].to_numpy()
    means = rng.choice(x, size=(n, len(x)), replace=True).mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return {"n_trades": len(x), "mean": float(x.mean()), "ci": (float(lo), float(hi)),
            "ci_excludes_zero": bool(lo > 0 or hi < 0)}
