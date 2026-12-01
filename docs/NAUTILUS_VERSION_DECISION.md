# NautilusTrader version decision (2026-12-01)

**Pinned: `nautilus_trader==1.231.0`** (exact), Python 3.12.

## Evidence
| Question | Finding (PyPI JSON, GitHub API, RELEASES.md, installed builds) |
|---|---|
| Is 1.231.0 stable or beta? | A normal release: GitHub `prerelease=false`, latest non-prerelease on PyPI (published 2026-08-02). **But** the project classifies itself `Development Status :: 4 - Beta`, labels every 1.x release "Beta" in RELEASES.md and states breaking changes can occur between releases. "Stable" here means "not a release candidate", not "API-frozen". |
| 2.0 status | Only release candidates exist: rc3 (2026-08-21) .. **rc10 (2026-11-30)**; rc11 is "TBD" in RELEASES.md. No 2.0.0 final. |
| Churn inside the RC line | Breaking-change items per release: rc3 52, rc4 34, rc5 39, rc6 **147**, rc7 43, rc8 76, rc9 89, rc10 **105**. The API is not converging yet. |
| Python | `2.0.0rc10` requires **Python >=3.13** (resolver refuses 3.12). This project requires 3.12+. |
| Compatibility | On Python 3.13 our unmodified 1.231.0 PoC fails at import: `nautilus_trader.backtest.engine` no longer exists (module layout flattened; `BacktestEngine` is exported from `nautilus_trader.backtest`). Also: backtest venues must pass an explicit `fee_model` (rc6), `add_venue` model args by keyword (rc8), omitted leverage default changed (rc4), `Price`/`Quantity` decimal rounding rules changed (rc9). |
| Dependencies | 1.231.0 resolves in our project venv next to the FYERS SDK pins with no changes to pandas/numpy/requests. |
| API verified against the pinned build | `BacktestEngine.add_venue(...)` signature, `Clock.set_time_alert_ns`, `OrderFactory.market/stop_market/limit`, `Strategy.modify_order/cancel_order`, `FeeModel.get_commission`, `QuoteTick`/`Bar`, `on_order_denied/rejected/filled` were introspected on the installed 1.231.0 wheel and exercised by the permanent test-suite. |

## Decision
Use **1.231.0**. Reasons: the newest non-RC build, supports our Python, and our entire scenario suite passes on it. RCs are not acceptable in the architecture: churn is still ~100 breaking items per RC and they need a different Python.

## Known issues with this build (handled)
* Calls `pandas.Timestamp.utcnow` (deprecated in pandas 3.1): the warning is ignored in pytest config; it is third-party noise.
* The engine clock stops at data exhaustion, so the last session's close alert never fires: fixed with a sentinel quote (`execution/nautilus/data.py::SENTINEL_TIME`), covered by tests.
* `FixedFeeModel` rejects a zero commission: we use our own `ZeroFeeModel`.

## Migration policy
All Nautilus imports live in `src/india_algo/execution/nautilus/`. To move to 2.x: wait for 2.0.0 final, bump Python to 3.13, port that package, and require the full `tests/execution` suite (incl. the naive-bar canary and the bar-path probes) to pass before accepting any result. Do not bump casually: the timing invariant is only proven for the pinned build.
