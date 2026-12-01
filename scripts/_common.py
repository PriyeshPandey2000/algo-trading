"""Shared bootstrap for CLI scripts."""

from __future__ import annotations

import argparse
from pathlib import Path

from india_algo.config import AppSettings, FyersCredentials, load_dotenv, load_settings
from india_algo.logging_setup import setup_logging


def base_parser(desc: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=desc)
    p.add_argument("--config", default="config/settings.yaml")
    return p


def bootstrap(config: str) -> AppSettings:
    load_dotenv(Path(".env"))
    s = load_settings(config)
    setup_logging(s.logging.level, s.logging.json_logs)
    return s


def credentials() -> FyersCredentials:
    try:
        return FyersCredentials.from_env()
    except ValueError as e:
        raise SystemExit(f"CONFIG: {e}") from None
