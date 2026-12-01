"""Price views from raw candles + corporate actions (see docs/CORPORATE_ACTIONS_DESIGN.md).

  exec    split/bonus/demerger adjusted. Fills, stops, sizing, marks. NO dividend adjustment.
  signal  exec additionally adjusted for cash dividends (total-return style). Indicators and signals only.
  scale   exec_close / signal_close per session (= 1 / product of later dividend factors).

Dividends become `DividendEntitlement`s (cash), never price adjustments in the exec view.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from india_algo.adjustments.actions import PRICE_FACTOR_KINDS, ActionKind, CorporateAction

PRICE_COLS = ["open", "high", "low", "close"]


@dataclass(frozen=True)
class DividendEntitlement:
    symbol: str
    ex_date: date
    amount_exec: float  # per share, in TODAY's (exec) share basis
    pay_date: date | None
    price_before_ex: float  # exec close of the last session before ex_date


@dataclass
class PriceViews:
    symbol: str
    exec: pd.DataFrame
    signal: pd.DataFrame
    scale: pd.Series  # indexed by date
    dividends: list[DividendEntitlement] = field(default_factory=list)
    unapplied: list[str] = field(default_factory=list)


def build_views(
    raw: pd.DataFrame, actions: list[CorporateAction], symbol: str = "", *, apply_price_factors: bool = True
) -> PriceViews:
    """`raw` has columns date, open, high, low, close, volume. Returns both views.

    apply_price_factors=False means the provider ALREADY applied split/bonus/demerger factors to `raw` (verified):
    prices are left alone but the factors are still used to convert dividend amounts to the exec share basis."""
    for a in actions:
        bad = a.validate_complete()
        if bad:
            raise ValueError("; ".join(bad))
    raw = raw.sort_values("date").reset_index(drop=True)
    dates = pd.DatetimeIndex(raw["date"])
    price_acts = sorted((a for a in actions if a.kind in PRICE_FACTOR_KINDS), key=lambda a: a.ex_date)

    pf = pd.Series(1.0, index=dates)  # cumulative PRICE factor for each session
    vf = pd.Series(1.0, index=dates)  # cumulative VOLUME factor
    for a in price_acts if apply_price_factors else []:
        m = dates < pd.Timestamp(a.ex_date)
        pf[m] *= a.price_factor
        vf[m] *= a.volume_factor
    ex = raw.copy()
    for c in PRICE_COLS:
        ex[c] = raw[c].to_numpy() * pf.to_numpy()
    ex["volume"] = (raw["volume"].to_numpy() / vf.to_numpy()).round().astype("int64")

    divs, unapplied = [], []
    dfac = pd.Series(1.0, index=dates)  # cumulative dividend factor (signal view)
    for a in sorted((a for a in actions if a.kind is ActionKind.CASH_DIVIDEND), key=lambda a: a.ex_date):
        prior = ex[ex["date"] < pd.Timestamp(a.ex_date)]
        if prior.empty:
            unapplied.append(f"{symbol or a.symbol} dividend {a.ex_date}: no session before ex-date in data")
            continue
        # D announced in the basis of its own date -> exec basis: x price-factors of actions with ex_date >= its ex_date
        to_exec = 1.0
        for p in price_acts:
            if p.ex_date >= a.ex_date:
                to_exec *= p.price_factor
        d_exec = a.amount * to_exec
        p_cum = float(prior["close"].iloc[-1])
        if d_exec >= p_cum:
            raise ValueError(
                f"{symbol or a.symbol} dividend {a.ex_date}: amount {d_exec:.4f} >= price {p_cum:.4f} (unit mix-up?)"
            )
        delta = 1.0 - d_exec / p_cum
        dfac[dates < pd.Timestamp(a.ex_date)] *= delta
        divs.append(DividendEntitlement(a.symbol, a.ex_date, d_exec, a.pay_date, p_cum))
    sig = ex.copy()
    for c in PRICE_COLS:
        sig[c] = ex[c].to_numpy() * dfac.to_numpy()
    scale = pd.Series(1.0 / dfac.to_numpy(), index=dates, name="scale")
    return PriceViews(symbol, ex, sig, scale, divs, unapplied)


def point_in_time_views(
    raw: pd.DataFrame, actions: list[CorporateAction], as_of: pd.Timestamp, symbol: str = ""
) -> PriceViews:
    """The views a live system would hold at the close of `as_of`: data up to it and ONLY actions with ex_date <= as_of."""
    known = [a for a in actions if pd.Timestamp(a.ex_date) <= as_of]
    return build_views(raw[raw["date"] <= as_of], known, symbol)
