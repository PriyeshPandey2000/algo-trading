# India Algo Trading (FYERS) — research foundation

Research-first framework for systematic NSE cash-equity swing strategies. **Milestones 1-2: data foundation + strategy, costs, NautilusTrader-based backtesting, reporting, research protocol.**
No paper or live trading exists, and **no code path can place an order**.

> A momentum-breakout strategy is a *hypothesis*, not a proven edge. Nothing here promises returns.

## Setup
```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev,fyers]"
cp .env.example .env        # fill FYERS_APP_ID / FYERS_SECRET_KEY / FYERS_REDIRECT_URI
.venv/bin/python -m pytest  # 291 tests, no network, no credentials
```
FYERS app: create an *individual* app at myapi.fyers.in, redirect URL must match `.env`, enable **Market Data** only.

## Daily workflow
```bash
.venv/bin/python scripts/refresh_symbol_master.py     # public file; checks universe symbols exist (no creds)
.venv/bin/python scripts/download_history.py --dry-run # request estimate (no creds needed beyond dry-run)
.venv/bin/python scripts/fyers_login.py               # daily, manual 2FA; token valid until 06:30 IST
.venv/bin/python scripts/download_history.py          # incremental sync -> data/raw/fyers/1D/*.parquet
.venv/bin/python scripts/validate_data.py             # offline quality report -> data/reference/validation_report.csv
```

## Read first
* [docs/DATA_LIMITATIONS.md](docs/DATA_LIMITATIONS.md) — survivorship bias, unverified price adjustment (**do this check first**)
* [docs/FYERS_REQUIREMENTS.md](docs/FYERS_REQUIREMENTS.md) — static IP, limits, open questions
* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## Milestone 3 (offline): cost audit and corporate-action system
* `docs/COST_AUDIT.md` - per-charge audit against primary sources (originals archived with SHA-256); schedule is **not fully verified**.
* `docs/CORPORATE_ACTIONS_DESIGN.md` - signal view vs exec view, dividends as cash, demerger guard, lineage, coverage-based blocking.
* `scripts/audit_corporate_actions.py` - lists blocked symbols/periods and the gate verdict (needs stored data).
* `--cost-mode current|historical` on `scripts/run_backtest.py` (current = forward-looking: today's rates on every date).

## Milestone 2: backtesting (synthetic data until FYERS data is verified)
```bash
.venv/bin/python scripts/run_backtest.py --synthetic --edge     # fabricated data, banner says SYNTHETIC
.venv/bin/python scripts/run_walkforward.py --synthetic --edge  # train/validation/walk-forward/OOS/cost-stress (~2 min)
.venv/bin/python scripts/check_adjustments.py                   # Nestle/Reliance gate (needs downloaded FYERS data)
.venv/bin/python scripts/run_backtest.py                         # real data: UNVERIFIED until the gate passes
```
Reports land in `reports/output/<name>/` (report.html + CSVs: trades, equity, monthly/annual returns, costs, fills, decisions).
Config: `config/backtest.yaml`, `config/costs/india_equity.yaml`, `config/corporate_actions/verification_events.csv`.

Read: [EXECUTION_DESIGN](docs/EXECUTION_DESIGN.md) (timing invariant) - [NAUTILUS_VERSION_DECISION](docs/NAUTILUS_VERSION_DECISION.md) -
[ASSUMPTIONS_AND_OPEN_ISSUES](docs/ASSUMPTIONS_AND_OPEN_ISSUES.md) - [FRAMEWORK_EVALUATION](docs/FRAMEWORK_EVALUATION.md)
