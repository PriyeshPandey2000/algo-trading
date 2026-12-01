"""Full research protocol (train/validation/walk-forward/single OOS look/cost stress).

  python scripts/run_walkforward.py --synthetic --edge     # demo on fabricated data
  python scripts/run_walkforward.py                         # stored FYERS data (gate applies)
The OOS window is evaluated ONCE per parameter set; a second look with other parameters raises.
"""

from __future__ import annotations

from pathlib import Path

from _common import base_parser, bootstrap

from india_algo.adjustments import DataStatus, GateResult
from india_algo.backtesting.config import load_backtest_settings
from india_algo.backtesting.data import MarketData, load_market_data
from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.universe import build_universe
from india_algo.research.oos_guard import OOSGuard
from india_algo.research.protocol import run_protocol, write_protocol_report
from india_algo.research.walkforward import Runner
from india_algo.synthetic import make_market
from india_algo.timeutil import now_ist

GRID = {"strategy.stop_atr_mult": [1.5, 2.0, 3.0], "strategy.trail_atr_mult": [2.0, 3.0, 4.0]}


def main() -> int:
    p = base_parser(__doc__ or "")
    p.add_argument("--backtest-config", default="config/backtest.yaml")
    p.add_argument("--synthetic", action="store_true")
    p.add_argument("--edge", action="store_true")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--acknowledge-contamination", action="store_true")
    p.add_argument("--out", default=None)
    a = p.parse_args()
    s = bootstrap(a.config)
    bt = load_backtest_settings(a.backtest_config)
    if a.synthetic:
        bars, bench = make_market(25, edge=a.edge, seed=a.seed, years=6)
        md = MarketData(bars, bench, s.universe.benchmark, GateResult(DataStatus.SYNTHETIC, ["fabricated data"]),
                        universe_warning="Synthetic universe.")
        name = f"wf_synthetic_{'edge' if a.edge else 'null'}_seed{a.seed}"
    else:
        uni = build_universe(s.universe)
        try:
            md = load_market_data(ParquetStore(s.data.root), list(uni.symbols), uni.benchmark, now_ist(),
                                  verification_path=s.data.reference_dir / "adjustment_verification.json",
                                  actions_path=Path("config/corporate_actions/verification_events.csv"),
                                  corporate_actions_path=Path("config/corporate_actions/actions.csv"),
                                  coverage_path=Path("config/corporate_actions/coverage.csv"),
                                  lineage_path=Path("config/corporate_actions/lineage.csv"),
                                  universe_warning=uni.warning)
        except FileNotFoundError as e:
            print(f"NO DATA: {e}\nDownload history first (scripts/download_history.py) or use --synthetic.")
            return 2
        name = "wf_fyers_universe"
    print(md.status.value, md.gate.reasons)
    pr = run_protocol(Runner(md), bt, GRID, guard=OOSGuard(Path("reports/output/oos_ledger.json")), now=now_ist(),
                      acknowledge_contamination=a.acknowledge_contamination)
    path = write_protocol_report(pr, Path(a.out or f"reports/output/{name}"), md.benchmark["close"])
    print("\n".join(pr.verdict_lines))
    print("report:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
