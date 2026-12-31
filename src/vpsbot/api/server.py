from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

from aiohttp import web
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vpsbot.api.access_log import RedactingAccessLogger
from vpsbot.api.auth import extract_bearer_token, match_named_key, query_contains_secret
from vpsbot.api.client_ip import parse_trusted_proxies, resolve_client_ip
from vpsbot.api.idempotency import (
    IdempotencyError,
    abort_idempotent_request,
    begin_idempotent_request,
    finish_idempotent_request,
    normalize_idempotency_key,
    request_hash,
)
from vpsbot.api.lockout import AuthLockout
from vpsbot.api.rate_limit import RateLimiter
from vpsbot.config import (
    Settings,
    assert_reminder_api_bind_allowed,
    validate_reminder_api_key,
)
from vpsbot.reminders.intake import (
    create_owner_reminders_from_text,
    owner_timezone,
    reminder_payload,
)
from vpsbot.reminders.service import cancel_reminder, get_reminder, list_active_reminders
from vpsbot.scheduler.service import BotScheduler

logger = logging.getLogger(__name__)
_API_KEY_NAME = web.RequestKey("api_key_name", str)

_FORBIDDEN_BODY_FIELDS = {
    "user_id",
    "chat_id",
    "notify_chat_id",
    "telegram_user_id",
    "owner_id",
}


@dataclass
class ReminderApiHandle:
    runner: web.AppRunner
    host: str
    port: int

    async def cleanup(self) -> None:
        await self.runner.cleanup()


def _json_error(status: str, http_status: int, error: str) -> web.Response:
    return web.json_response({"status": status, "error": error}, status=http_status)


def _client_source(request: web.Request, trusted_proxies) -> str:
    return resolve_client_ip(request.remote, request.headers, trusted_proxies)


def _require_api_keys(settings: Settings) -> tuple[tuple[str, str], ...]:
    keys = settings.configured_reminder_api_keys()
    if not keys:
        raise RuntimeError(
            "Reminder API cannot start without REMINDER_API_KEY or REMINDER_API_KEYS."
        )
    for name, key in keys:
        validate_reminder_api_key(key, env_name=f"reminder API key '{name}'")
    return keys


