from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vpsbot.db.models import ApiIdempotencyRecord

_MAX_KEY_LENGTH = 128


class IdempotencyError(Exception):
    def __init__(self, status: str, http_status: int, error: str) -> None:
        super().__init__(error)
        self.status = status
        self.http_status = http_status
        self.error = error


def normalize_idempotency_key(raw: str | None) -> str:
    if raw is None or not raw.strip():
        raise IdempotencyError(
            "invalid",
            400,
            "Idempotency-Key header is required.",
        )
    key = raw.strip()
    if len(key) > _MAX_KEY_LENGTH:
        raise IdempotencyError("invalid", 400, "Idempotency-Key is too long.")
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in key):
        raise IdempotencyError(
            "invalid",
            400,
            "Idempotency-Key must be printable ASCII.",
        )
    return key


def request_hash(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def begin_idempotent_request(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    key: str,
    payload_hash: str,
    in_progress_ttl_seconds: int = 300,
) -> tuple[int, dict] | None:
    """Reserve a key. Return a stored response when this is a retry."""
    now = datetime.now(ZoneInfo("UTC"))
    async with session_factory() as session:
        existing = await session.get(ApiIdempotencyRecord, key)
        if existing is not None:
            if _in_progress_expired(existing, now, in_progress_ttl_seconds):
                await session.delete(existing)
                await session.commit()
            else:
                return _replay_or_conflict(existing, payload_hash)
        session.add(
            ApiIdempotencyRecord(
                key=key,
                request_hash=payload_hash,
                status_code=None,
                response_json=None,
                created_at=now,
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = await session.get(ApiIdempotencyRecord, key)
            if existing is None:
                raise IdempotencyError("error", 500, "Internal error")
            if _in_progress_expired(existing, now, in_progress_ttl_seconds):
                await session.delete(existing)
                await session.commit()
                session.add(
                    ApiIdempotencyRecord(
                        key=key,
                        request_hash=payload_hash,
                        status_code=None,
                        response_json=None,
                        created_at=now,
                    )
                )
                await session.commit()
                return None
            return _replay_or_conflict(existing, payload_hash)
    return None


async def finish_idempotent_request(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    key: str,
    status_code: int,
    body: dict,
) -> None:
    async with session_factory() as session:
        row = await session.get(ApiIdempotencyRecord, key)
        if row is None:
            return
        row.status_code = status_code
        row.response_json = json.dumps(body)
        await session.commit()


async def abort_idempotent_request(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    key: str,
) -> None:
    async with session_factory() as session:
        row = await session.get(ApiIdempotencyRecord, key)
        if row is not None and row.response_json is None:
            await session.delete(row)
            await session.commit()


def _in_progress_expired(
    existing: ApiIdempotencyRecord,
    now: datetime,
    ttl_seconds: int,
) -> bool:
    if existing.response_json is not None and existing.status_code is not None:
        return False
    created = existing.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=ZoneInfo("UTC"))
    return now - created >= timedelta(seconds=max(1, ttl_seconds))


def _replay_or_conflict(
    existing: ApiIdempotencyRecord,
    payload_hash: str,
) -> tuple[int, dict]:
    if existing.request_hash != payload_hash:
        raise IdempotencyError(
            "conflict",
            409,
            "Idempotency-Key was already used with different reminder text.",
        )
    if existing.response_json is None or existing.status_code is None:
        raise IdempotencyError(
            "in_progress",
            409,
            "A matching create request is already in progress.",
        )
    body = json.loads(existing.response_json)
    body["idempotent_replay"] = True
    return existing.status_code, body
