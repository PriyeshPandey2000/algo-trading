# Execution design and the timing invariant

## Ownership (no two accounting systems)
| Concern | Owner |
|---|---|
| Signals, ranking, stop rules | `strategies/` (framework-agnostic) |
| Sizing, cash buffer, exposure/slot limits, ADV cap, rank-ordered allocation | `risk/allocator.py` |
| Order lifecycle, matching, simulated fills | NautilusTrader 1.231.0 (zero-fee model) |
| **Charges (single owner)**, cash, positions, daily mark-to-market, trades, equity | `portfolio/ledger.py` + `costs/` |
| Reconciliation | ledger vs engine, at EVERY session close and at the end |

Nautilus is run with a zero fee model, so fees cannot be double counted. Reconciliation compares engine cash to the ledger's `gross_cash` (initial - buys + sells at engine prices, before charges/slippage), plus positions and open orders. Any difference raises `ReconciliationError`; any order denial/rejection raises `ExecutionInvariantError`.

## One session, in IST
```
09:15:00      open quote per stock (bid/ask around the OPEN)   <- pending orders are submitted HERE
09:15:00+     entry fill -> ledger books it -> protective stop submitted (sees only what happens afterwards)
15:30:00      daily bar per stock (Nautilus matches stops against the bar's low)
15:30:00.001  decision alert: mark-to-market, reconcile, trailing stops, signal exits, allocate entries
15:31:00      (final session only) sentinel quote so the last alert fires
```
Everything decided at the alert can only execute at the NEXT session's open quote.

## Invariants and where they are proven (`tests/execution/`)
| Invariant | Test |
|---|---|
| Signal at close T never fills at close T | `test_signal_at_close_T_fills_at_open_T_plus_1`, `test_no_entry_fill_ever_coincides_with_a_bar_close`, canary `test_canary_naive_bar_submission_WOULD_fill_at_the_signal_close` (raw Nautilus really does fill at the close: the adapter exists because of this) |
| Entry uses nothing later in T+1 or after | `test_entry_is_invariant_to_later_information_in_the_entry_session`, `..._to_all_future_sessions`, `test_truncation_invariance_of_fills_and_equity`; runtime check in the driver (fill ts == open quote ts, price == open ask) |
| Existing stop triggers on the next open's gap | `test_existing_stop_triggers_on_next_days_opening_gap` (fills at the open, not the stop; triggered by the open quote) |
| New position can hit its stop on entry day | `test_entry_day_stop_scenario_and_event_ordering` (strict chain: open quote <= entry fill <= stop submission < stop fill <= bar close) |
| Entry-day stop never uses range before the entry | `test_entry_day_stop_never_uses_range_before_the_entry` |
| No duplicate fills | `test_no_duplicate_fills[*]`, `test_exit_signal_and_gap_stop_at_same_open_gives_one_sell` |
| Timestamps ordered | `test_event_and_init_timestamps_are_ordered_for_every_session`, `test_engine_event_stream_is_time_ordered_and_alert_follows_all_bars` |
| Deterministic | `test_repeated_runs_are_deterministic[*]`, `test_deterministic_run_hash` |
| Fail loudly | `tests/execution/test_failure_modes.py` |

## Ambiguous intraday path (high/low sequence)
Probed on the pinned build (`test_bar_path.py`): `fixed` = open -> high -> low -> close always; `adaptive` = open -> low -> high -> close when the open is nearer the low, else open -> high -> low -> close. Our rules (long-only, protective SELL stops updated only at the close, no profit targets, no intrabar trailing) hit a stop iff session low <= stop whichever of high/low comes first, so **results are identical under both orderings** (`test_results_are_identical_under_both_bar_orderings`, all scenarios). If a profit target or intrabar trailing stop is ever added, the order WOULD matter: use the conservative low-before-high path and extend that test first.

## What daily OHLCV cannot tell us (disclosed in every report; all configurable in `ExecutionAssumptions`)
* bid/ask spread -> `open_half_spread_bps` (default 5, assumed)
* intrabar stop execution price -> trigger level plus `stop_slippage_bps` (default 10, assumed), applied in the ledger as a separate line
* intraday high/low sequence -> see above
* queue position, available liquidity, partial fills -> not modelled; sizing is capped at `max_adv_participation` of prior-20d average volume instead
* a stop that gaps is filled at the open bid, which is the realistic worst case the data supports
Simulated fills are not historical executable prices.

## Rules worth knowing
* Day orders: an entry decided at T expires if the stock has no bar on the next master session (benchmark calendar): never filled a day late (`S8b`).
* Signal exits persist until the stock has an open quote; a gap-through stop at the same open wins and the exit is skipped (no double sell).
* Pending exits do not free cash or slots until executed (conservative); sale proceeds are not reused the same morning.
* Same-session buy+sell is reclassified `intraday` for charges (STT on sell only, lower stamp, no DP charge).
* Open positions at the end are marked at the last close, reported as open, with hypothetical exit charges shown separately.
* Nautilus denies (never reduces) orders it thinks exceed free cash; the driver re-checks affordability at the open with `exec_cash_buffer_pct` headroom and any denial aborts the run.
