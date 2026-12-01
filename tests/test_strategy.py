"""Indicators and momentum-breakout signals; no look-ahead."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from india_algo.strategies import MomentumBreakout, MomentumBreakoutParams, PositionView, ScriptedStrategy
from india_algo.strategies import indicators as ind
from india_algo.strategies.momentum_breakout import compute_features, market_filter

IDX = pd.bdate_range("2024-01-01", periods=40)


def test_wilder_atr_by_hand():
    h = pd.Series([10, 11, 12, 13], dtype=float)
    lo = pd.Series([8, 9, 10, 10], dtype=float)
    c = pd.Series([9, 10, 11, 12], dtype=float)
    atr = ind.wilder_atr(h, lo, c, 3)
    # TR = [2, 2, 2, 3]; seed = mean(2,2,2) = 2; next = (2*2 + 3)/3
    assert atr.iloc[:2].isna().all() and atr.iloc[2] == 2.0 and atr.iloc[3] == pytest.approx(7 / 3)


def test_true_range_uses_gap_from_previous_close():
    h, lo, c = pd.Series([10.0, 20.0]), pd.Series([9.0, 19.0]), pd.Series([9.5, 19.5])
    assert ind.true_range(h, lo, c).iloc[1] == 10.5          # |high - prev close| beats high-low (1.0)


def test_prior_windows_exclude_the_current_bar():
    s = pd.Series([1.0, 2, 3, 10, 4])
    assert ind.prior_max(s, 3).iloc[3] == 3.0                # max of rows 0..2, NOT including the 10
    assert ind.prior_min(s, 3).iloc[3] == 1.0
    assert ind.prior_mean(s, 3).iloc[3] == 2.0
    assert ind.prior_max(s, 3).iloc[:3].isna().all()


def small_params(**kw):
    base = dict(sma_period=5, breakout_lookback=3, volume_lookback=3, atr_period=3, market_sma_period=3,
                exit_lookback=3, rank_lookback=2, max_hold_bars=None)
    base.update(kw)
    return MomentumBreakoutParams(**base)


def bars_with_breakout(day=15, vol_mult=3.0, close_jump=5.0, base=100.0):
    n = 25
    df = pd.DataFrame({"open": base, "high": base + 1, "low": base - 1, "close": base, "volume": 100}, index=IDX[:n])
    df.loc[IDX[day], ["close", "high"]] = [base + close_jump, base + close_jump + 0.5]
    df.loc[IDX[day], "volume"] = int(100 * vol_mult)
    return df


def rising_bench(n=25, up=True):
    c = np.linspace(100, 130, n) if up else np.linspace(130, 100, n)
    return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 0}, index=IDX[:n])


def test_entry_requires_all_four_conditions():
    p = small_params()
    d = IDX[15]
    ok = MomentumBreakout(p, {"X": bars_with_breakout()}, rising_bench())
    assert [c.symbol for c in ok.candidates(d)] == ["X"]
    # 1) volume not high enough (1.5x rule): 1.4x fails, 1.6x passes
    assert MomentumBreakout(p, {"X": bars_with_breakout(vol_mult=1.4)}, rising_bench()).candidates(d) == []
    assert MomentumBreakout(p, {"X": bars_with_breakout(vol_mult=1.6)}, rising_bench()).candidates(d) != []
    # 2) no breakout above previous 20(3)-day high (high 101): close 100.9 does not break
    assert MomentumBreakout(p, {"X": bars_with_breakout(close_jump=0.9)}, rising_bench()).candidates(d) == []
    # 3) market trend filter negative
    assert MomentumBreakout(p, {"X": bars_with_breakout()}, rising_bench(up=False)).candidates(d) == []


def test_entry_requires_close_above_sma():
    p = small_params(sma_period=5)
    df = bars_with_breakout(day=15, close_jump=5.0)
    df.loc[IDX[10:15], "close"] = 140.0          # inflate SMA above the breakout close, keep highs low
    mb = MomentumBreakout(p, {"X": df}, rising_bench())
    f = mb.features["X"]
    assert f.at[IDX[15], "close"] < f.at[IDX[15], "sma"]
    assert mb.candidates(IDX[15]) == []


def test_ranking_by_roc_then_volume_then_symbol():
    p = small_params(rank_lookback=2)
    a, b = bars_with_breakout(close_jump=5.0), bars_with_breakout(close_jump=9.0)
    mb = MomentumBreakout(p, {"A": a, "B": b}, rising_bench())
    assert [c.symbol for c in mb.candidates(IDX[15])] == ["B", "A"]               # bigger 2-day ROC first
    same = MomentumBreakout(p, {"B": a.copy(), "A": a.copy()}, rising_bench())
    assert [c.symbol for c in same.candidates(IDX[15])] == ["A", "B"]              # full tie -> symbol A..Z
    vr = MomentumBreakout(small_params(rank_by="volume_ratio"),
                          {"A": bars_with_breakout(vol_mult=2.0), "B": bars_with_breakout(vol_mult=5.0)}, rising_bench())
    assert [c.symbol for c in vr.candidates(IDX[15])] == ["B", "A"]


def pos(sym="X", qty=10, entry=100.0, stop=96.0, hc=100.0, held=1, atr=2.0):
    return PositionView(sym, qty, entry, IDX[10], stop, 96.0, hc, held, atr)


def test_exit_breakdown_and_time_and_stops():
    p = small_params(max_hold_bars=5, trail_atr_mult=3.0, stop_atr_mult=2.0)
    df = bars_with_breakout()
    df.loc[IDX[20], ["close", "low"]] = [90.0, 89.0]                                # closes below prior 3-day low (99)
    mb = MomentumBreakout(p, {"X": df}, rising_bench())
    assert mb.exit_reason(IDX[20], pos()) == "BREAKDOWN"
    assert mb.exit_reason(IDX[21], pos(held=5)) == "TIME" and mb.exit_reason(IDX[22], pos(held=4)) is None
    assert mb.initial_stop(100.0, 2.0) == 96.0
    atr = mb.atr_on("X", IDX[16])
    assert mb.next_stop(IDX[16], pos(stop=96.0), 110.0) == pytest.approx(110.0 - 3.0 * atr)
    assert mb.next_stop(IDX[16], pos(stop=105.0), 100.0) == 105.0                 # stops never move down
    off = MomentumBreakout(small_params(trail_atr_mult=None), {"X": df}, rising_bench())
    assert off.next_stop(IDX[16], pos(stop=96.0), 120.0) == 96.0


def test_signals_are_causal_future_rows_cannot_change_past_features():
    p = small_params()
    df, ok = bars_with_breakout(), pd.Series(True, index=IDX[:25])
    base = compute_features(df, ok, p)
    mut = df.copy()
    mut.iloc[16:, :4] *= 7.0
    mut.iloc[16:, 4] *= 9
    changed = compute_features(mut, ok, p)
    pd.testing.assert_frame_equal(base.iloc[:16], changed.iloc[:16])


def test_warmup_rows_never_signal_and_market_filter_nan_is_false():
    p = MomentumBreakoutParams()
    bars, bench = {"X": bars_with_breakout()}, rising_bench()
    mb = MomentumBreakout(p, bars, bench)
    assert not mb.features["X"]["entry"].any()
    assert market_filter(bench, 50).sum() == 0


def test_params_validation_and_warmup():
    with pytest.raises(ValidationError):
        MomentumBreakoutParams(volume_mult=0)
    with pytest.raises(ValidationError):
        MomentumBreakoutParams(unknown=1)
    assert MomentumBreakoutParams().warmup_bars == 60
    assert math.isclose(MomentumBreakoutParams().volume_mult, 1.5)


def test_scripted_strategy_contract():
    closes = {"A": pd.Series([100.0, 101.0], index=IDX[:2])}
    s = ScriptedStrategy({IDX[0]: ["A"]}, {"A": 2.0}, closes, exits={("A", IDX[1]): "X"}, max_hold=3)
    c = s.candidates(IDX[0])[0]
    assert (c.symbol, c.atr, c.ref_close) == ("A", 2.0, 100.0)
    assert s.exit_reason(IDX[1], pos("A")) == "X" and s.exit_reason(IDX[2], pos("A", held=3)) == "TIME"
