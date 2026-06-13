"""Load worker configuration from environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "yes", "true", "on"}


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    return int(raw)


@dataclass(frozen=True)
class Config:
    phone_iac: str
    phone: str
    password: str
    api_base: str
    poll_interval: timedelta
    fallback_timeout: timedelta
    dry_run: bool
    env_path: Path


def load_config(env_path: Path | None = None) -> Config:
    """Load configuration from .env and process environment."""
    if env_path is None:
        env_path = Path(__file__).resolve().parent.parent / ".env"

    if env_path.is_file():
        from dotenv import load_dotenv

        load_dotenv(env_path)

    phone_iac = _env("CATLINK_PHONE_IAC")
    phone = _env("CATLINK_PHONE")
    password = _env("CATLINK_PASSWORD")
    api_base = _env("CATLINK_API_BASE")

    missing = [
        name
        for name, value in [
            ("CATLINK_PHONE_IAC", phone_iac),
            ("CATLINK_PHONE", phone),
            ("CATLINK_PASSWORD", password),
            ("CATLINK_API_BASE", api_base),
        ]
        if not value
    ]
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

    poll_seconds = max(10, _env_int("CATLINK_POLL_INTERVAL_SECONDS", 60))
    fallback_minutes = max(1, _env_int("CATLINK_FALLBACK_TIMEOUT_MINUTES", 15))

    return Config(
        phone_iac=phone_iac,
        phone=phone,
        password=password,
        api_base=api_base,
        poll_interval=timedelta(seconds=poll_seconds),
        fallback_timeout=timedelta(minutes=fallback_minutes),
        dry_run=_env_bool("CATLINK_DRY_RUN"),
        env_path=env_path,
    )
