"""Momentum breakout (research hypothesis - NOT a proven edge). All parameters configurable.

ENTRY (evaluated on the close of day T, executed at the open of T+1):
  close > SMA(sma_period)
  AND close > highest high of the previous breakout_lookback sessions (excludes today)
  AND volume > volume_mult * mean volume of the previous volume_lookback sessions
  AND benchmark close > benchmark SMA(market_sma_period) on the same day

EXIT (decided at a close, executed at the next open, unless the stop fires first intraday):
  close < lowest low of the previous exit_lookback sessions   -> BREAKDOWN
  bars held >= max_hold_bars                                  -> TIME
  stop (ATR initial, optional ATR trailing off the highest close) is a resting order, see execution.

RANKING when several stocks signal on the same day (limited cash/slots):
  1. higher score first, where score is `rank_by`:
       roc            close / close[rank_lookback sessions ago] - 1      (default)
       volume_ratio   volume / prior mean volume
       breakout_atr   (close - prior breakout high) / ATR
  2. ties: higher volume_ratio, then symbol A->Z (deterministic).
Defaults are untuned placeholders, not recommendations.
"""

from __future__ import annotations

import math
from typing import Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from india_algo.strategies import indicators as ind
from india_algo.strategies.base import Candidate, PositionView


class MomentumBreakoutParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sma_period: int = Field(50, ge=2)
    breakout_lookback: int = Field(20, ge=2)
    volume_lookback: int = Field(20, ge=2)
    volume_mult: float = Field(1.5, gt=0)
    atr_period: int = Field(14, ge=2)
    market_sma_period: int = Field(50, ge=2)
    stop_atr_mult: float = Field(2.0, gt=0)
    trail_atr_mult: float | None = Field(3.0, gt=0)  # None disables trailing
    exit_lookback: int = Field(20, ge=2)
    max_hold_bars: int | None = Field(60, ge=1)  # None disables time exit
    rank_by: Literal["roc", "volume_ratio", "breakout_atr"] = "roc"
    rank_lookback: int = Field(60, ge=1)

    @property
    def warmup_bars(self) -> int:
        return max(
            self.sma_period,
            self.breakout_lookback,
            self.volume_lookback + 1,
            self.atr_period,
            self.exit_lookback,
            self.rank_lookback,
        )


def compute_features(
    df: pd.DataFrame, bench_ok: pd.Series, p: MomentumBreakoutParams, scale: pd.Series | None = None
) -> pd.DataFrame:
    """Per-symbol feature frame indexed by date. Causal by construction (see indicators).

    `df` is the SIGNAL view (total-return adjusted). `scale` = exec_close / signal_close converts price-denominated
    outputs (ref_close, ATR) to EXEC units at the decision close; None means the views coincide (scale 1).
    """
    c, h, lo, v = df["close"], df["high"], df["low"], df["volume"].astype(float)
    f = pd.DataFrame(index=df.index)
    f["close"] = c
    f["scale"] = 1.0 if scale is None else scale.reindex(df.index).fillna(1.0)
    f["sma"] = ind.sma(c, p.sma_period)
    f["atr"] = ind.wilder_atr(h, lo, c, p.atr_period)
    f["prior_high"] = ind.prior_max(h, p.breakout_lookback)
    f["prior_low"] = ind.prior_min(lo, p.exit_lookback)
    f["prior_vol"] = ind.prior_mean(v, p.volume_lookback)
    f["vol_ratio"] = v / f["prior_vol"]
    f["market_ok"] = bench_ok.reindex(df.index).fillna(False).astype(bool)
    f["entry"] = (
        (c > f["sma"])
        & (c > f["prior_high"])
        & (f["vol_ratio"] > p.volume_mult)
        & f["market_ok"]
        & f["atr"].notna()
        & (f["atr"] > 0)
    )
    f["exit_break"] = (c < f["prior_low"]).fillna(False)
    if p.rank_by == "roc":
        f["score"] = c / c.shift(p.rank_lookback) - 1
    elif p.rank_by == "volume_ratio":
        f["score"] = f["vol_ratio"]
    else:
        f["score"] = (c - f["prior_high"]) / f["atr"]
    f["adv"] = f["prior_vol"]
    return f


