"""Validated configuration.

Non-secret settings live in YAML (`config/settings.yaml`); secrets only in environment
variables. Unknown keys are rejected so typos can't silently change behaviour.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from india_algo.logging_setup import register_secret


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FyersSettings(_Strict):
    plan: Literal["standard", "prime"] = "standard"
    rate_limit_safety: float = Field(0.8, gt=0.0, le=1.0)
    history_chunk_days: int = Field(360, ge=1, le=366)
    max_retries: int = Field(4, ge=0, le=10)
    rate_limit_backoff_s: float = Field(65.0, ge=1.0)
    state_dir: Path = Path(".state")


class DataSettings(_Strict):
    root: Path = Path("data/raw")
    reference_dir: Path = Path("data/reference")
    history_years: int = Field(5, ge=1, le=30)
    overlap_days: int = Field(15, ge=3, le=120)
    restate_tolerance: float = Field(0.002, gt=0.0, lt=0.5)
    jump_flag_down: float = Field(0.30, gt=0.0, lt=1.0)
    jump_flag_up: float = Field(0.50, gt=0.0)
    max_missing_ratio: float = Field(0.02, ge=0.0, le=1.0)


class UniverseSettings(_Strict):
    constituent_files: list[Path] = Field(default_factory=list)
    extra_symbols: list[str] = Field(default_factory=list)
    benchmark: str = "NSE:NIFTY50-INDEX"
    as_of: date

    @field_validator("extra_symbols", "benchmark")
    @classmethod
    def _fyers_format(cls, v: str | list[str]) -> str | list[str]:
        for s in [v] if isinstance(v, str) else v:
            if not s.startswith("NSE:") or "-" not in s:
                raise ValueError(f"expected FYERS symbol like 'NSE:SBIN-EQ', got {s!r}")
        return v


class LoggingSettings(_Strict):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_logs: bool = Field(True, alias="json")


class AppSettings(_Strict):
    fyers: FyersSettings = FyersSettings()
    data: DataSettings = DataSettings()
    universe: UniverseSettings
    logging: LoggingSettings = LoggingSettings()


class FyersCredentials(_Strict):
    """Loaded from environment; secrets are SecretStr and auto-registered for log redaction."""

    app_id: str
    secret_key: SecretStr
    redirect_uri: str

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> FyersCredentials:
        env = os.environ if env is None else env
        missing = [
            k for k in ("FYERS_APP_ID", "FYERS_SECRET_KEY", "FYERS_REDIRECT_URI") if not env.get(k)
        ]
        if missing:
            raise ValueError(f"missing environment variables: {', '.join(missing)} (see .env.example)")
        creds = cls(
            app_id=env["FYERS_APP_ID"].strip(),
            secret_key=SecretStr(env["FYERS_SECRET_KEY"].strip()),
            redirect_uri=env["FYERS_REDIRECT_URI"].strip(),
        )
        register_secret(creds.secret_key.get_secret_value())
        return creds


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env loader (KEY=VALUE lines). Existing environment wins; no value logging."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def load_settings(path: str | Path = "config/settings.yaml") -> AppSettings:
    raw = yaml.safe_load(Path(path).read_text())
    return AppSettings.model_validate(raw)
