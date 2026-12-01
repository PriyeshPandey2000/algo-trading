# Backtesting framework evaluation (decision record, 2026-12-01)

Status: **ADOPTED (option B) on 2026-12-01, pinned to nautilus_trader 1.231.0; see NAUTILUS_VERSION_DECISION.md and EXECUTION_DESIGN.md.** PoC code: `research/framework_poc/`.
All facts below come from PyPI JSON, GitHub API/repo files, installed package source, and executed PoC runs (Python 3.12.8, pandas 3.1.2).

## 1. Maintenance, licence, compatibility

| | NautilusTrader | Backtrader | vectorbt | PyBroker | Zipline-reloaded |
|---|---|---|---|---|---|
| Version tested | 1.231.0 (stable, 2026-08-02). `2.0.0rc10` pre-release is current dev line | 1.9.78.123 | 1.2.2 (2026-11-28) | 2.0.3 | 3.2.1 (2026-10-25) |
| Activity | commits daily; bi-weekly releases | **last release Apr 2023, last commit Aug 2024** | active (1.0.0 Apr 2026) | active | active (commit 2026-11-30) |
| Licence | LGPL-3.0 | **GPL-3.0** | Apache-2.0 + **Commons Clause** (no selling a product/service derived from it) | Apache-2.0 + **Commons Clause** | Apache-2.0 |
| Python 3.12 | yes (`>=3.12,<3.15`) | works, SyntaxWarnings | yes | yes | yes |
| pandas | `>=2.3.3,<4` | any | **`>=3.0.3`** | `>=2.2,<4` | **`<3.0`** |
| Resolves in our venv with FYERS SDK pins | **yes** (dry-run: +10 pkgs, no changes to pandas/numpy/requests) | yes | yes (needs numba) | not tested in-venv | **no** (pandas<3 vs vectorbt/our 3.1.2; heavy bcolz/h5py/tables stack) |
| NSE calendar | n/a (we supply bars) | n/a | n/a | n/a | **only `XBOM` (BSE)**; no `XNSE` |
| Paper/live reuse | designed for backtest↔live parity; **no FYERS adapter** (we would write data+exec clients); has sandbox (simulated exec on live data) | dead live brokers | none | none | none |
| Built-in walk-forward | no | no | no (splitters only) | **yes** (ML-oriented) | no |

Licence note: GPL/LGPL/Commons Clause constrain *distribution or selling*, not private personal trading research. Revisit before ever sharing or commercialising this system (GPL Backtrader would be the worst fit; LGPL Nautilus is used unmodified as a library).

## 2. Proof of concept — same synthetic scenarios, hand-computed expectations

Rule set under test (identical for every framework): signal at close T → market buy at open T+1 → qty = min(⌊equity·0.5%/(2·ATR)⌋, ⌊cash/close⌋) → stop = fill − 2·ATR resting from the fill session → after each close stop = max(stop, highest close − 3·ATR) → gap through stop fills at open. Costs: ₹20/order + STT 0.1% both sides + stamp 0.015% buy only.

PASS = fills (date, price, qty) and daily equity match the oracle.

| Scenario | Backtrader | Nautilus `bar` (naive) | Nautilus `ticks` | **Nautilus `hybrid`** | vectorbt | PyBroker | Zipline |
|---|---|---|---|---|---|---|---|
| S1 fill at open T+1, risk sizing, trailing exit | PASS | **FAIL: fills at close T** | exit 99 (low tick) vs 100 | **PASS** | FAIL: built-in trail is high-based % (exit 100.64) | FAIL: exit 101 | not run; source: fills at next **close** |
| S2 3 simultaneous signals, ample cash | PASS | FAIL (T close) | PASS | **PASS** | PASS | PASS | – |
| S3 insufficient cash, rank priority, cash-limited qty | PASS (own sizing) | FAIL | **denied** | **denied** (see below) | PASS (`allow_partial`) | PASS | – |
| S5 stop after overnight gap (open 90, stop 96) | PASS (fills 90) | FAIL | PASS | **PASS (90)** | PASS (90) | **FAIL: fills 91 = bar high** | source: close-based trigger |
| S7 side-aware costs entry+exit | PASS (equity matches) | FAIL | – | **PASS** (paise rounding: 998,440 vs 998,439.81) | partial (per-bar fee-array hack for stamp duty; S7 has no exit without a trail) | not tested (built-in fee modes are symmetric) | custom commission model exists in API (source), not run |
| S8 missing candle for one stock | PASS | – | – | **PASS** | PASS | PASS | – |
| S8b signal, next session has no candle | **FAIL by default** (fills next available bar); PASS with custom cancel | – | PASS | **PASS** | PASS | FAIL (late fill) | – |
| S11 stop pierced on the entry day | **FAIL** (exits next day) | – | – | **PASS** | FAIL | FAIL | – |
| Look-ahead (truncation + future-mutation invariance) | PASS | n/a | – | **PASS** | PASS | not run | – |
| Mark-to-market equity vs oracle | PASS | – | n/a (see below) | own accounting | PASS | not compared | – |

