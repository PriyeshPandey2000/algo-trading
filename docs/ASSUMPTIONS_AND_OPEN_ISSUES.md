# Assumptions and unresolved issues (Milestone 2)

## Hard gates (nothing may claim reliability past these)
| Gate | State |
|---|---|
| FYERS corporate-action adjustment (Nestle 2024-01-05 split, Reliance 2024-10-28 bonus) | **NOT VERIFIED** - no FYERS data yet. `scripts/check_adjustments.py` exits 2 / NO_DATA. These two spot checks are **necessary but not sufficient**: `VERIFIED` additionally requires documented COMPLETE corporate-action coverage for every symbol over the tested period (`config/corporate_actions/coverage.csv`), zero blocked symbols and zero unexplained jumps. Real-data reports are labelled `UNVERIFIED ... NOT RELIABLE`, listing affected symbols and periods (`scripts/audit_corporate_actions.py`). |
| Cost schedule | Verified for the present; see below. History before 2024-10-01 is **extrapolated** (flagged; `costs.strict: true` refuses it). |
| Survivorship | Universe = Nifty 100 as of 2026-12-01 (Nifty 50 + Next 50). Point-in-time membership unavailable. Printed in every report. |

How the gate resolves (docs/CORPORATE_ACTIONS_DESIGN.md): both events ADJUSTED (fresh <=30 days, data hash unchanged) AND every series flagged `adjusted` (or raw data adjusted by our interface) AND complete coverage attested for every symbol/period AND no blocked symbols AND no unexplained >30%/50% jump -> `VERIFIED`. Evidence of raw prices -> `UNRELIABLE`. Even `VERIFIED` means split/bonus-adjusted only: **dividends are not adjusted**; demergers (TMPV/TMCV), renames (ETERNAL) and rights issues are NOT handled and need a real corporate-action feed. If FYERS turns out unadjusted we have `adjustments.adjust_daily` + a CSV action source, but we have no complete action feed to drive it.

## Transaction costs
Audited against primary documents on 2026-12-01: see **docs/COST_AUDIT.md** (per-charge rate, basis, side, effective dates, source, status,
ambiguity) and `docs/evidence/cost_sources/` (archived originals + SHA-256). **Not fully verified**: SEBI turnover fee after the 2026 Stock Brokers Regulations,
NSE clearing charge, parts of the GST notifications and FYERS-specific charges are pending/open and are surfaced in every report. Default mode is
FORWARD-LOOKING (today's schedule on all dates); `historical` mode applies dated rates and flags extrapolation.

## Modelling assumptions (all in config, all disclosed)
* Open half-spread 5 bps, stop slippage 10 bps, tick 0.05: assumptions, not measurements.
* Strategy defaults (SMA50, 20-day breakout, 1.5x volume, ATR14, 2xATR stop, 3xATR close-based trail, 60-session time stop, rank by 60-day ROC, 0.5% risk, 10 positions, 25% max position, 1% cash buffer) are **untuned placeholders**.
* Signals use the high (breakout) and low (exit) of the previous N sessions, excluding the current bar.
* Indicators run on each stock's own observed bars; a missing candle does not NaN the window (documented simplification).
* Risk-free rate for Sharpe/Sortino defaults to 0 (set deliberately in config).
* Benchmark = Nifty 50 PRICE index (no dividends); the strategy is not fully invested, so raw CAGR comparison is incomplete.
* Each walk-forward fold starts flat; open positions are not carried across windows.
* No partial fills; ADV cap at sizing instead.

## Research discipline implemented
Chronological train/validation/OOS split (50/25/25), parameter choice on train only, validation degradation check, one-at-a-time sensitivity (validation only), walk-forward folds on train+validation, OOS evaluated once per parameter set via `OOSGuard` (second look with different parameters raises unless acknowledged => `CONTAMINATED`), cost stress (zero-friction, charges x2, slippage x2, charges x2 + slippage x3), regime breakdown, bootstrap CI of expectancy, and automatic weakness warnings (few trades, <3y, ~one regime, no multiple-testing correction). Nothing here can say "profitable": the protocol prints weaknesses first.

## Unresolved / next
1. Obtain FYERS access, download data, run `check_adjustments.py` (needs FYERS plan decision; Standard assumed).
2. Read primary sources for STT / SEBI / stamp / GST and historical NSE transaction charges; update the YAML (supports multiple dated periods).
3. Decide a corporate-action data source for dividends, demergers, renames.
4. Point-in-time index membership for survivorship bias.
5. Intraday data (Prime) would let us replace the assumed spread/stop slippage and the bar-path ambiguity with measurements.
6. M4/M5: paper and live use the same strategy/allocator/ledger; they need FYERS data/execution clients (not in this milestone; no order code exists).
