# Corporate actions and price adjustment - design

Status: design + synthetic-tested implementation. **No real corporate-action feed or FYERS data exists yet**, so the real-data
gate stays closed. Everything here is tested on fabricated fixtures only.

## 1. The consistency problem and the rule that solves it
One source of truth (raw candles + dated action records) produces **two price views**. Each number in the system has exactly one home:

| Quantity | View | Why |
|---|---|---|
| Indicators: SMA, previous-N high/low, volume average, ATR, breakout/exit comparisons, ranking (ROC) | **SIGNAL view** = total-return adjusted (splits, bonus, demerger fraction, cash dividends) | An ex-dividend drop must not look like a breakdown or a stop. |
| Fill prices, resting stops, trailing stops, position sizing, cash notionals, ADV cap, daily marks | **EXEC view** = split/bonus/demerger adjusted only (NO dividends) | Simulated fills stay near tradable historical prices; dividends are real cash, not a price change. |
| Dividends | **Cash**, credited once to the ledger | Never in a price series that is also marked to market (that would count them twice). |
| Performance (equity, returns, drawdown) | Ledger: `cash + EXEC marks + dividends receivable` | Single accounting system; dividends appear exactly once. |
| Benchmark comparison | Nifty 50 **price** index | Not dividend-inclusive: reported as such until a TRI series exists. |

Per-day link between the views: `scale(t) = exec_close(t) / signal_close(t)` (= 1 / cumulative dividend factor after t, 1 when no dividends).
Signals are computed in the signal view; every *price-denominated* output is converted to exec units at the decision close `T`:
`ref_close = exec_close(T)`, `ATR_exec = ATR_signal * scale(T)`. Stops are then placed and trailed purely in exec space.
`volume` is divided by the same split/bonus factor (never by the dividend factor).

