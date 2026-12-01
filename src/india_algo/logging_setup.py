"""Structured JSON logging with secret redaction.

Secrets must never reach logs. Two layers:
1. Exact-value redaction for every secret registered via `register_secret`.
2. Pattern redaction for `app_id:token` credentials, bearer tokens and `key=value` pairs
   whose key looks sensitive.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from datetime import UTC, datetime
from typing import Any

REDACTED = "***REDACTED***"

_secrets: set[str] = set()
_lock = threading.Lock()

_PATTERNS = [
    # FYERS header form  APPID-100:eyJ...  (token is a JWT-like string)
    re.compile(r"\b[A-Z0-9]{4,}-\d{3}:[A-Za-z0-9_\-\.=]{20,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-\.=]{12,}"),
    re.compile(
        r"(?i)(access_token|refresh_token|secret_key|secret|appidhash|auth_code|authorization|"
        r"password|pin|totp)(['\"]?\s*[:=]\s*['\"]?)([^\s'\",}&]+)"
    ),
    re.compile(r"(?i)([?&](?:auth_code|code|access_token)=)([^&\s]+)"),
]


def register_secret(value: str | None) -> None:
    """Add a secret value to the exact-match redaction list (ignored if too short)."""
    if value and len(value) >= 6:
        with _lock:
            _secrets.add(value)


def clear_secrets() -> None:
    with _lock:
        _secrets.clear()


def redact(text: str) -> str:
    """Return `text` with registered secrets and credential-looking patterns masked."""
    with _lock:
        secrets = sorted(_secrets, key=len, reverse=True)
    for s in secrets:
        text = text.replace(s, REDACTED)
    text = _PATTERNS[0].sub(REDACTED, text)
    text = _PATTERNS[1].sub(REDACTED, text)
    text = _PATTERNS[2].sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _PATTERNS[3].sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        if record.exc_info:
            # Pre-render the traceback so we can redact it too.
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for k, v in record.__dict__.items():
            if k not in _RESERVED and not k.startswith("_"):
                payload[k] = redact(v) if isinstance(v, str) else v
        if record.exc_text:
            payload["exc"] = record.exc_text
        return json.dumps(payload, default=str)


def setup_logging(level: str = "INFO", json_logs: bool = True) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(
        JsonFormatter()
        if json_logs
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root.addHandler(handler)
    root.setLevel(level.upper())
