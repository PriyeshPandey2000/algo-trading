# Framework proof-of-concept (Milestone 2 pre-work)

SYNTHETIC OHLCV only (hand-built, 12 sessions) with hand-computed expectations in `scenarios.py`
(`oracle_equity`). Not market data; proves nothing about any strategy. Each framework runs in its OWN venv
(their dependency pins are mutually incompatible):

```bash
uv venv --python 3.12 venv_nt  && uv pip install --python venv_nt/bin/python  "nautilus_trader==1.231.0" pandas
uv venv --python 3.12 venv_bt  && uv pip install --python venv_bt/bin/python  backtrader==1.9.78.123 pandas numpy
uv venv --python 3.12 venv_vbt && uv pip install --python venv_vbt/bin/python "vectorbt==1.2.2"
uv venv --python 3.12 venv_pyb && uv pip install --python venv_pyb/bin/python "lib-pybroker==2.0.3"
uv venv --python 3.12 venv_zl  && uv pip install --python venv_zl/bin/python  "zipline-reloaded==3.2.1"   # source-probed only
cd research/framework_poc
../../venv_nt/bin/python -W ignore run_nt.py hybrid     # also: bar | ticks
../../venv_bt/bin/python -W ignore run_bt.py
../../venv_vbt/bin/python -W ignore run_vbt.py
../../venv_pyb/bin/python -W ignore run_pyb.py
```
Results and interpretation: `docs/FRAMEWORK_EVALUATION.md`.
