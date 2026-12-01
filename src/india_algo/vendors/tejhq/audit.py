"""Audit of vendor data against official sources. Pure functions on DataFrames (testable with synthetic fixtures).

What this CAN establish: calendar completeness vs the official NSE index calendar; each split/bonus factor vs the observed
close-to-close move on the ex-date; unexplained large moves; ticker reuse. What it CANNOT: that the vendor's action list is
complete in an exchange-attested sense (NSE's own action feed blocks scripted access).
Derived coverage is therefore EVIDENCE,
written to data/reference/, never auto-accepted into config/.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from india_algo.adjustments.actions import ActionKind, CorporateAction
from india_algo.adjustments.coverage import CoverageRecord
from india_algo.vendors.tejhq.actions import ConvertedActions, UnmodelledAction


# ---- 1. session completeness vs official calendar --------------------------------------------------
def session_audit(frames: dict[str, pd.DataFrame], calendar: pd.DatetimeIndex) -> pd.DataFrame:
    """Per symbol: official sessions inside its own [first, last] range it lacks, plus vendor dates outside the calendar."""
    rows = []
    cal = pd.DatetimeIndex(calendar)
    for sym, df in frames.items():
        d = pd.DatetimeIndex(df["date"])
        lo, hi = d.min(), d.max()
        expect = cal[(cal >= lo) & (cal <= hi)]
        missing = expect.difference(d)
        extra = d.difference(cal)
        rows.append(
            {
                "symbol": sym,
                "first": lo.date(),
                "last": hi.date(),
                "rows": len(d),
                "calendar_sessions": len(expect),
                "missing": len(missing),
                "missing_ratio": len(missing) / max(len(expect), 1),
                "extra_not_in_calendar": len(extra),
                "missing_dates": ",".join(x.strftime("%Y-%m-%d") for x in missing[:8]),
            }
        )
    return pd.DataFrame(rows)


# ---- 2. corporate-action factor vs observed price move -----------------------------------------------
@dataclass
class ActionCheck:
    symbol: str
    ex_date: date
    kind: str
    expected_factor: float | None
    observed_ratio: float | None
    z: float | None
    verdict: str  # CONSISTENT | INCONSISTENT | NO_DATA | NOT_CHECKED
    detail: str = ""


def _prev_session_close(df: pd.DataFrame, ex: pd.Timestamp):
    before = df[df["date"] < ex]
    on = df[df["date"] >= ex]
    if before.empty or on.empty:
        return None
    return (
        float(before["close"].iloc[-1]),
        float(on["close"].iloc[0]),
        on["date"].iloc[0],
        float(before["close"].pct_change().tail(60).std() or 0.02),
    )


def check_actions(
    frames: dict[str, pd.DataFrame], actions: list[CorporateAction], min_sigma: float = 0.03
) -> list[ActionCheck]:
    """SPLIT/BONUS: |ln(observed/expected)| must be within ~3 sigma of the stock's daily move (floor min_sigma*3)."""
    out = []
    groups: dict[tuple[str, object], list[CorporateAction]] = {}
    for a in actions:
        if a.kind in (ActionKind.SPLIT, ActionKind.BONUS):
            groups.setdefault((a.symbol, a.ex_date), []).append(a)  # same-day split+bonus act on the price together
    for (sym, ex), grp in groups.items():
        kind = "+".join(sorted(g.kind.value for g in grp))
        bad = [d for g in grp for d in g.validate_complete()]
        df = frames.get(sym)
        if df is None or bad:
            out.append(ActionCheck(sym, ex, kind, None, None, None, "NOT_CHECKED", "; ".join(bad) or "no data"))
            continue
        got = _prev_session_close(df, pd.Timestamp(ex))
        if got is None:
            out.append(ActionCheck(sym, ex, kind, None, None, None, "NO_DATA", "series does not span the ex-date"))
            continue
        factor = float(np.prod([g.price_factor for g in grp]))
        prev, first_on, first_day, sigma = got
        r = first_on / prev
        z = float(np.log(r / factor))
        tol = 3 * max(sigma, min_sigma)
        gap = (first_day - pd.Timestamp(ex)).days
        ok = abs(z) <= tol and gap <= 5
        out.append(
            ActionCheck(
                sym,
                ex,
                kind,
                factor,
                r,
                z,
                "CONSISTENT" if ok else "INCONSISTENT",
                f"observed {r:.4f} vs expected {factor:.4f}; |ln err| {abs(z):.3f} vs tol {tol:.3f}",
            )
        )
    return out


