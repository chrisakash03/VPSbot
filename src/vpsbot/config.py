from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

_LOOPBACK_BINDS = {"127.0.0.1", "::1", "localhost"}
_PLACEHOLDER_KEY_MARKERS = (
    "changeme",
    "change-me",
    "placeholder",
    "your-api-key",
    "your_api_key",
    "replace-me",
    "replace_me",
    "example-key",
    "example_key",
    "insert-key",
    "reminder-api-key",
    "todo-key",
)
_MIN_API_KEY_LENGTH = 32
_API_KEY_NAME = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_DEFAULT_API_KEY_NAME = "default"


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    telegram_admin_user_id: int
    openai_api_key: str
    timezone: str
    digest_time: str
    digest_send_empty: bool
    rss_poll_interval_minutes: int
    database_path: Path
    jev_enabled: bool
    typesafe_api_key: str | None
    jev_model: str
    jev_confidence_auto: float
    jev_confidence_min: float
    jev_timeout_seconds: float
    digest_group_chat_id: int | None
    reminder_retention_days: int
    scheduler_audit_retention_days: int
    reminder_api_key: str | None = None
    reminder_api_keys: tuple[tuple[str, str], ...] = ()
    reminder_api_bind: str = "127.0.0.1"
    reminder_api_port: int = 8787
    reminder_api_rate_limit_per_minute: int = 30
    reminder_api_max_body_bytes: int = 4096
    reminder_api_allow_nonlocal_bind: bool = False
    reminder_api_max_pending: int = 200
    reminder_api_max_schedules_per_request: int = 8
    reminder_api_auth_fail_limit: int = 5
    reminder_api_auth_lockout_seconds: int = 60
    reminder_api_idempotency_in_progress_seconds: int = 300
    reminder_api_trusted_proxies: str = "127.0.0.0/8,::1/128,172.16.0.0/12"
    reminder_api_chat_id: int | None = None
    reminder_api_thread_id: int | None = None

    @property
    def database_url_async(self) -> str:
        return f"sqlite+aiosqlite:///{self.database_path}"

    @property
    def database_url_sync(self) -> str:
        return f"sqlite:///{self.database_path}"

    @property
    def reminder_api_enabled(self) -> bool:
        return bool(self.configured_reminder_api_keys())

    def configured_reminder_api_keys(self) -> tuple[tuple[str, str], ...]:
        """Named keys from REMINDER_API_KEYS, plus REMINDER_API_KEY as 'default'."""
        items: list[tuple[str, str]] = []
        seen_values: set[str] = set()
        if self.reminder_api_key:
            items.append((_DEFAULT_API_KEY_NAME, self.reminder_api_key))
            seen_values.add(self.reminder_api_key)
        for name, key in self.reminder_api_keys:
            if key in seen_values:
                continue
            items.append((name, key))
            seen_values.add(key)
        return tuple(items)


