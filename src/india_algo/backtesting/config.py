"""Validated backtest configuration (all strategy/risk/execution parameters are configurable)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from india_algo.execution.nautilus.assumptions import ExecutionAssumptions
from india_algo.risk.allocator import RiskLimits
from india_algo.strategies.momentum_breakout import MomentumBreakoutParams


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RiskConfig(_Strict):
    risk_per_trade: float = Field(0.005, gt=0, le=0.05)
    max_positions: int = Field(10, ge=1)
    max_exposure_pct: float = Field(1.0, gt=0, le=1.0)
    max_position_pct: float = Field(0.25, gt=0, le=1.0)
    cash_buffer_pct: float = Field(0.01, ge=0, lt=1)
    gap_buffer_pct: float = Field(0.02, ge=0, lt=1)
    max_adv_participation: float | None = Field(0.05, gt=0, le=1)

    def to_limits(self) -> RiskLimits:
        return RiskLimits(**self.model_dump())


class CostConfig(_Strict):
    schedule_path: Path = Path("config/costs/india_equity.yaml")
    strict: bool = False  # True: refuse pending / extrapolated / open-issue charge rates
    # 'current'    FORWARD-LOOKING: the schedule in force on `as_of` is applied to every trade date, because future
    #              trading will pay today's costs. Never presented as historical truth.
    # 'historical' each trade is charged the rate in force on its own date (extrapolation flagged).
    mode: Literal["current", "historical"] = "current"
    as_of: date = date(2026, 12, 1)


class EventPolicyConfig(_Strict):
    """Conservative demerger handling for research runs (adjustments/event_policy.py). Off by default.

    When enabled: demergers are NEVER price-adjusted; entries are excluded from `entry_block_before_sessions` before an event
    until `warmup_sessions` fresh sessions exist after it; indicators restart at the event; and the coverage-attestation
    requirement is waived for ENTRY ELIGIBILITY ONLY (the data gate and its UNVERIFIED label are not touched). Other
    exclusions (unexplained jumps, incomplete split/bonus records, unresolved lineage, missing sessions) stay in force, each
    for `contamination_days` calendar days."""

    enabled: bool = False
    entry_block_before_sessions: int = Field(5, ge=1)
    warmup_sessions: int = Field(50, ge=1)
    contamination_days: int = Field(100, ge=0)


class CorporateActionSettings(_Strict):
    """See docs/CORPORATE_ACTIONS_DESIGN.md."""

    dividend_payment_lag_days: int = Field(30, ge=0, le=120)  # used when an action has no pay_date
    dividend_withholding_pct: float = Field(0.0, ge=0, lt=1)  # TDS not modelled by default (disclosed)
    guard_sessions: int = Field(2, ge=1)
    entry_block_sessions: int = Field(5, ge=1)
    assumed_notice_days: int = Field(7, ge=0)
    adjust_stops_for_dividends: bool = True  # lower stops by the dividend so the ex-date drop is not a false stop
    event_policy: EventPolicyConfig = EventPolicyConfig()


class BacktestSettings(_Strict):
    initial_cash: float = Field(1_000_000.0, gt=0)
    start: date | None = None
    end: date | None = None
    risk_free_annual: float = Field(0.0, ge=0, lt=0.5)
    strategy: MomentumBreakoutParams = MomentumBreakoutParams()
    risk: RiskConfig = RiskConfig()
    execution: ExecutionAssumptions = ExecutionAssumptions()
    costs: CostConfig = CostConfig()
    corporate_actions: CorporateActionSettings = CorporateActionSettings()


def load_backtest_settings(path: str | Path = "config/backtest.yaml") -> BacktestSettings:
    return BacktestSettings.model_validate(yaml.safe_load(Path(path).read_text()) or {})