def bonus_convention_votes(frames, bonuses: pd.DataFrame) -> dict[str, int]:
    """Which reading of 'num:den' explains observed ex-date moves better: num=bonus,den=held (used) or the reverse."""
    used = alt = 0
    for r in bonuses.itertuples():
        df = frames.get(f"NSE:{r.symbol}-EQ")
        if df is None or not (r.ratio_num > 0 and r.ratio_den > 0):
            continue
        got = _prev_session_close(df, r.ex_date)
        if got is None:
            continue
        obs = np.log(got[1] / got[0])
        f_used = r.ratio_den / (r.ratio_den + r.ratio_num)
        f_alt = r.ratio_num / (r.ratio_den + r.ratio_num)
        if abs(f_used - f_alt) < 1e-9:
            continue
        if abs(obs - np.log(f_used)) < abs(obs - np.log(f_alt)):
            used += 1
        else:
            alt += 1
    return {"num_is_bonus_den_is_held": used, "reverse": alt}


# ---- 3. unexplained moves, unmodelled actions, ticker reuse ---------------------------------------------
def large_moves(frames: dict[str, pd.DataFrame], threshold: float) -> pd.DataFrame:
    rows = []
    for sym, df in frames.items():
        r = df["close"].pct_change()
        gap = df["date"].diff().dt.days
        for i in np.flatnonzero(r.abs().to_numpy() > threshold):
            rows.append(
                {"symbol": sym, "date": df["date"].iloc[i].date(), "move": float(r.iloc[i]), "gap_days": int(gap.iloc[i])}
            )
    return pd.DataFrame(rows, columns=["symbol", "date", "move", "gap_days"])


def unexplained_moves(
    moves: pd.DataFrame, all_action_dates: dict[str, list[pd.Timestamp]], tolerance_days: int = 4, halt_gap_days: int = 20
) -> pd.DataFrame:
    """Moves with no action within `tolerance_days` and not just a gap after a long trading halt."""
    keep = []
    for i, r in enumerate(moves.itertuples(index=False)):
        near = any(abs((pd.Timestamp(r.date) - d).days) <= tolerance_days for d in all_action_dates.get(r.symbol, []))
        if not near and r.gap_days <= halt_gap_days:
            keep.append(i)
    return moves.iloc[keep].reset_index(drop=True)


def unmodelled_effects(frames, unmodelled: list[UnmodelledAction], threshold: float = 0.05) -> pd.DataFrame:
    rows = []
    for u in unmodelled:
        df = frames.get(u.symbol)
        got = None if df is None else _prev_session_close(df, u.ex_date)
        move = None if got is None else got[1] / got[0] - 1
        rows.append(
            {
                "symbol": u.symbol,
                "ex_date": u.ex_date.date(),
                "kind": u.kind,
                "move": move,
                "raw_subject": u.raw_subject,
                "visible_effect": move is not None and abs(move) > threshold,
            }
        )
    return pd.DataFrame(rows, columns=["symbol", "ex_date", "kind", "move", "raw_subject", "visible_effect"])


def ticker_reuse(raw_all: pd.DataFrame, max_gap_days: int = 30) -> pd.DataFrame:
    """Symbols whose ISIN changes with a gap > max_gap_days: possibly a different company (treated as a new one)."""
    rows = []
    for sym, g in raw_all.dropna(subset=["isin"]).groupby("symbol"):
        iv = g.groupby("isin")["date"].agg(["min", "max"]).sort_values("min")
        for (a, ra), (b, rb) in zip(iv.iterrows(), list(iv.iterrows())[1:], strict=False):
            gap = (rb["min"] - ra["max"]).days
            if gap > max_gap_days:
                rows.append({"symbol": sym, "isin_old": a, "isin_new": b, "gap_days": gap})
    return pd.DataFrame(rows, columns=["symbol", "isin_old", "isin_new", "gap_days"])


