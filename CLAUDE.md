# Project rules

## Git
- Commit messages: short and to the point. Imperative one-line subject (about 50-72 chars); add a body only when the *why* is not obvious.
- **Never mention, credit or attribute any AI agent, assistant or tool** in commit messages, trailers (no `Co-Authored-By`), PR titles/descriptions, code comments, docs or file headers.
- Commit only what was asked. Do not commit secrets, tokens, `.env`, `.state/`, downloaded market data, or generated reports (all git-ignored).

## Safety
- No live order placement. There is no broker order code in this repo; do not add any without an explicit request.
- Never print or log credentials. Secrets come from environment variables only (see `.env.example`).
- Real-data backtest results are not reliable until the data-integrity gate passes (see `docs/CORPORATE_ACTIONS_DESIGN.md`).

## Workflow
- Python 3.12, `.venv`. Run before committing: `.venv/bin/ruff check src scripts tests` and `.venv/bin/python -m pytest`.
- `nautilus_trader` is pinned exactly (`docs/NAUTILUS_VERSION_DECISION.md`); do not bump it without re-running `tests/execution`.
- Never present gross results as net, or synthetic results as evidence.