def create_reminder_api_app(
    *,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    scheduler: BotScheduler,
) -> web.Application:
    named_keys = _require_api_keys(settings)

    limiter = RateLimiter(settings.reminder_api_rate_limit_per_minute)
    lockout = AuthLockout(
        settings.reminder_api_auth_fail_limit,
        settings.reminder_api_auth_lockout_seconds,
    )
    trusted_proxies = parse_trusted_proxies(settings.reminder_api_trusted_proxies)
    create_lock = asyncio.Lock()

    @web.middleware
    async def security_middleware(request: web.Request, handler):
        source = _client_source(request, trusted_proxies)
        if not limiter.allow(source):
            return _json_error("error", 429, "Too many requests")
        if query_contains_secret(request.query, named_keys):
            return _json_error("invalid", 400, "API key must be sent in a header.")
        if request.path != "/health":
            if lockout.is_locked(source):
                return _json_error(
                    "error",
                    429,
                    "Too many failed authentication attempts. Try again later.",
                )
            provided = extract_bearer_token(request.headers)
            key_name = (
                match_named_key(provided, named_keys) if provided is not None else None
            )
            if key_name is None:
                lockout.record_failure(source)
                logger.info(
                    "Reminder API unauthorized method=%s path=%s",
                    request.method,
                    request.path,
                )
                return _json_error("unauthorized", 401, "Unauthorized")
            lockout.record_success(source)
            request[_API_KEY_NAME] = key_name
        try:
            return await handler(request)
        except web.HTTPRequestEntityTooLarge:
            return _json_error("invalid", 413, "Request body is too large.")
        except web.HTTPException:
            raise
        except Exception:
            logger.exception("Reminder API request failed")
            return _json_error("error", 500, "Internal error")

    app = web.Application(
        middlewares=[security_middleware],
        client_max_size=settings.reminder_api_max_body_bytes,
    )

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def list_reminders(_request: web.Request) -> web.Response:
        default_tz = await owner_timezone(session_factory, settings)
        async with session_factory() as session:
            reminders = await list_active_reminders(
                session, settings.telegram_admin_user_id
            )
        return web.json_response(
            {
                "status": "ok",
                "reminders": [
                    reminder_payload(reminder, default_tz) for reminder in reminders
                ],
            }
        )

    async def create_reminder(request: web.Request) -> web.Response:
        key_name = request.get(_API_KEY_NAME, "unknown")
        try:
            idempotency_key = normalize_idempotency_key(
                request.headers.get("Idempotency-Key")
            )
        except IdempotencyError as exc:
            return _json_error(exc.status, exc.http_status, exc.error)

        if request.content_length is not None and (
            request.content_length > settings.reminder_api_max_body_bytes
        ):
            return _json_error("invalid", 413, "Request body is too large.")

        try:
            payload = await request.json()
        except json.JSONDecodeError:
            return _json_error("invalid", 400, "Request body must be JSON.")
        except Exception:
            return _json_error("invalid", 400, "Request body must be JSON.")

        if not isinstance(payload, dict):
            return _json_error("invalid", 400, "Request body must be a JSON object.")
        extra = sorted(field for field in payload if field in _FORBIDDEN_BODY_FIELDS)
        if extra:
            return _json_error(
                "invalid",
                400,
                "The API always uses the configured owner. Do not send a user or chat id.",
            )
        text = payload.get("text")
        if not isinstance(text, str):
            return _json_error("invalid", 400, "Field 'text' is required.")
        text = text.strip()
        if not text:
            return _json_error("invalid", 400, "Reminder text is empty.")

        payload_hash = request_hash({"text": text})
        async with create_lock:
            try:
                replay = await begin_idempotent_request(
                    session_factory,
                    key=idempotency_key,
                    payload_hash=payload_hash,
                    in_progress_ttl_seconds=(
                        settings.reminder_api_idempotency_in_progress_seconds
                    ),
                )
            except IdempotencyError as exc:
                return _json_error(exc.status, exc.http_status, exc.error)
            if replay is not None:
                status_code, body = replay
                logger.info(
                    "Reminder API create replay key_name=%s status=%s",
                    key_name,
                    body.get("status"),
                )
                return web.json_response(body, status=status_code)

            try:
                outcome = await create_owner_reminders_from_text(
                    text=text,
                    settings=settings,
                    session_factory=session_factory,
                    scheduler=scheduler,
                    created_via_api=True,
                    max_pending=settings.reminder_api_max_pending,
                    max_schedules_per_request=(
                        settings.reminder_api_max_schedules_per_request
                    ),
                )
                body: dict = {"status": outcome.status}
                if outcome.error:
                    body["error"] = outcome.error
                if outcome.timezone:
                    body["timezone"] = outcome.timezone
                if outcome.preview:
                    body["preview"] = outcome.preview
                reminder_ids: list[int] = []
                if outcome.reminders:
                    default_tz = outcome.timezone or settings.timezone
                    body["reminders"] = [
                        reminder_payload(reminder, default_tz)
                        for reminder in outcome.reminders
                    ]
                    reminder_ids = [reminder.id for reminder in outcome.reminders]
                await finish_idempotent_request(
                    session_factory,
                    key=idempotency_key,
                    status_code=outcome.http_status,
                    body=body,
                )
                logger.info(
                    "Reminder API create key_name=%s reminder_ids=%s status=%s",
                    key_name,
                    reminder_ids,
                    outcome.status,
                )
                return web.json_response(body, status=outcome.http_status)
            except Exception:
                await abort_idempotent_request(session_factory, key=idempotency_key)
                raise

    async def cancel_one(request: web.Request) -> web.Response:
        key_name = request.get(_API_KEY_NAME, "unknown")
        raw_id = request.match_info.get("reminder_id", "")
        if not raw_id.isdigit():
            return _json_error("invalid", 400, "Reminder id must be a number.")
        reminder_id = int(raw_id)
        async with session_factory() as session:
            reminder = await get_reminder(
                session, reminder_id, settings.telegram_admin_user_id
            )
            if reminder is None:
                logger.info(
                    "Reminder API cancel key_name=%s reminder_id=%s status=not_found",
                    key_name,
                    reminder_id,
                )
                return _json_error("not_found", 404, "Reminder not found.")
            await cancel_reminder(session, reminder)
        await scheduler.unschedule_reminder(reminder_id)
        logger.info(
            "Reminder API cancel key_name=%s reminder_id=%s status=cancelled",
            key_name,
            reminder_id,
        )
        return web.json_response({"status": "cancelled", "id": reminder_id})

    app.router.add_get("/health", health)
    app.router.add_get("/v1/reminders", list_reminders)
    app.router.add_post("/v1/reminders", create_reminder)
    app.router.add_delete("/v1/reminders/{reminder_id}", cancel_one)
    return app


async def start_reminder_api(
    *,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    scheduler: BotScheduler,
) -> ReminderApiHandle | None:
    """Start the private API when a key is configured. Otherwise leave it off."""
    if not settings.reminder_api_enabled:
        logger.info("Reminder API is disabled")
        return None

    _require_api_keys(settings)
    assert_reminder_api_bind_allowed(
        settings.reminder_api_bind, settings.reminder_api_allow_nonlocal_bind
    )

    app = create_reminder_api_app(
        settings=settings,
        session_factory=session_factory,
        scheduler=scheduler,
    )
    runner = web.AppRunner(app, access_log_class=RedactingAccessLogger)
    await runner.setup()
    site = web.TCPSite(runner, settings.reminder_api_bind, settings.reminder_api_port)
    await site.start()
    sockets = site._server.sockets if site._server is not None else None
    bound_port = settings.reminder_api_port
    if sockets:
        bound_port = sockets[0].getsockname()[1]
    logger.info(
        "Reminder API listening on %s:%s",
        settings.reminder_api_bind,
        bound_port,
    )
    return ReminderApiHandle(
        runner=runner,
        host=settings.reminder_api_bind,
        port=bound_port,
    )
