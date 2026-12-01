"""Out-of-sample discipline: the final holdout can be 'opened' by ONE parameter set only.

The ledger records (window, data fingerprint, params hash). Evaluating the same window/data with a DIFFERENT
parameter set afterwards means the OOS data influenced model selection; it raises unless the caller
explicitly acknowledges contamination, in which case the result must be reported as CONTAMINATED.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class OOSContaminationError(RuntimeError):
    pass


@dataclass(frozen=True)
class OOSToken:
    contaminated: bool
    first_evaluation: bool


class OOSGuard:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _load(self) -> list[dict]:
        return json.loads(self.path.read_text()) if self.path.exists() else []

    def register(self, window_key: str, data_fingerprint: str, params_hash: str, *, now: datetime,
                 acknowledge_contamination: bool = False) -> OOSToken:
        rows = self._load()
        same = [r for r in rows if r["window"] == window_key and r["data"] == data_fingerprint]
        other = [r for r in same if r["params"] != params_hash]
        if other and not acknowledge_contamination:
            raise OOSContaminationError(
                f"OOS window {window_key} was already evaluated with {len(other)} other parameter set(s); "
                "a second look contaminates it. Pass acknowledge_contamination=True to proceed (result must be "
                "labelled CONTAMINATED).")
        first = not same
        rows.append({"window": window_key, "data": data_fingerprint, "params": params_hash,
                     "at": now.isoformat(), "contaminated": bool(other)})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(rows, indent=2))
        return OOSToken(contaminated=bool(other), first_evaluation=first)
