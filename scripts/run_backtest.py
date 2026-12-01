"""Run a backtest and write a report (CSV + HTML).

  python scripts/run_backtest.py --synthetic --edge          # fabricated data, labelled SYNTHETIC
  python scripts/run_backtest.py                              # stored FYERS data (needs downloaded history)

Real-data runs go through the integrity gate: until scripts/check_adjustments.py passes, the report says
UNVERIFIED and results are NOT RELIABLE.
"""

from __future__ import annotations

from pathlib import Path

from _common import base_parser, bootstrap

from india_algo.adjustments import DataStatus, GateResult
from india_algo.backtesting.config import load_backtest_settings
from india_algo.backtesting.data import MarketData, load_market_data
from india_algo.backtesting.runner import run_backtest
from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.universe import build_universe
from india_algo.reports import write_report
from india_algo.synthetic import make_market
from india_algo.timeutil import now_ist


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--backtest-config", default="config/backtest.yaml")
    p.add_argument("--synthetic", action="store_true")
    p.add_argument("--edge", action="store_true", help="synthetic only: plant post-breakout drift")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--cost-mode", choices=["current", "historical"], help="override costs.mode (current = forward-looking)")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--out", default=None)
    p.add_argument("--provider", default="fyers", help="stored data provider directory (e.g. tejhq)")
    p.add_argument("--ca-feed", default="config/corporate_actions/actions.csv",
                   help="corporate-action CSV, e.g. data/reference/tejhq_actions.csv")
    p.add_argument("--lineage", default="config/corporate_actions/lineage.csv")
    p.add_argument("--universe-from-store", action="store_true", help="trade every stored symbol of --provider")
    a = p.parse_args()
    s = bootstrap(a.config)
    bt = load_backtest_settings(a.backtest_config)
    if a.cost_mode:
        bt = bt.model_copy(update={"costs": bt.costs.model_copy(update={"mode": a.cost_mode})})
    if a.start or a.end:
        bt = bt.model_copy(update={"start": a.start or bt.start, "end": a.end or bt.end})
    if a.synthetic:
        bars, bench = make_market(25, edge=a.edge, seed=a.seed, years=5)
        md = MarketData(bars, bench, s.universe.benchmark, GateResult(DataStatus.SYNTHETIC, ["fabricated data"]),
                        universe_warning="Synthetic universe (no survivorship question applies; no real stocks).")
        name = f"synthetic_{'edge' if a.edge else 'null'}_seed{a.seed}"
    else:
        uni = build_universe(s.universe)
        store = ParquetStore(s.data.root, provider=a.provider)
        symbols = [x for x in store.symbols() if x != uni.benchmark] if a.universe_from_store else list(uni.symbols)
        ep = bt.corporate_actions.event_policy
        try:
            md = load_market_data(store, symbols, uni.benchmark, now_ist(),
                                  verification_path=s.data.reference_dir / "adjustment_verification.json",
                                  actions_path=Path("config/corporate_actions/verification_events.csv"),
                                  corporate_actions_path=Path(a.ca_feed),
                                  coverage_path=Path("config/corporate_actions/coverage.csv"),
                                  lineage_path=Path(a.lineage),
                                  universe_warning=uni.warning,
                                  research_contamination_days=ep.contamination_days if ep.enabled else None)
        except FileNotFoundError as e:
            print(f"NO DATA: {e}\nDownload history first (scripts/download_history.py) or use --synthetic.")
            return 2
        name = f"{a.provider}_universe"
    print("=" * 100, "\n", md.status.value, ":", md.gate.reasons, "\n", "=" * 100, sep="")
    r = run_backtest(md, bt)
    out = Path(a.out or f"reports/output/{name}")
    path = write_report(r, out, f"Momentum breakout - {name}", md.benchmark["close"])
    print(r.banner, "\n")
    m, t = r.metrics, r.trade_metrics
    print(f"window {m['start']}..{m['end']}  trades {t['n_trades']}  NET return {m['total_return_pct']:.1f}%  "
          f"CAGR {m['cagr_pct']:.1f}%  maxDD {m['max_drawdown_pct']:.1f}%  Sharpe {m['sharpe']:.2f}  "
          f"charges {t['total_charges']:,.0f}")
    for w in r.statistical_warnings:
        print("  warning:", w)
    print("report:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
