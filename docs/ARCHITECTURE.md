# Architecture

Local-only, single process, no services. Python 3.12, Parquet on disk, pydantic-validated config.

```
config/settings.yaml  ──►  india_algo.config (pydantic, extra=forbid)
.env (secrets) ───────►  FyersCredentials (SecretStr, auto-registered for log redaction)

brokers/base.py            HistoricalDataProvider Protocol + error hierarchy   (broker-neutral)
brokers/fyers/
  auth.py                  login URL, state check, token exchange, 0600 token file, 06:30 IST expiry
  client.py                allow-listed READ-ONLY SDK wrapper: rate limit + retry + redaction
  rate_limit.py            1s/60s sliding windows + persisted daily budget
  errors.py                FYERS code → typed exception
  history.py               chunking (≤360d), candle parsing, drops unfinished candle
  symbols.py               NSE_CM.csv symbol master download/validate

marketdata/
  store.py                 Parquet + sidecar meta (hash, adjustment_status, requested_start); archive on restate
  validation.py            OHLC sanity, dupes, missing sessions vs benchmark, corporate-action flags
  universe.py              NSE constituent CSV snapshots → tickers; survivorship warning
  downloader.py            incremental sync, overlap/restatement check, abort on auth/rate-limit
```

Dependency rule: `marketdata` knows only `HistoricalDataProvider`. Swapping broker = new provider class.
The FYERS SDK is imported lazily and is an optional extra (it pins old `requests`/`aiohttp`).

## Safety properties (enforced + tested)
* No order code exists in M1; `FyersClient` allow-list = `history, quotes, quotes_v2, get_profile, funds`.
* Secrets never logged: exact-value + pattern redaction on all log output and exception text; token repr hidden.
* SDK request logs redirected to `.state/sdk_logs` (0700, git-ignored).
* Rate limiting below published limits; `-429` ⇒ one long back-off, then abort the run.
* Auth/rate-limit errors abort a sync run; per-symbol errors don't.

## Milestone 2 modules (built)
```
strategies/   Strategy protocol, causal indicators, momentum breakout, scripted test strategy   (framework-agnostic)
risk/         allocator: sizing, buffers, exposure/slot/ADV limits, rank-ordered allocation
costs/        dated, sourced, status-tagged Indian equity charge schedule + CostModel (single owner of fees)
portfolio/    Ledger: cash, positions, charges, marks, trades; reconciles to the engine
execution/nautilus/  open-quote + daily-bar adapter, DailyDriver, zero-fee model (ONLY place Nautilus is imported)
adjustments/  actions, exec/signal price views, lineage, coverage/eligibility, announcement-based guard, Nestle/Reliance spot check, DataStatus gate
backtesting/  config, data loading (gate), metrics, runner, result
research/     splits, OOS guard, walk-forward, sensitivity, cost stress, regimes, protocol
reports/      CSV + self-contained Plotly HTML (banner first)
synthetic.py  fabricated markets for tests/demos (always flagged synthetic)
```

## Planned modules (not yet built)
| Milestone | Modules |
|---|---|
| M4 | `paper_trading/` — live quotes/WS → signals → simulated fills |
| M5 | `risk/`, `live/` — order manager, reconciliation, kill switch; disabled by default, double-gated |

**Backtester choice:** NautilusTrader 1.231.0 as execution simulator (decision record: FRAMEWORK_EVALUATION.md, NAUTILUS_VERSION_DECISION.md); strategy, sizing, costs, ledger, gate and reporting are ours.
