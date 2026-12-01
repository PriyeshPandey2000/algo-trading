"""Risk-based sizing and capital allocation for same-day simultaneous signals.

Owner of: position sizing, cash buffers, exposure limits, slot limits and signal ranking order.
(Nautilus only simulates order lifecycle/matching; it never decides quantity.)

Algorithm for the candidates of day T (already ranked best-first by the strategy):
  for each candidate, in order:
    skip if already held / pending
    reject MAX_POSITIONS if open + pending + accepted-today >= max_positions
    stop distance  d = ref_close - strategy.initial_stop(ref_close, atr)          (must be > 0)
    q_risk   = floor(equity * risk_per_trade / d)
    q_pos    = floor(equity * max_position_pct / ref_close)
    q_exp    = floor((equity*max_exposure_pct - exposure_now - reserved_exposure) / (ref_close*(1+gap)))
    q_cash   = floor((cash - reserved - equity*cash_buffer_pct) / (ref_close*(1+gap)*(1+cost_rate)))
    q_adv    = floor(max_adv_participation * prior-20d mean volume)        (if configured)
    qty = min(all); the constraint that bound is recorded; qty < 1 => rejected with that reason.
  Reservation uses ref_close*(1+gap) because the real fill is the NEXT open (unknown at T);
  the execution layer re-checks actual affordability at the open and never exceeds cash.
No leverage: cash can never go below zero by construction.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

from india_algo.strategies.base import Candidate, Strategy


@dataclass(frozen=True)
class RiskLimits:
    risk_per_trade: float = 0.005
    max_positions: int = 10
    max_exposure_pct: float = 1.0          # of equity; <=1.0 means no leverage
    max_position_pct: float = 0.25
    cash_buffer_pct: float = 0.01          # of equity, always left unspent
    gap_buffer_pct: float = 0.02           # allowance for the next open being above the signal close
    max_adv_participation: float | None = 0.05

    def __post_init__(self) -> None:
        if not 0 < self.risk_per_trade <= 0.05:
            raise ValueError("risk_per_trade must be in (0, 5%]")
        if self.max_positions < 1 or not 0 < self.max_exposure_pct <= 1.0:
            raise ValueError("max_positions>=1 and 0<max_exposure_pct<=1 (no leverage)")
        if not 0 < self.max_position_pct <= 1.0 or not 0 <= self.cash_buffer_pct < 1:
            raise ValueError("invalid position/cash-buffer limits")


@dataclass(frozen=True)
class Snapshot:
    day: pd.Timestamp
    equity: float
    cash: float
    exposure: float                        # market value of open positions
    n_open: int                            # includes positions with a pending exit
    held: frozenset[str]
    pending_reserved: dict[str, float] = field(default_factory=dict)   # symbol -> reserved cash


@dataclass(frozen=True)
class EntryIntent:
    symbol: str
    qty: int
    atr: float
    ref_close: float
    reserved_cash: float
    score: float
    binding: str                           # which limit determined qty


@dataclass(frozen=True)
class Rejection:
    symbol: str
    reason: str
    detail: str = ""


def allocate(
    candidates: list[Candidate],
    snap: Snapshot,
    limits: RiskLimits,
    strategy: Strategy,
    cost_rate: float,
    adv_lookup: Callable[[str], float | None] = lambda s: None,
) -> tuple[list[EntryIntent], list[Rejection]]:
    intents: list[EntryIntent] = []
    rejects: list[Rejection] = []
    reserved = dict(snap.pending_reserved)
    slots_used = snap.n_open + len(reserved)
    reserved_total = sum(reserved.values())
    equity = snap.equity
    for c in candidates:
        if c.symbol in snap.held or c.symbol in reserved:
            continue
        if slots_used >= limits.max_positions:
            rejects.append(Rejection(c.symbol, "MAX_POSITIONS", f"{slots_used}/{limits.max_positions}"))
            continue
        dist = c.ref_close - strategy.initial_stop(c.ref_close, c.atr)
        if dist <= 0 or c.ref_close <= 0:
            rejects.append(Rejection(c.symbol, "BAD_STOP_DISTANCE", f"dist={dist}"))
            continue
        px_res = c.ref_close * (1 + limits.gap_buffer_pct)
        caps = {
            "RISK": math.floor(equity * limits.risk_per_trade / dist),
            "MAX_POSITION_PCT": math.floor(equity * limits.max_position_pct / c.ref_close),
            "EXPOSURE": math.floor(
                (equity * limits.max_exposure_pct - snap.exposure - reserved_total) / px_res),
            "CASH": math.floor(
                (snap.cash - reserved_total - equity * limits.cash_buffer_pct)
                / (px_res * (1 + cost_rate))),
        }
        adv = adv_lookup(c.symbol)
        if limits.max_adv_participation is not None and adv is not None:
            caps["ADV_PARTICIPATION"] = math.floor(limits.max_adv_participation * adv)
        binding = min(caps, key=lambda k: caps[k])
        qty = caps[binding]
        if qty < 1:
            rejects.append(Rejection(c.symbol, f"ZERO_QTY_{binding}", str(caps)))
            continue
        res = qty * px_res * (1 + cost_rate)
        intents.append(EntryIntent(c.symbol, qty, c.atr, c.ref_close, res, c.score, binding))
        reserved[c.symbol] = res
        reserved_total += res
        slots_used += 1
    return intents, rejects