Speed (100 symbols × 1,250 days, trivial strategy): Nautilus 2.5 s run + 2.8 s data build, ~366 MB; Backtrader 2.5 s, ~109 MB. Both fine for hundreds of walk-forward runs.

### Findings that matter
1. **Nautilus default daily-bar workflow is a look-ahead trap for our rule.** Submitting from `on_bar(T)` fills at close T (S1 filled day 2 @100, not day 3 @101). Safe pattern ("hybrid"): feed one *open* quote per day plus the daily bar (matched by Nautilus bar logic); strategy decides at bar close, submits at the next open quote. Needs a guard test forever.
2. **Nautilus denies, never reduces, orders exceeding free cash** (`NOTIONAL_EXCEEDS_FREE_BALANCE`). Its free-balance pre-lock was ~1% above the open price. We size with a buffer and re-check at submission. This is a *safety feature* for the no-leverage requirement, but quantity reduction/rank allocation is ours.
3. **Nautilus portfolio exposure read inside `on_bar` lags one bar.** Equity for sizing/reporting must be computed by our own small ledger (cash + qty × our close) and reconciled to the engine account at the end.
4. **bps slippage**: works for open fills and gap exits via bid/ask offset on the open quote; intra-bar stop fills are unslipped → needs a small custom adjustment (stop price offset) or a custom `FillModel`.
5. **Backtrader** matches the most scenarios with the least code but: cannot trigger a stop on its entry bar; fills late on missing bars unless cancelled manually; GPL; unmaintained.
6. **vectorbt**: excellent for static vectorised studies; our dynamic equity-based risk sizing and close-based ATR chandelier require `from_order_func`/numba callbacks (i.e., writing an engine inside numba); stops/entries are percent-of-price; Commons Clause; needs pandas ≥3.0.3.
7. **PyBroker**: gap-down stop fills at `min(stop, bar high)` (source `portfolio.py:2076-2098`, confirmed: 91 when the stock opened at 90) — unacceptable for our gap requirement; trailing is high-based.
8. **Zipline-reloaded** (source-read only, not executed): stop triggers and fills use `data.current(asset, "close")` (`slippage.py:169-184`); no intraday low/gap logic; BSE calendar only. Its ledger *does* adjust held positions for splits/dividends — a design idea for our adjustment layer.

## 3. Decision

**Option B — NautilusTrader 1.231.0 as execution simulator + account/position engine; everything India/FYERS-specific stays ours.** Conditions (gates):
* The 11-scenario conformance suite (`research/framework_poc/scenarios.py`) becomes permanent pytest, run against the real adapter in CI. Any pin bump must keep it green.
* Strategy logic (indicators, entry/exit flags, ranking, sizing, stop rules) is written as framework-agnostic pure functions; the Nautilus layer is a thin driver. This keeps Option C (custom engine) a cheap fallback.
* Pin `nautilus_trader==1.231.0`; do **not** move to `2.0.0rc*` until it is a stable release and the suite passes.
* Fallback ranking if the gates fail: C (custom ~500-line daily engine, same oracle suite) ahead of Backtrader (GPL, unmaintained).

Not adopted: vectorbt, PyBroker, Zipline (each fails at least one core requirement above) and Backtrader (GPL, unmaintained since 2023, cannot test a stop on its entry bar). Using more than one framework in the product path is deliberately avoided.