# ---- 4. evidence-based coverage ------------------------------------------------------------------------------
@dataclass
class Problem:
    symbol: str
    event_date: date
    code: str
    detail: str
    end_date: date | None = None  # period problem (series gap): blocked to end_date + contamination


def series_gaps(raw_all: pd.DataFrame, symbols: list[str], window_start: pd.Timestamp) -> pd.DataFrame:
    """Periods in which a symbol traded in a NON-EQ series (BE/BZ/...), so its EQ history has a hole.

    Series are kept separate on purpose: nothing fills EQ gaps with BE rows. One row per (symbol, series)."""
    rows = []
    sub = raw_all[raw_all["symbol"].isin(symbols) & (raw_all["date"] >= window_start)]
    for sym, g in sub.groupby("symbol"):
        eq_dates = set(g.loc[g["series"] == "EQ", "date"])
        for ser, h in g[g["series"] != "EQ"].groupby("series"):
            d = h.loc[~h["date"].isin(eq_dates), "date"]
            if len(d):
                first, last = d.min().date(), d.max().date()
                rows.append({"symbol": f"NSE:{sym}-EQ", "series": ser, "first": first, "last": last, "sessions": len(d)})
    return pd.DataFrame(rows, columns=["symbol", "series", "first", "last", "sessions"])


def collect_problems(
    conv: ConvertedActions, action_checks: list[ActionCheck], unexplained: pd.DataFrame, unmodelled_fx: pd.DataFrame
) -> list[Problem]:
    ps = [Problem(a.symbol, a.ex_date, "INCOMPLETE_ACTION", "; ".join(a.validate_complete())) for a in conv.incomplete]
    ps += [
        Problem(c.symbol, c.ex_date, "ACTION_PRICE_INCONSISTENT", c.detail)
        for c in action_checks
        if c.verdict == "INCONSISTENT"
    ]
    ps += [
        Problem(r.symbol, r.date, "UNEXPLAINED_MOVE", f"{r.move:+.1%} with no action record")
        for r in unexplained.itertuples()
    ]
    ps += [
        Problem(r.symbol, r.ex_date, "UNMODELLED_PRICE_EFFECT", f"{r.kind} ({r.raw_subject}) moved price {r.move:+.1%}")
        for r in unmodelled_fx.itertuples()
        if r.visible_effect
    ]
    ps += [
        Problem(a.symbol, a.ex_date, "DEMERGER_NO_COST_BASIS", "demerger without documented cost-basis fraction")
        for a in conv.modelled
        if a.kind is ActionKind.DEMERGER
    ]
    return ps


def derive_coverage(
    symbols: list[str],
    window: tuple[date, date],
    problems: list[Problem],
    source: str,
    as_of: date,
    contamination_days: int = 100,
) -> list[CoverageRecord]:
    """Complete-coverage records for the clean sub-periods of each symbol. Around each problem event the symbol gets NO
    record for [event-1d, event+contamination_days] so eligibility blocks exactly that period (indicator look-backs)."""
    recs = []
    by = {}
    for p in problems:
        by.setdefault(p.symbol, []).append(p)
    lo, hi = window
    for s in symbols:
        cur = lo
        for p in sorted(by.get(s, []), key=lambda x: x.event_date):
            start_block = p.event_date - timedelta(days=1)
            end_block = (p.end_date or p.event_date) + timedelta(days=contamination_days)
            if start_block >= cur:
                recs.append(CoverageRecord(s, cur, start_block, source, as_of, True, "clean period before a flagged event"))
            cur = max(cur, end_block + timedelta(days=1))
        if cur <= hi:
            recs.append(
                CoverageRecord(
                    s, cur, hi, source, as_of, True, "clean period" if s not in by else "clean period after flagged events"
                )
            )
    return recs


@dataclass
class AuditBundle:
    sessions: pd.DataFrame = field(default_factory=pd.DataFrame)
    action_checks: list[ActionCheck] = field(default_factory=list)
    convention: dict = field(default_factory=dict)
    large: pd.DataFrame = field(default_factory=pd.DataFrame)
    unexplained: pd.DataFrame = field(default_factory=pd.DataFrame)
    unmodelled_fx: pd.DataFrame = field(default_factory=pd.DataFrame)
    reuse: pd.DataFrame = field(default_factory=pd.DataFrame)
    problems: list[Problem] = field(default_factory=list)