def market_filter(benchmark: pd.DataFrame, period: int) -> pd.Series:
    """True on days where the benchmark closes above its own SMA(period). NaN warm-up -> False."""
    close = benchmark["close"]
    return (close > ind.sma(close, period)).fillna(False)


class MomentumBreakout:
    name = "momentum_breakout"

    def __init__(
        self,
        params: MomentumBreakoutParams,
        bars: dict[str, pd.DataFrame],
        benchmark: pd.DataFrame,
        exec_bars: dict[str, pd.DataFrame] | None = None,
        reset_dates: dict[str, list[pd.Timestamp]] | None = None,
        reset_warmup: int = 50,
    ) -> None:
        """`bars` = SIGNAL view. `exec_bars` (optional) = EXEC view; when given, candidates/stops are in exec units.

        `reset_dates` (symbol -> event dates): the symbol's indicators RESTART at each date (features are computed per
        segment, so nothing before the event feeds anything after it) and no entry signal is produced until `reset_warmup`
        sessions of the new segment exist (the signal session included). See adjustments/event_policy.py."""
        self.p = params
        ok = market_filter(benchmark, params.market_sma_period)
        self.features = {}
        for s, df in bars.items():
            scale = (exec_bars[s]["close"] / df["close"]) if exec_bars is not None and s in exec_bars else None
            cuts = sorted({pd.Timestamp(d) for d in (reset_dates or {}).get(s, [])})
            if not cuts:
                self.features[s] = compute_features(df, ok, params, scale)
                continue
            starts = [0] + [int(df.index.searchsorted(c)) for c in cuts]          # first row on/after each event
            starts = sorted({i for i in starts if i < len(df)})
            parts = []
            for k, a in enumerate(starts):
                b = starts[k + 1] if k + 1 < len(starts) else len(df)
                f = compute_features(df.iloc[a:b], ok, params, None if scale is None else scale.iloc[a:b])
                if a > 0:                                                         # post-event segment: fresh warm-up
                    f.loc[f.index[: max(reset_warmup - 1, 0)], "entry"] = False
                parts.append(f)
            self.features[s] = pd.concat(parts)
        by_day: dict[pd.Timestamp, list[tuple[float, float, str, float, float]]] = {}
        for sym, f in self.features.items():
            hit = f[f["entry"]]
            for day, r in hit.iterrows():
                score = r["score"] if not math.isnan(r["score"]) else -math.inf
                by_day.setdefault(day, []).append(
                    (score, r["vol_ratio"], sym, r["atr"] * r["scale"], r["close"] * r["scale"])
                )
        self._cands: dict[pd.Timestamp, list[Candidate]] = {}
        for day, rows in by_day.items():
            rows.sort(key=lambda t: (-t[0], -t[1], t[2]))
            self._cands[day] = [Candidate(sym, sc, atr, cl) for sc, _vr, sym, atr, cl in rows]

    def candidates(self, day: pd.Timestamp) -> list[Candidate]:
        return list(self._cands.get(day, []))

    def atr_on(self, symbol: str, day: pd.Timestamp) -> float | None:
        f = self.features.get(symbol)
        if f is None or day not in f.index:
            return None
        v = f.at[day, "atr"]
        return None if math.isnan(v) else float(v) * float(f.at[day, "scale"])  # exec units

    def adv_on(self, symbol: str, day: pd.Timestamp) -> float | None:
        f = self.features.get(symbol)
        if f is None or day not in f.index:
            return None
        v = f.at[day, "adv"]
        return None if math.isnan(v) else float(v)

    def exit_reason(self, day: pd.Timestamp, pos: PositionView) -> str | None:
        f = self.features.get(pos.symbol)
        if f is not None and day in f.index and bool(f.at[day, "exit_break"]):
            return "BREAKDOWN"
        if self.p.max_hold_bars is not None and pos.bars_held >= self.p.max_hold_bars:
            return "TIME"
        return None

    def initial_stop(self, fill_price: float, atr: float) -> float:
        return fill_price - self.p.stop_atr_mult * atr

    def next_stop(self, day: pd.Timestamp, pos: PositionView, close: float) -> float:
        if self.p.trail_atr_mult is None:
            return pos.stop
        atr = self.atr_on(pos.symbol, day)
        if atr is None:
            return pos.stop
        hc = max(pos.highest_close, close)
        return max(pos.stop, hc - self.p.trail_atr_mult * atr)