def load_settings() -> Settings:
    db_path = Path(_require("DATABASE_PATH"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return Settings(
        telegram_bot_token=_require("TELEGRAM_BOT_TOKEN"),
        telegram_admin_user_id=int(_require("TELEGRAM_ADMIN_USER_ID")),
        openai_api_key=_require("OPENAI_API_KEY"),
        timezone=_require("TIMEZONE"),
        digest_time=_require("DIGEST_TIME"),
        digest_send_empty=_bool("DIGEST_SEND_EMPTY", False),
        rss_poll_interval_minutes=int(_require("RSS_POLL_INTERVAL_MINUTES")),
        database_path=db_path,
        jev_enabled=_bool("JEV_ENABLED", False),
        typesafe_api_key=os.getenv("TYPESAFE_API_KEY"),
        jev_model=os.getenv("JEV_MODEL", "jev-latest"),
        jev_confidence_auto=float(os.getenv("JEV_CONFIDENCE_AUTO", "0.85")),
        jev_confidence_min=float(os.getenv("JEV_CONFIDENCE_MIN", "0.60")),
        jev_timeout_seconds=float(os.getenv("JEV_TIMEOUT_SECONDS", "30")),
        digest_group_chat_id=_optional_int("DIGEST_GROUP_CHAT_ID"),
        reminder_retention_days=int(os.getenv("REMINDER_RETENTION_DAYS", "90")),
        scheduler_audit_retention_days=int(os.getenv("SCHEDULER_AUDIT_RETENTION_DAYS", "30")),
        reminder_api_key=_load_reminder_api_key(),
        reminder_api_keys=_load_reminder_api_keys(),
        reminder_api_bind=_load_reminder_api_bind(),
        reminder_api_port=_load_reminder_api_port(),
        reminder_api_rate_limit_per_minute=_positive_int(
            "REMINDER_API_RATE_LIMIT_PER_MINUTE", 30
        ),
        reminder_api_max_body_bytes=_positive_int("REMINDER_API_MAX_BODY_BYTES", 4096),
        reminder_api_allow_nonlocal_bind=_bool("REMINDER_API_ALLOW_NONLOCAL_BIND", False),
        reminder_api_max_pending=_positive_int("REMINDER_API_MAX_PENDING", 200),
        reminder_api_max_schedules_per_request=_positive_int(
            "REMINDER_API_MAX_SCHEDULES_PER_REQUEST", 8
        ),
        reminder_api_auth_fail_limit=_positive_int("REMINDER_API_AUTH_FAIL_LIMIT", 5),
        reminder_api_auth_lockout_seconds=_positive_int(
            "REMINDER_API_AUTH_LOCKOUT_SECONDS", 60
        ),
        reminder_api_idempotency_in_progress_seconds=_positive_int(
            "REMINDER_API_IDEMPOTENCY_IN_PROGRESS_SECONDS", 300
        ),
        reminder_api_trusted_proxies=_load_reminder_api_trusted_proxies(),
        reminder_api_chat_id=_optional_int("REMINDER_API_CHAT_ID"),
        reminder_api_thread_id=_load_reminder_api_thread_id(),
    )


def _optional_int(name: str) -> int | None:
    raw = os.getenv(name)
    if not raw or not raw.strip():
        return None
    return int(raw.strip())


def _load_reminder_api_thread_id() -> int | None:
    thread_id = _optional_int("REMINDER_API_THREAD_ID")
    if thread_id is None:
        return None
    if _optional_int("REMINDER_API_CHAT_ID") is None:
        raise RuntimeError(
            "REMINDER_API_THREAD_ID requires REMINDER_API_CHAT_ID to be set."
        )
    if thread_id < 1:
        raise RuntimeError("REMINDER_API_THREAD_ID must be a positive topic id.")
    return thread_id


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        value = default
    else:
        value = int(raw.strip())
    if value < 1:
        raise RuntimeError(f"{name} must be at least 1.")
    return value


def validate_reminder_api_key(key: str, *, env_name: str = "REMINDER_API_KEY") -> None:
    """Reject short, repeated, or placeholder API keys before the server starts."""
    if len(key) < _MIN_API_KEY_LENGTH:
        raise RuntimeError(
            f"{env_name} is too short. Use at least 32 characters, "
            "for example: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
        )
    lowered = key.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_KEY_MARKERS):
        raise RuntimeError(f"{env_name} looks like a placeholder. Generate a random key.")
    if len(set(key)) < 8:
        raise RuntimeError(f"{env_name} is too repetitive. Generate a random key.")
    classes = sum(
        (
            any(ch.islower() for ch in key),
            any(ch.isupper() for ch in key),
            any(ch.isdigit() for ch in key),
            any(not ch.isalnum() for ch in key),
        )
    )
    if classes < 2:
        raise RuntimeError(
            f"{env_name} is too weak. Use a mix of letters, digits, or symbols."
        )
    if re.fullmatch(r"(.)\1+", key):
        raise RuntimeError(f"{env_name} is too repetitive. Generate a random key.")


def _load_reminder_api_key() -> str | None:
    raw = os.getenv("REMINDER_API_KEY")
    if raw is None or not raw.strip():
        return None
    key = raw.strip()
    validate_reminder_api_key(key)
    return key


def _load_reminder_api_keys() -> tuple[tuple[str, str], ...]:
    raw = os.getenv("REMINDER_API_KEYS")
    if raw is None or not raw.strip():
        return ()
    entries: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    seen_values: set[str] = set()
    legacy = (os.getenv("REMINDER_API_KEY") or "").strip()
    if legacy:
        seen_values.add(legacy)
        seen_names.add(_DEFAULT_API_KEY_NAME)
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        if ":" not in item:
            raise RuntimeError(
                "REMINDER_API_KEYS entries must look like name:key, separated by commas."
            )
        name, _, key = item.partition(":")
        name = name.strip()
        key = key.strip()
        if not _API_KEY_NAME.fullmatch(name):
            raise RuntimeError(
                "REMINDER_API_KEYS names must be 1-32 letters, digits, '.', '_' or '-'."
            )
        if name in seen_names:
            raise RuntimeError(f"REMINDER_API_KEYS has a duplicate name: {name}")
        if not key:
            raise RuntimeError(f"REMINDER_API_KEYS entry '{name}' is missing a key.")
        validate_reminder_api_key(key, env_name=f"REMINDER_API_KEYS ({name})")
        if key in seen_values:
            raise RuntimeError("REMINDER_API_KEYS contains a duplicate key value.")
        seen_names.add(name)
        seen_values.add(key)
        entries.append((name, key))
    return tuple(entries)


def _load_reminder_api_bind() -> str:
    bind = (os.getenv("REMINDER_API_BIND") or "127.0.0.1").strip() or "127.0.0.1"
    allow_nonlocal = _bool("REMINDER_API_ALLOW_NONLOCAL_BIND", False)
    assert_reminder_api_bind_allowed(bind, allow_nonlocal)
    return bind


def assert_reminder_api_bind_allowed(bind: str, allow_nonlocal: bool) -> None:
    if bind not in _LOOPBACK_BINDS and not allow_nonlocal:
        raise RuntimeError(
            "REMINDER_API_BIND must be localhost unless "
            "REMINDER_API_ALLOW_NONLOCAL_BIND=true (Docker container bind only)."
        )


def _load_reminder_api_trusted_proxies() -> str:
    from vpsbot.api.client_ip import DEFAULT_TRUSTED_PROXIES, parse_trusted_proxies

    raw = os.getenv("REMINDER_API_TRUSTED_PROXIES")
    value = (raw or "").strip() or DEFAULT_TRUSTED_PROXIES
    parse_trusted_proxies(value)
    return value


def _load_reminder_api_port() -> int:
    raw = os.getenv("REMINDER_API_PORT", "8787").strip() or "8787"
    port = int(raw)
    if port < 1 or port > 65535:
        raise RuntimeError("REMINDER_API_PORT must be between 1 and 65535.")
    return port
