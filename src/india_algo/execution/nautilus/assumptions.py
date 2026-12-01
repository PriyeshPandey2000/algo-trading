"""Configurable, disclosed execution assumptions for daily-bar simulation.

Daily OHLCV CANNOT tell us the bid/ask spread, the intraday high/low sequence, queue position,
available liquidity, or the exact price of an intrabar stop execution. Everything below is an
explicit ASSUMPTION, printed in every report. Simulated fills are not historical executable prices.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ExecutionAssumptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Half-spread applied around each session's OPEN: buys fill at open*(1+h), sells (incl. gap-stop
    # exits and signal exits) at open*(1-h). Rounded to the nearest tick.
    open_half_spread_bps: float = Field(5.0, ge=0)
    # Extra adverse move applied to INTRABAR stop exits. Nautilus fills a triggered stop at the
    # trigger price (no slippage on a bar path); the ledger worsens it by this many bps.
    stop_slippage_bps: float = Field(10.0, ge=0)
    tick_size: float = Field(0.05, gt=0)
    # Order of the intraday high/low path inside a daily bar. 'fixed' = Nautilus default; 'adaptive'
    # = Nautilus's open-proximity heuristic. Long-only with close-updated protective stops is
    # insensitive to it (proved in tests/execution/test_bar_path.py); both are supported so the claim
    # stays testable.
    bar_ordering: Literal["fixed", "adaptive"] = "fixed"
    # Extra headroom when re-checking affordability at the open. Nautilus DENIES (never reduces) any order
    # it believes exceeds free cash; in the PoC a denial occurred with only ~Rs625 of headroom missing
    # (cause not fully identified), so we keep a precautionary margin. Any denial raises.
    exec_cash_buffer_pct: float = Field(0.015, ge=0, lt=0.2)
    # No partial fills are modelled (daily data has no liquidity information). Large orders are
    # instead limited upstream by RiskLimits.max_adv_participation.
    partial_fills: Literal["not_modelled"] = "not_modelled"

    def disclosure(self) -> list[str]:
        return [
            f"Open half-spread {self.open_half_spread_bps} bps (assumed; real spread unknown from daily data)",
            f"Intrabar stop-exit slippage {self.stop_slippage_bps} bps (assumed)",
            f"Tick size {self.tick_size} (prices rounded to nearest tick)",
            f"Intraday high/low path: Nautilus '{self.bar_ordering}' ordering (true sequence unknown)",
            "Stop exits fill at the stop level (+slippage) or at the open if the open gapped through; "
            "the real fill price inside a bar is unknowable from OHLC",
            "No partial fills, queue position or liquidity limits modelled; ADV-participation cap "
            "applied at sizing instead",
            "Simulated fills are NOT historical executable prices",
        ]
