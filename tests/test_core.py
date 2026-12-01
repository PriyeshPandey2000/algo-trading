"""timeutil, logging redaction, config."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import yaml
from conftest import ist
from pydantic import ValidationError

from india_algo.config import AppSettings, FyersCredentials, load_settings
from india_algo.logging_setup import JsonFormatter, RedactingFilter, redact, register_secret
from india_algo.timeutil import epoch_to_ist_date, latest_final_session, next_token_expiry

ROOT = Path(__file__).resolve().parents[1]


# ---- time -----------------------------------------------------------------------------
def test_latest_final_session_before_and_after_close():
    # Wed 2026-12-02: before 15:45 -> Tuesday; after -> Wednesday
    assert latest_final_session(ist(2026, 12, 2, 12, 0)).isoformat() == "2026-12-01"
    assert latest_final_session(ist(2026, 12, 2, 15, 44)).isoformat() == "2026-12-01"
    assert latest_final_session(ist(2026, 12, 2, 15, 45)).isoformat() == "2026-12-02"


def test_latest_final_session_skips_weekend():
    assert latest_final_session(ist(2026, 12, 6, 20, 0)).isoformat() == "2026-12-04"  # Sunday->Fri


def test_token_expiry_next_0630():
    assert next_token_expiry(ist(2026, 12, 1, 9, 0)) == ist(2026, 12, 2, 6, 30)
    assert next_token_expiry(ist(2026, 12, 1, 5, 0)) == ist(2026, 12, 1, 6, 30)
    assert next_token_expiry(ist(2026, 12, 1, 6, 30)) == ist(2026, 12, 2, 6, 30)


def test_epoch_midnight_utc_maps_to_same_ist_date():
    # FYERS doc example epoch 1690934400 = 2023-08-02 00:00 UTC = 05:30 IST same day
    assert epoch_to_ist_date(1690934400).isoformat() == "2023-08-02"


# ---- redaction ------------------------------------------------------------------------
def test_redact_registered_and_patterns():
    register_secret("supersecretvalue123")
    assert "supersecretvalue123" not in redact("x supersecretvalue123 y")
    tok = "eyJhbGciOiJIUzI1NiJ9.abcdefghijklmnop.qrstuvwxyz0123"
    assert tok not in redact(f"Authorization: ABCD1234EF-100:{tok}")
    assert "abc123" not in redact("access_token=abc123xyz&foo=1")
    assert "AUTHCODE9" not in redact("http://x/?auth_code=AUTHCODE9&state=s")
    assert "hunter22" not in redact('{"secret_key": "hunter22"}')


def test_logging_filter_and_json_formatter_redact_extras():
    register_secret("tok-abcdef-123456")
    rec = logging.LogRecord("t", logging.INFO, "", 0, "got %s", ("tok-abcdef-123456",), None)
    rec.err = "failed with tok-abcdef-123456"
    RedactingFilter().filter(rec)
    out = JsonFormatter().format(rec)
    assert "tok-abcdef-123456" not in out
    assert json.loads(out)["level"] == "INFO"


# ---- config ---------------------------------------------------------------------------
def test_shipped_settings_load():
    s = load_settings(ROOT / "config/settings.yaml")
    assert s.fyers.plan == "standard"
    assert s.universe.benchmark == "NSE:NIFTY50-INDEX"


def test_unknown_key_rejected(tmp_path):
    raw = yaml.safe_load((ROOT / "config/settings.yaml").read_text())
    raw["fyers"]["rate_limt_safety"] = 1.0  # typo
    with pytest.raises(ValidationError):
        AppSettings.model_validate(raw)


@pytest.mark.parametrize("bad", [{"rate_limit_safety": 1.5}, {"history_chunk_days": 400},
                                 {"plan": "gold"}])
def test_invalid_values_rejected(bad):
    raw = yaml.safe_load((ROOT / "config/settings.yaml").read_text())
    raw["fyers"].update(bad)
    with pytest.raises(ValidationError):
        AppSettings.model_validate(raw)


def test_bad_symbol_format_rejected():
    raw = yaml.safe_load((ROOT / "config/settings.yaml").read_text())
    raw["universe"]["extra_symbols"] = ["SBIN"]
    with pytest.raises(ValidationError):
        AppSettings.model_validate(raw)


def test_credentials_from_env_and_secret_not_in_repr():
    env = {"FYERS_APP_ID": "ABCD-100", "FYERS_SECRET_KEY": "s3cr3t-value-xyz",
           "FYERS_REDIRECT_URI": "http://127.0.0.1:8080/"}
    c = FyersCredentials.from_env(env)
    assert "s3cr3t-value-xyz" not in repr(c) and "s3cr3t-value-xyz" not in str(c)
    assert "s3cr3t-value-xyz" not in redact("leak s3cr3t-value-xyz")  # auto-registered


def test_credentials_missing_env():
    with pytest.raises(ValueError, match="FYERS_SECRET_KEY"):
        FyersCredentials.from_env({"FYERS_APP_ID": "a", "FYERS_REDIRECT_URI": "b"})