## 2. Action types
| Kind | Record fields | Price effect (applied to dates < ex_date) | Cash / position effect |
|---|---|---|---|
| SPLIT old:new | ratio_from, ratio_to | prices x old/new, volume / (old/new) (both views) | none (quantities are in today's share basis) |
| BONUS held:bonus | ratio_from, ratio_to | prices x held/(held+bonus) | none |
| CASH_DIVIDEND | amount (per share, as announced), ex_date, pay_date optional | SIGNAL view only: x (1 - D_exec / P_cum), P_cum = exec close of the last session before ex_date | ledger accrues `qty held at the close before ex_date x D_exec` as a receivable from ex_date, cash at pay_date (default ex + 30 days) |
| DEMERGER | child_symbol, child_ratio, parent_cost_fraction (documented cost-basis allocation), announce_date | parent prices (both views) x parent_cost_fraction | **Never held through** (see 4): force-exit before, entries blocked |
| DELISTING | last_trading_date, terminal price optional | none | same guard as demerger |
Split-adjusted dividends: `D_exec = D_announced x (product of split/bonus factors with ex_date AFTER the dividend's ex_date)`.
Order on one ex_date: split/bonus first (prices), dividend uses the pre-ex close in the same basis.

## 3. Cost-basis allocation (demergers)
Parent cost basis is split by the **documented** fraction `parent_cost_fraction` f: parent keeps `f x cost`, child receives `(1-f) x cost`
(`allocate_cost_basis`). f is taken from the company's/tax authority's announcement and recorded with its source; it is NEVER inferred from prices.
The same f back-adjusts the parent's history so the parent series is continuous. A missing f means the action is incomplete and the symbol is blocked.
Child shares (listing is often weeks later) are not simulated: see the no-hold policy.

## 4. Policies chosen (and why)
* **No holding through a demerger or delisting.** Child legs / terminal prices cannot be simulated honestly from daily data and would split position
  state between the engine and the ledger. If an action has been *announced* (announce_date <= today) with ex/last-trade date within `guard_sessions`
  (default 2), the position is exited at the next open and entries are blocked while the action is within `entry_block_sessions` (default 5).
  Actions lacking `announce_date` are assumed announced `assumed_notice_days` (default 7) before the ex_date, flagged in reports. **No look-ahead**: the guard
  only sees actions whose announce_date <= decision day.
* **Dividends: no TDS modelled** (`dividend_withholding_pct` config, default 0, disclosed). Capital-gains tax is out of scope everywhere in this system.
* **Back-adjustment and look-ahead.** Adjusting history for actions after a date multiplies past prices by constants. Ratio comparisons (close > SMA,
  close > previous high, volume ratio, ROC) are invariant to such a constant inside any window, and across an ex-date the adjusted series is exactly what a live
  system would hold after the action. This is tested: signals from the fully adjusted series equal signals from a point-in-time series that only knows
  actions with ex_date <= T.

## 5. Symbol lineage (renames, successors)
`SymbolLineage` rows: symbol, valid_from, valid_to, predecessor, `continuity` in {VERIFIED_CONTINUOUS, NOT_CONTINUOUS, UNVERIFIED}, evidence.
* Series are **stitched only if** continuity is VERIFIED_CONTINUOUS **and** the junction passes checks (no overlapping dates, gap <= `max_gap_days`, junction price
  jump <= `max_junction_move`). Otherwise they stay separate symbols: the successor is a new symbol that must warm up on its own history, the predecessor
  ends at valid_to (delisting guard applies). `symbol_at(date)` is point-in-time.
* A demerger child or merger successor is NOT_CONTINUOUS by definition.

## 6. Missing or incomplete records -> blocked symbols
Coverage is an explicit attestation, not an absence of rows. `CoverageRecord(symbol, from, to, source, as_of, complete)` says "for this symbol and period
the record set is complete according to <source>". A symbol-session is **eligible** only if: coverage is complete for the tested window AND no unexplained
jump exists AND any demerger has a documented fraction AND lineage is resolvable. Otherwise it is **blocked**: the strategy never sees a candidate and the
report lists symbols, periods and reasons.

## 7. Gate (`DataStatus`)
`VERIFIED` requires ALL of: provider-adjustment verdict ADJUSTED (fresh) **or** raw data adjusted by this interface; complete coverage for every symbol and
period tested; zero blocked symbols; zero unexplained jumps. Anything else -> `UNVERIFIED`/`UNRELIABLE` with the affected symbols and periods listed.
Excluding blocked symbols lets a run proceed but **never** upgrades its label.

## 8. What needs external input (cannot be done offline)
FYERS data and its adjustment behaviour; a corporate-action feed with completeness statements (NSE corporate-actions data, or a vendor); documented demerger
cost-basis fractions; lineage evidence (ISIN continuity); a dividend-inclusive Nifty 50 TRI for fair benchmarking.

## 9. Demerger event policy (research mode, opt-in)
Superseding note for section 2/3: a demerger's `parent_cost_fraction` is a **tax cost allocation, not a market-price factor**
(see `docs/DEMERGER_REVIEW.md`: on the ex-date the market moved by very different amounts), and a market-implied ex-date factor
would absorb unrelated market movement. Under the event policy neither is applied. Instead (`adjustments/event_policy.py`,
`corporate_actions.event_policy.enabled: true` in `config/backtest.yaml`; default off):

0. `entry_block_before_sessions` must be >= 1: a signal at the close of the session *before* the event fills at the event's open, sized on the
   pre-event basis (ATR, stop distance) but filled on the post-event price.
1. every DEMERGER action in the feed is an **event** (complete or not); the parent's price history stays raw;
2. new entries are excluded from `entry_block_before_sessions` (5) before the event until `warmup_sessions` (50) fresh sessions
   exist after it; only that window is excluded, never the stock's whole history;
3. no position is held through an event: the announce-date-based guard forces the exit (as before) and the run **fails loudly**
   if any trade or open position still spans an event (`EventPolicy.verify_no_position_across`);
4. at the event the symbol's indicators restart (the strategy computes features per segment, so nothing before the event feeds
   anything after it); the first signal comes only after the 50th post-event session, signal session included;
5. parent and child (and a rename stitched by lineage across the event) are never joined;
6. the report lists the windows, every blocked entry (with its `source`: `event_policy`, `ca_guard` or `eligibility`, because most blocked
   entries are other exclusions such as DATA_GAP, not events) and every forced exit (`event_windows.csv`, `event_excluded_entries.csv`,
   `event_forced_exits.csv`, and the manifest `event_policy` block).

Research eligibility: the *absence of a coverage attestation* no longer blocks entries (otherwise nothing could trade while the
gate is closed), but every other exclusion stays: unexplained jumps and incomplete split/bonus records and unresolved lineage
(each for `contamination_days` = 100 calendar days) and `DATA_GAP` (sessions missing inside a symbol's own range, e.g. a BE-series
period; the EQ hole is never filled). **The data gate does not see this relaxation**: it still receives the strict eligibility,
so the label stays UNVERIFIED and results stay NOT RELIABLE.
