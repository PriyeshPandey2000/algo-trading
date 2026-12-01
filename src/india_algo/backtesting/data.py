"""Market data for backtests: Parquet store -> price views, with the corporate-action layer and the gate applied."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from india_algo.adjustments import CsvActionSource, DataStatus, GateResult, assess_data, load_verification
from india_algo.adjustments.actions import ActionKind, CorporateAction
from india_algo.adjustments.coverage import CoverageRecord, Eligibility, compute_eligibility, load_coverage
from india_algo.adjustments.guard import CorporateActionGuard
from india_algo.adjustments.lineage import LineageMap, load_lineage
from india_algo.adjustments.views import DividendEntitlement, build_views
from india_algo.marketdata.store import ParquetStore
from india_algo.marketdata.validation import validate_daily


@dataclass
class MarketData:
    """bars = EXEC view (fills, stops, marks). signal_bars = SIGNAL view (indicators), None when identical."""

    bars: dict[str, pd.DataFrame]
    benchmark: pd.DataFrame
    benchmark_symbol: str
    gate: GateResult
    hashes: dict[str, str] = field(default_factory=dict)
    universe_warning: str = ""
    signal_bars: dict[str, pd.DataFrame] | None = None
    dividends: list[DividendEntitlement] = field(default_factory=list)
    actions: list[CorporateAction] = field(default_factory=list)
    eligibility: Eligibility | None = None
    ca_notes: list[str] = field(default_factory=list)
    # Entry eligibility for RESEARCH runs under the event policy (no attestation requirement). Never given to the gate.
    research_eligibility: Eligibility | None = None
    provider: str = ""  # stored-data provider ("tejhq", "fyers", ...); shown in the report banner

    @property
    def status(self) -> DataStatus:
        return self.gate.status

    def sessions(self, start: pd.Timestamp | None = None, end: pd.Timestamp | None = None) -> list[pd.Timestamp]:
        idx = self.benchmark.index
        if start is not None:
            idx = idx[idx >= start]
        if end is not None:
            idx = idx[idx <= end]
        return list(idx)

    def make_guard(self, sessions: list[pd.Timestamp], **kw) -> CorporateActionGuard | None:
        return CorporateActionGuard(self.actions, sessions, **kw) if self.actions else None


def _frame(df: pd.DataFrame) -> pd.DataFrame:
    return df.set_index("date").sort_index().astype({"volume": "int64"})


@dataclass
class CorporateActionLayer:
    exec_bars: dict[str, pd.DataFrame]
    signal_bars: dict[str, pd.DataFrame]
    dividends: list[DividendEntitlement]
    eligibility: Eligibility
    notes: list[str]
    research_eligibility: Eligibility | None = None


def build_corporate_action_layer(
    raw_frames: dict[str, pd.DataFrame],
    actions: list[CorporateAction],
    *,
    provider_adjusted: set[str],
    coverage: list[CoverageRecord],
    lineage: LineageMap | None,
    window: tuple[date, date],
    jump_down: float = 0.30,
    jump_up: float = 0.50,
    contamination_days: int | None = None,
    research_contamination_days: int | None = None,
    calendar: list[date] | None = None,
) -> CorporateActionLayer:
    """RAW stored frames (column `date`) -> exec/signal views + eligibility. Symbols whose actions are unusable are blocked
    (and left unadjusted), never silently adjusted with partial information."""
    by_sym: dict[str, list[CorporateAction]] = {}
    for a in actions:
        by_sym.setdefault(a.symbol, []).append(a)
    ex, sg, divs, notes = {}, {}, [], []
    jumps: dict[str, list[date]] = {}
    ranges: dict[str, tuple[date, date]] = {}
    for sym, raw in raw_frames.items():
        ranges[sym] = (raw["date"].min().date(), raw["date"].max().date())
        rep = validate_daily(raw, sym, jump_down=jump_down, jump_up=jump_up, is_index=sym.endswith("-INDEX"))
        jumps[sym] = [pd.Timestamp(d).date() for i in rep.issues if i.code == "POSSIBLE_UNADJUSTED_ACTION" for d in i.dates]
        acts = by_sym.get(sym, [])
        # Event-policy mode (research_contamination_days given): a demerger is NEVER price-adjusted. The published cost
        # fraction is a tax allocation, not a market-price factor: the event is handled by exclusion + indicator reset.
        policy = research_contamination_days is not None
        usable = [a for a in acts if not a.validate_complete() and not (policy and a.kind is ActionKind.DEMERGER)]
        for a in acts:
            if policy and a.kind is ActionKind.DEMERGER:
                notes.append(f"{sym} DEMERGER {a.ex_date}: not price-adjusted (event policy: exclusion + indicator reset)")
            elif a.validate_complete():
                notes.append(
                    f"{sym} {a.kind.value} {a.ex_date}: incomplete record NOT applied ({'; '.join(a.validate_complete())})"
                )
        try:
            v = build_views(raw, usable, sym, apply_price_factors=sym not in provider_adjusted)
        except ValueError as e:
            notes.append(f"{sym}: usable actions rejected ({e}); series left as stored and symbol blocked")
            v = build_views(raw, [], sym)
        notes.extend(v.unapplied)
        ex[sym], sg[sym] = _frame(v.exec), _frame(v.signal)
        divs.extend(v.dividends)
    el = compute_eligibility(
        list(raw_frames),
        window,
        coverage=coverage,
        actions=actions,
        jump_dates=jumps,
        data_range=ranges,
        lineage=lineage,
        contamination_days=contamination_days,
    )
    research = None
    if research_contamination_days is not None:
        research = compute_eligibility(
            list(raw_frames),
            window,
            coverage=coverage,
            actions=actions,
            jump_dates=jumps,
            data_range=ranges,
            lineage=lineage,
            contamination_days=research_contamination_days,
            require_coverage=False,
            ignore_incomplete_kinds=(ActionKind.DEMERGER,),
            calendar=calendar,
            symbol_dates={s: [pd.Timestamp(x).date() for x in df["date"]] for s, df in raw_frames.items()},
        )
    return CorporateActionLayer(ex, sg, divs, el, notes, research)


def load_market_data(
    store: ParquetStore,
    symbols: list[str],
    benchmark_symbol: str,
    now: datetime,
    *,
    verification_path: Path | None = None,
    actions_path: Path | None = None,
    universe_warning: str = "",
    corporate_actions_path: Path | None = None,
    coverage_path: Path | None = None,
    lineage_path: Path | None = None,
    contamination_days: int | None = None,
    research_contamination_days: int | None = None,
) -> MarketData:
    """Read stored candles; build exec/signal views; decide what the results may claim (adjustments.gate)."""
    raw, hashes, metas = {}, {}, {}
    for s in symbols:
        df = store.read(s)
        if df is not None and len(df):
            raw[s] = df
            m = store.read_meta(s)
            metas[s] = m
            hashes[s] = m.content_sha256 if m else ""
    bdf = store.read(benchmark_symbol)
    if bdf is None:
        raise FileNotFoundError(f"benchmark {benchmark_symbol} not in store; run the downloader first")
    verification = load_verification(verification_path) if verification_path else None
    spot = CsvActionSource(actions_path).all() if actions_path and Path(actions_path).exists() else []
    feed = (
        CsvActionSource(corporate_actions_path).all()
        if corporate_actions_path and Path(corporate_actions_path).exists()
        else []
    )
    coverage = load_coverage(coverage_path) if coverage_path and Path(coverage_path).exists() else []
    lineage = load_lineage(lineage_path) if lineage_path and Path(lineage_path).exists() else None
    lo = min((d["date"].min() for d in raw.values()), default=bdf["date"].min()).date()
    hi = max((d["date"].max() for d in raw.values()), default=bdf["date"].max()).date()
    provider_adj = {s for s, m in metas.items() if m is not None and m.adjustment_status == "adjusted"}
    layer = build_corporate_action_layer(
        raw,
        feed,
        provider_adjusted=provider_adj,
        coverage=coverage,
        lineage=lineage,
        window=(lo, hi),
        contamination_days=contamination_days,
        research_contamination_days=research_contamination_days,
        calendar=[pd.Timestamp(x).date() for x in bdf["date"] if lo <= pd.Timestamp(x).date() <= hi],
    )
    gate = assess_data(
        store, [*raw, benchmark_symbol], verification, now, actions=[*spot, *feed], eligibility=layer.eligibility
    )
    return MarketData(
        layer.exec_bars,
        _frame(bdf),
        benchmark_symbol,
        gate,
        hashes,
        universe_warning,
        signal_bars=layer.signal_bars,
        dividends=layer.dividends,
        actions=feed,
        eligibility=layer.eligibility,
        ca_notes=layer.notes,
        research_eligibility=layer.research_eligibility,
        provider=store.provider,
    )
