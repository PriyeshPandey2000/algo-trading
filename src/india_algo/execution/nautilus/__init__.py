"""NautilusTrader adapter (pinned 1.231.0). All Nautilus imports live under this package so a future
major-version migration is localised here.

CRITICAL INVARIANT - execution timing. See docs/EXECUTION_DESIGN.md and tests/execution/.
"""

from india_algo.execution.nautilus.assumptions import ExecutionAssumptions
from india_algo.execution.nautilus.driver import EngineRun, ExecutionInvariantError, run_nautilus_backtest

__all__ = ["EngineRun", "ExecutionAssumptions", "ExecutionInvariantError", "run_nautilus_backtest"]
