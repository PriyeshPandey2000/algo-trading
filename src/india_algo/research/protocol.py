"""The full research protocol on one dataset (train -> validation -> walk-forward -> single OOS look).

  1. chronological split: train 50% | validation 25% | OOS 25% (OOS untouched until step 6)
  2. grid search on TRAIN only -> candidate parameters P
  3. run P on VALIDATION (report degradation from train; no re-selection afterwards)
  4. one-at-a-time sensitivity of each grid parameter on VALIDATION
  5. walk-forward folds over train+validation only
  6. OOS: P evaluated ONCE through the OOS guard
  7. cost stress + regime breakdown on VALIDATION (never on OOS)
No claim of profitability is made anywhere; `verdict_lines` states weaknesses explicitly.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from india_algo.backtesting.config import BacktestSettings
from india_algo.backtesting.result import BacktestResult
from india_algo.reports.builder import write_report
from india_algo.research.oos_guard import OOSGuard
from india_algo.research.splits import chronological_split, rolling_folds
from india_algo.research.walkforward import (
    OBJECTIVES,
    Runner,
    WalkForwardResult,
    bootstrap_expectancy_ci,
    cost_stress,
    parameter_grid,
    regime_breakdown,
    sensitivity,
    walk_forward,
    with_params,
)


@dataclass
class ProtocolResult:
    windows: dict
    chosen: dict
    train_result: BacktestResult
    validation_result: BacktestResult
    oos_result: BacktestResult
    oos_contaminated: bool
    sensitivities: dict[str, pd.DataFrame]
    walk_forward: WalkForwardResult
    stress: pd.DataFrame
    regimes: pd.DataFrame
    bootstrap_oos: dict
    verdict_lines: list[str]


def run_protocol(runner: Runner, base: BacktestSettings, grid: dict[str, list], *, guard: OOSGuard, now: datetime,
                 objective: str = "calmar", min_trades: int = 10, train_frac: float = 0.5, val_frac: float = 0.25,
                 wf_train_sessions: int = 504, wf_test_sessions: int = 126,
                 acknowledge_contamination: bool = False) -> ProtocolResult:
    md = runner.md
    sessions = md.sessions()
    w = chronological_split(sessions, train_frac, val_frac)
    obj = OBJECTIVES[objective]

    scored = []
    for c in parameter_grid(grid):
        r = runner.run(with_params(base, c), w["train"])
        n = r.trade_metrics["n_trades"]
        scored.append((c, obj(r) if n >= min_trades else -np.inf, r))
    chosen, _score, train_res = max(scored, key=lambda t: t[1])
    chosen_s = with_params(base, chosen)
    val_res = runner.run(chosen_s, w["validation"])
    sens = {k: sensitivity(runner, chosen_s, k, v, w["validation"]) for k, v in grid.items()}

    develop_sessions = [s for s in sessions if s <= w["validation"].end]
    folds = rolling_folds(develop_sessions, wf_train_sessions, wf_test_sessions)
    wf = walk_forward(runner, base, grid, folds, objective=objective, min_trades=min_trades)

    fingerprint = hashlib.sha256(json.dumps(sorted(md.hashes.items()) or [str(len(sessions))]).encode()).hexdigest()
    params_hash = hashlib.sha256(json.dumps(chosen, sort_keys=True).encode()).hexdigest()
    token = guard.register(f"{w['oos'].start.date()}..{w['oos'].end.date()}", fingerprint, params_hash, now=now,
                           acknowledge_contamination=acknowledge_contamination)
    oos_res = runner.run(chosen_s, w["oos"])

    stress = cost_stress(runner, chosen_s, w["validation"])
    regimes = regime_breakdown(val_res, md.benchmark["close"])
    boot = bootstrap_expectancy_ci(oos_res.trades)

    v = []
    v.append(f"Data status: {md.status.value}" + ("" if md.status.value == "VERIFIED" else " -> NOTHING BELOW IS RELIABLE"))
    tr_c, va_c, oo_c = (x.metrics["cagr_pct"] for x in (train_res, val_res, oos_res))
    v.append(f"CAGR net: train {tr_c:.1f}% | validation {va_c:.1f}% | OOS {oo_c:.1f}%")
    if va_c < 0.5 * tr_c:
        v.append("validation CAGR is less than half of train: probable over-fitting of the selected parameters")
    if oos_res.trade_metrics["n_trades"] < 30:
        v.append(f"OOS has only {oos_res.trade_metrics['n_trades']} trades: statistically meaningless")
    if boot.get("ci") and not boot["ci_excludes_zero"]:
        v.append("bootstrap 95% CI of OOS expectancy includes zero: no demonstrated edge")
    v.extend(wf.warnings)
    v.append("Universe is today's constituents (survivorship bias); sample is one market regime; no multiple-testing "
             "correction across the grid.")
    if token.contaminated:
        v.append("OOS CONTAMINATED: evaluated more than once with different parameters")
    return ProtocolResult(w, chosen, train_res, val_res, oos_res, token.contaminated, sens, wf, stress, regimes, boot, v)


def write_protocol_report(pr: ProtocolResult, outdir: str | Path, bench_close: pd.Series) -> Path:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    for name, res in (("train", pr.train_result), ("validation", pr.validation_result), ("oos", pr.oos_result)):
        write_report(res, out / name, f"{name.upper()} window", bench_close)
    pr.walk_forward.table.to_csv(out / "walk_forward_folds.csv", index=False)
    pr.walk_forward.oos_equity.rename("equity").to_csv(out / "walk_forward_oos_equity.csv")
    pr.stress.to_csv(out / "cost_stress_validation.csv", index=False)
    pr.regimes.to_csv(out / "regimes_validation.csv", index=False)
    for k, df in pr.sensitivities.items():
        df.to_csv(out / f"sensitivity_{k.replace('.', '_')}.csv", index=False)
    lines = ["# Research protocol result", "", f"Chosen parameters (selected on TRAIN only): `{json.dumps(pr.chosen)}`", "",
             "## Windows"] + [f"- {k}: {v.start.date()} .. {v.end.date()}" for k, v in pr.windows.items()]
    lines += ["", "## Weaknesses and warnings (read these first)"] + [f"- {x}" for x in pr.verdict_lines]
    lines += ["", f"## Walk-forward OOS (chained): CAGR {pr.walk_forward.oos_metrics['cagr_pct']:.1f}%, "
              f"maxDD {pr.walk_forward.oos_metrics['max_drawdown_pct']:.1f}%, "
              f"Sharpe {pr.walk_forward.oos_metrics['sharpe']:.2f}"]
    st = pr.stress.round(2)
    lines += ["", "## Cost stress (validation window)", "", "| " + " | ".join(st.columns) + " |",
              "|" + "---|" * len(st.columns)]
    lines += ["| " + " | ".join(str(v) for v in row) + " |" for row in st.itertuples(index=False)]
    p = out / "PROTOCOL.md"
    p.write_text("\n".join(lines))
    return p
