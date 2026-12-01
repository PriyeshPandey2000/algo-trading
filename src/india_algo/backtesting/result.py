"""Backtest result container."""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from india_algo.adjustments import DataStatus, banner_for


@dataclass
class BacktestResult:
    equity: pd.DataFrame
    trades: pd.DataFrame
    fills: pd.DataFrame
    decisions: pd.DataFrame
    open_positions: pd.DataFrame
    metrics: dict
    trade_metrics: dict
    benchmark: dict
    monthly: pd.DataFrame
    annual: pd.DataFrame
    cost_breakdown: pd.DataFrame
    cost_disclosure: list[dict]
    cost_status: str
    cost_warnings: list[str]
    cost_mode: str
    cost_unresolved: list[str]
    execution_disclosure: list[str]
    data_status: DataStatus
    data_reasons: list[str]
    universe_warning: str
    statistical_warnings: list[str]
    manifest: dict = field(default_factory=dict)
    ca_blocks: list[str] = field(default_factory=list)
    ca_policy: list[str] = field(default_factory=list)
    dividends: pd.DataFrame = field(default_factory=pd.DataFrame)
    event_report: dict = field(default_factory=dict)
    provider: str = ""
    dividend_income: float = 0.0

    @property
    def reliable(self) -> bool:
        return self.data_status is DataStatus.VERIFIED and self.cost_status == "verified"

    @property
    def banner(self) -> str:
        b = banner_for(self.data_status, self.provider or None)
        if self.cost_status != "verified":
            b += (" COSTS: the charge schedule is NOT fully verified (pending, extrapolated or open-issue rates; see "
                  "cost disclosure); net returns may be misstated.")
        return b
