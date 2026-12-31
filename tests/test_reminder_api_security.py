from __future__ import annotations

import inspect
import logging
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vpsbot.api.auth import keys_match, match_named_key
from vpsbot.api.server import create_reminder_api_app, start_reminder_api
from vpsbot.config import Settings, load_settings, validate_reminder_api_key
from vpsbot.db.models import ApiIdempotencyRecord, RecurrenceKind, Reminder
from vpsbot.db.session import init_db
from vpsbot.reminders.delivery import deliver_reminder
from vpsbot.scheduler.service import BotScheduler

OWNER_ID = 4242
OTHER_USER_ID = 9999
API_KEY = "VpSbotTestKey_9f3aK2mQ7xL1nP0wYz"
API_KEY_B = "VpSbotTestKey_8e2bJ1lP6wK0mN9vXy"
AUTH = {"Authorization": f"Bearer {API_KEY}"}
AUTH_B = {"Authorization": f"Bearer {API_KEY_B}"}
ROOT = Path(__file__).resolve().parents[1]


def _settings(db_path: Path, **kwargs) -> Settings:
    base = {
        "telegram_bot_token": "x",
        "telegram_admin_user_id": OWNER_ID,
        "openai_api_key": "x",
        "timezone": "Asia/Singapore",
        "digest_time": "08:00",
        "digest_send_empty": False,
        "rss_poll_interval_minutes": 30,
        "database_path": db_path,
        "jev_enabled": False,
        "typesafe_api_key": None,
        "jev_model": "jev-latest",
        "jev_confidence_auto": 0.85,
        "jev_confidence_min": 0.60,
        "jev_timeout_seconds": 30.0,
        "digest_group_chat_id": None,
        "reminder_retention_days": 90,
        "scheduler_audit_retention_days": 30,
        "reminder_api_key": API_KEY,
        "reminder_api_bind": "127.0.0.1",
        "reminder_api_port": 0,
        "reminder_api_rate_limit_per_minute": 60,
        "reminder_api_max_body_bytes": 4096,
        "reminder_api_allow_nonlocal_bind": False,
        "reminder_api_max_pending": 200,
        "reminder_api_max_schedules_per_request": 8,
        "reminder_api_auth_fail_limit": 5,
        "reminder_api_auth_lockout_seconds": 60,
        "reminder_api_idempotency_in_progress_seconds": 300,
    }
    base.update(kwargs)
    return Settings(**base)


def _future_text(task: str = "call mom") -> str:
    when = datetime.now(ZoneInfo("Asia/Singapore")) + timedelta(days=2)
    return f"{task} on {when.strftime('%-d %b %Y')} at 5pm"


def _base_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", str(OWNER_ID))
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("TIMEZONE", "Asia/Singapore")
    monkeypatch.setenv("DIGEST_TIME", "08:00")
    monkeypatch.setenv("RSS_POLL_INTERVAL_MINUTES", "30")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "bot.db"))
    monkeypatch.delenv("REMINDER_API_KEY", raising=False)
    monkeypatch.delenv("REMINDER_API_KEYS", raising=False)


async def _start_client(settings: Settings):
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = BotScheduler(settings, session_factory)
    scheduler.start()
    app = create_reminder_api_app(
        settings=settings,
        session_factory=session_factory,
        scheduler=scheduler,
    )
    server = TestServer(app)
    client = TestClient(server)
    await client.start_server()
    return client, scheduler, engine, session_factory


async def _create(client: TestClient, text: str, key: str, headers: dict | None = None):
    merged = {**AUTH, "Idempotency-Key": key}
    if headers:
        merged.update(headers)
    return await client.post("/v1/reminders", json={"text": text}, headers=merged)


def test_compose_publishes_localhost_only():
    for name in ("docker-compose.yml", "docker-compose.prod.yml"):
        text = (ROOT / name).read_text()
        assert "127.0.0.1:8787:8787" in text
        assert "0.0.0.0:8787" not in text


def test_constant_time_compare_handles_length_mismatch():
    source = inspect.getsource(keys_match)
    assert "hmac.compare_digest" in source
    assert keys_match(API_KEY, API_KEY) is True
    assert keys_match("short", API_KEY) is False
    assert keys_match(API_KEY + "extra", API_KEY) is False
    assert keys_match("x" * len(API_KEY), API_KEY) is False
    assert match_named_key(API_KEY, (("default", API_KEY), ("phone", API_KEY_B))) == "default"
    assert match_named_key(API_KEY_B, (("default", API_KEY), ("phone", API_KEY_B))) == "phone"
    assert match_named_key("nope", (("default", API_KEY),)) is None


@pytest.mark.asyncio
async def test_existing_rate_limit_and_body_cap(tmp_path):
    settings = _settings(tmp_path / "bot.db", reminder_api_rate_limit_per_minute=2)
    client, scheduler, engine, _session = await _start_client(settings)
    try:
        first = await client.get("/v1/reminders", headers=AUTH)
        second = await client.get("/v1/reminders", headers=AUTH)
        third = await client.get("/v1/reminders", headers=AUTH)
        assert first.status == 200
        assert second.status == 200
        assert third.status == 429
        assert (await third.json())["error"] == "Too many requests"
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()

    settings = _settings(tmp_path / "bot2.db")
    client, scheduler, engine, _session = await _start_client(settings)
    try:
        huge = "x" * 5000
        too_big = await client.post(
            "/v1/reminders",
            data=huge,
            headers={**AUTH, "Content-Type": "application/json", "Idempotency-Key": "big-1"},
        )
        assert too_big.status == 413
        unauth_huge = await client.post(
            "/v1/reminders",
            data=huge,
            headers={"Content-Type": "application/json"},
        )
        assert unauth_huge.status == 401
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_body_is_not_parsed_before_auth(tmp_path):
    settings = _settings(tmp_path / "bot.db")
    client, scheduler, engine, _session = await _start_client(settings)
    try:
        response = await client.post(
            "/v1/reminders",
            data="not-json",
            headers={"Content-Type": "application/json"},
        )
        assert response.status == 401
        body = await response.json()
        assert body["error"] == "Unauthorized"
        assert "JSON" not in body["error"]
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_failed_auth_counts_against_rate_limit_and_locks_out(tmp_path):
    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_rate_limit_per_minute=4,
        reminder_api_auth_fail_limit=3,
        reminder_api_auth_lockout_seconds=60,
    )
    client, scheduler, engine, _session = await _start_client(settings)
    try:
        for _ in range(3):
            failed = await client.get(
                "/v1/reminders",
                headers={"Authorization": "Bearer wrong-key-value-not-the-real-one"},
            )
            assert failed.status == 401
        locked = await client.get("/v1/reminders", headers=AUTH)
        assert locked.status == 429
        assert "authentication" in (await locked.json())["error"].lower()
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()

    settings = _settings(
        tmp_path / "bot2.db",
        reminder_api_rate_limit_per_minute=3,
        reminder_api_auth_fail_limit=10,
    )
    client, scheduler, engine, _session = await _start_client(settings)
    try:
        for _ in range(3):
            failed = await client.get(
                "/v1/reminders",
                headers={"Authorization": "Bearer wrong-key-value-not-the-real-one"},
            )
            assert failed.status == 401
        limited = await client.get("/v1/reminders", headers=AUTH)
        assert limited.status == 429
        assert (await limited.json())["error"] == "Too many requests"
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_logs_never_include_secrets_or_reminder_text(tmp_path, caplog):
    import httpx

    secret_text = "super secret reminder text XYZ"
    idem = "idem-secret-value-should-not-log"
    settings = _settings(tmp_path / "live.db", reminder_api_port=0)
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = BotScheduler(settings, session_factory)
    scheduler.start()
    handle = await start_reminder_api(
        settings=settings,
        session_factory=session_factory,
        scheduler=scheduler,
    )
    assert handle is not None
    base = f"http://127.0.0.1:{handle.port}"
    caplog.set_level(logging.DEBUG)
    try:
        async with httpx.AsyncClient() as client:
            await client.get(
                f"{base}/v1/reminders?api_key={API_KEY}",
                headers={"Authorization": f"Bearer {API_KEY}"},
            )
            await client.get(
                f"{base}/v1/reminders",
                headers={"Authorization": "Bearer wrong-key-value-not-the-real-one"},
            )
            created = await client.post(
                f"{base}/v1/reminders",
                headers={**AUTH, "Idempotency-Key": idem},
                json={"text": _future_text(secret_text)},
            )
            assert created.status_code == 201
            reminder_id = created.json()["reminders"][0]["id"]
            cancelled = await client.delete(
                f"{base}/v1/reminders/{reminder_id}", headers=AUTH
            )
            assert cancelled.status_code == 200
    finally:
        await handle.cleanup()
        scheduler.shutdown()
        await engine.dispose()

    app_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(("vpsbot", "aiohttp"))
    )
    assert API_KEY not in app_logs
    assert "wrong-key-value-not-the-real-one" not in app_logs
    assert idem not in app_logs
    assert secret_text not in app_logs
    assert "Authorization" not in app_logs
    assert "Bearer" not in app_logs
    assert str(reminder_id) in app_logs
    assert "scheduled" in app_logs
    assert "cancelled" in app_logs
    assert "key_name=default" in app_logs
    assert "Reminder API access GET /v1/reminders 400" in app_logs
    assert "api_key=" not in app_logs


@pytest.mark.asyncio
async def test_api_created_reminders_are_delivered_as_plain_text(tmp_path):
    settings = _settings(tmp_path / "bot.db")
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(ZoneInfo("UTC"))
    injected = '<b>bold</b> <a href="https://evil.example">click</a>'
    async with session_factory() as session:
        api_row = Reminder(
            user_id=OWNER_ID,
            chat_id=OWNER_ID,
            notify_chat_id=OWNER_ID,
            message=injected,
            next_fire_at=now,
            recurrence=RecurrenceKind.NONE.value,
            created_at=now,
            active=True,
            created_via_api=True,
        )
        telegram_row = Reminder(
            user_id=OWNER_ID,
            chat_id=OWNER_ID,
            notify_chat_id=OWNER_ID,
            message="plain /r reminder",
            next_fire_at=now,
            recurrence=RecurrenceKind.NONE.value,
            created_at=now,
            active=True,
            created_via_api=False,
        )
        session.add_all([api_row, telegram_row])
        await session.commit()
        await session.refresh(api_row)
        await session.refresh(telegram_row)
        api_id = api_row.id
        telegram_id = telegram_row.id

    bot = AsyncMock()
    async with session_factory() as session:
        reminder = await session.get(Reminder, api_id)
        await deliver_reminder(session, bot, reminder, job_id="api")
    kwargs = bot.send_message.await_args.kwargs
    args = bot.send_message.await_args.args
    assert kwargs.get("parse_mode") is None
    assert injected in args[1]

    bot_r = AsyncMock()
    async with session_factory() as session:
        reminder = await session.get(Reminder, telegram_id)
        await deliver_reminder(session, bot_r, reminder, job_id="r")
    assert "parse_mode" not in bot_r.send_message.await_args.kwargs
    await engine.dispose()


@pytest.mark.asyncio
async def test_pending_and_per_request_caps(tmp_path):
    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_max_pending=2,
        reminder_api_max_schedules_per_request=2,
    )
    client, scheduler, engine, session_factory = await _start_client(settings)
    try:
        first = await _create(client, _future_text("one"), "cap-1")
        second = await _create(client, _future_text("two"), "cap-2")
        assert first.status == 201
        assert second.status == 201
        blocked = await _create(client, _future_text("three"), "cap-3")
        assert blocked.status == 409
        blocked_body = await blocked.json()
        assert blocked_body["status"] == "limit_reached"
        assert "pending API-created reminders" in blocked_body["error"]

        reminder_id = (await first.json())["reminders"][0]["id"]
        cancelled = await client.delete(f"/v1/reminders/{reminder_id}", headers=AUTH)
        assert cancelled.status == 200
        again = await _create(client, _future_text("four"), "cap-4")
        assert again.status == 201

        when = datetime.now(ZoneInfo("Asia/Singapore")) + timedelta(days=2)
        day = when.strftime("%-d %b %Y")
        too_many = await _create(
            client,
            f"{day} email send out 9am, 10am, 11am",
            "cap-slots",
        )
        assert too_many.status == 400
        too_many_body = await too_many.json()
        assert "at most 2 per request" in too_many_body["error"]
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()

    settings = _settings(tmp_path / "bot2.db", reminder_api_max_pending=1)
    client, scheduler, engine, session_factory = await _start_client(settings)
    try:
        now = datetime.now(ZoneInfo("UTC"))
        async with session_factory() as session:
            session.add(
                Reminder(
                    user_id=OWNER_ID,
                    chat_id=OWNER_ID,
                    notify_chat_id=OWNER_ID,
                    message="from telegram",
                    next_fire_at=now + timedelta(days=3),
                    recurrence=RecurrenceKind.NONE.value,
                    created_at=now,
                    active=True,
                    created_via_api=False,
                )
            )
            await session.commit()
        created = await _create(client, _future_text("api still allowed"), "cap-tg")
        assert created.status == 201
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_named_keys_can_be_revoked_independently(tmp_path, caplog):
    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_key=API_KEY,
        reminder_api_keys=(("phone", API_KEY_B),),
    )
    client, scheduler, engine, _session = await _start_client(settings)
    caplog.set_level(logging.INFO)
    try:
        listed_a = await client.get("/v1/reminders", headers=AUTH)
        listed_b = await client.get("/v1/reminders", headers=AUTH_B)
        assert listed_a.status == 200
        assert listed_b.status == 200
        created = await _create(
            client, _future_text("from phone"), "named-1", headers=AUTH_B
        )
        assert created.status == 201
        reminder_id = (await created.json())["reminders"][0]["id"]
        cancelled = await client.delete(
            f"/v1/reminders/{reminder_id}", headers=AUTH_B
        )
        assert cancelled.status == 200
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()

    assert "key_name=phone" in caplog.text
    assert API_KEY not in caplog.text
    assert API_KEY_B not in caplog.text

    revoked = _settings(
        tmp_path / "bot.db",
        reminder_api_key=API_KEY,
        reminder_api_keys=(),
    )
    client, scheduler, engine, _session = await _start_client(revoked)
    try:
        still_default = await client.get("/v1/reminders", headers=AUTH)
        gone = await client.get("/v1/reminders", headers=AUTH_B)
        assert still_default.status == 200
        assert gone.status == 401
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


def test_load_settings_named_keys_and_short_key_refusal(monkeypatch, tmp_path):
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("REMINDER_API_KEYS", f"phone:{API_KEY_B},laptop:{API_KEY}")
    settings = load_settings()
    assert settings.reminder_api_enabled is True
    assert settings.configured_reminder_api_keys() == (
        ("phone", API_KEY_B),
        ("laptop", API_KEY),
    )

    monkeypatch.setenv("REMINDER_API_KEYS", "phone:short-key")
    with pytest.raises(RuntimeError, match="too short"):
        load_settings()

    monkeypatch.setenv("REMINDER_API_KEYS", f"phone:{API_KEY_B}")
    monkeypatch.setenv("REMINDER_API_KEY", "tiny")
    with pytest.raises(RuntimeError, match="too short"):
        load_settings()


@pytest.mark.asyncio
async def test_short_key_and_nonlocal_bind_are_refused_at_start(tmp_path):
    with pytest.raises(RuntimeError, match="too short"):
        validate_reminder_api_key("short-key")
    settings = _settings(tmp_path / "bot.db", reminder_api_key="short-key")
    with pytest.raises(RuntimeError, match="too short"):
        create_reminder_api_app(
            settings=settings,
            session_factory=MagicMock(),
            scheduler=MagicMock(),
        )

    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_bind="0.0.0.0",
        reminder_api_allow_nonlocal_bind=False,
    )
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        with pytest.raises(RuntimeError, match="localhost"):
            await start_reminder_api(
                settings=settings,
                session_factory=session_factory,
                scheduler=MagicMock(),
            )
    finally:
        await engine.dispose()


def test_load_settings_refuses_nonlocal_bind(monkeypatch, tmp_path):
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("REMINDER_API_KEY", API_KEY)
    monkeypatch.setenv("REMINDER_API_BIND", "0.0.0.0")
    monkeypatch.setenv("REMINDER_API_ALLOW_NONLOCAL_BIND", "false")
    with pytest.raises(RuntimeError, match="localhost"):
        load_settings()


@pytest.mark.asyncio
async def test_stuck_in_progress_idempotency_expires(tmp_path):
    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_idempotency_in_progress_seconds=60,
    )
    client, scheduler, engine, session_factory = await _start_client(settings)
    try:
        text = _future_text("unstick me")
        from vpsbot.api.idempotency import request_hash

        stale = datetime.now(ZoneInfo("UTC")) - timedelta(minutes=10)
        async with session_factory() as session:
            session.add(
                ApiIdempotencyRecord(
                    key="stuck-1",
                    request_hash=request_hash({"text": text}),
                    status_code=None,
                    response_json=None,
                    created_at=stale,
                )
            )
            await session.commit()

        created = await _create(client, text, "stuck-1")
        assert created.status == 201
        body = await created.json()
        assert body["status"] == "scheduled"

        fresh_text = _future_text("still running")
        async with session_factory() as session:
            session.add(
                ApiIdempotencyRecord(
                    key="stuck-2",
                    request_hash=request_hash({"text": fresh_text}),
                    status_code=None,
                    response_json=None,
                    created_at=datetime.now(ZoneInfo("UTC")),
                )
            )
            await session.commit()
        blocked = await _create(client, fresh_text, "stuck-2")
        assert blocked.status == 409
        assert (await blocked.json())["status"] == "in_progress"
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_internal_errors_do_not_leak_details(tmp_path, monkeypatch):
    settings = _settings(tmp_path / "bot.db")
    client, scheduler, engine, _session = await _start_client(settings)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("secret-db-path /tmp/hidden.db")

    monkeypatch.setattr(
        "vpsbot.api.server.create_owner_reminders_from_text", boom
    )
    try:
        response = await _create(client, _future_text("boom"), "err-1")
        assert response.status == 500
        body = await response.json()
        assert body == {"status": "error", "error": "Internal error"}
        assert "hidden.db" not in str(body)
        assert "RuntimeError" not in str(body)
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_other_owner_ids_stay_unreachable(tmp_path):
    settings = _settings(tmp_path / "bot.db")
    client, scheduler, engine, session_factory = await _start_client(settings)
    try:
        now = datetime.now(ZoneInfo("UTC"))
        async with session_factory() as session:
            other = Reminder(
                user_id=OTHER_USER_ID,
                chat_id=OTHER_USER_ID,
                notify_chat_id=OTHER_USER_ID,
                message="secret other user reminder",
                next_fire_at=now + timedelta(days=3),
                recurrence=RecurrenceKind.NONE.value,
                created_at=now,
                active=True,
            )
            session.add(other)
            await session.commit()
            await session.refresh(other)
            other_id = other.id
        listed = await client.get("/v1/reminders", headers=AUTH)
        texts = [item["text"] for item in (await listed.json())["reminders"]]
        assert "secret other user reminder" not in texts
        cancel_other = await client.delete(f"/v1/reminders/{other_id}", headers=AUTH)
        assert cancel_other.status == 404
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


def test_client_ip_uses_forwarded_for_only_behind_trusted_proxy():
    from vpsbot.api.client_ip import parse_trusted_proxies, resolve_client_ip

    trusted = parse_trusted_proxies(None)
    assert (
        resolve_client_ip("172.18.0.1", {"X-Forwarded-For": "203.0.113.10"}, trusted)
        == "203.0.113.10"
    )
    assert (
        resolve_client_ip(
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.9, 203.0.113.10"},
            trusted,
        )
        == "203.0.113.10"
    )
    assert (
        resolve_client_ip("198.51.100.20", {"X-Forwarded-For": "203.0.113.10"}, trusted)
        == "198.51.100.20"
    )
    assert resolve_client_ip("127.0.0.1", {}, trusted) == "127.0.0.1"


@pytest.mark.asyncio
async def test_proxy_lockout_on_one_client_does_not_block_another(tmp_path):
    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_auth_fail_limit=5,
        reminder_api_rate_limit_per_minute=60,
    )
    client, scheduler, engine, _session = await _start_client(settings)
    client_a = {"X-Forwarded-For": "203.0.113.10"}
    client_b = {"X-Forwarded-For": "203.0.113.20"}
    try:
        for _ in range(5):
            failed = await client.get("/v1/reminders", headers=client_a)
            assert failed.status == 401
        locked_a = await client.get("/v1/reminders", headers={**AUTH, **client_a})
        assert locked_a.status == 429
        assert "authentication" in (await locked_a.json())["error"].lower()

        ok_b = await client.get("/v1/reminders", headers={**AUTH, **client_b})
        assert ok_b.status == 200
        created_b = await client.post(
            "/v1/reminders",
            json={"text": _future_text("from client b")},
            headers={**AUTH, **client_b, "Idempotency-Key": "proxy-b-1"},
        )
        assert created_b.status == 201
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_spoofed_forwarded_for_from_untrusted_peer_is_ignored(tmp_path):
    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_trusted_proxies="10.0.0.0/8",
        reminder_api_auth_fail_limit=5,
        reminder_api_rate_limit_per_minute=60,
    )
    client, scheduler, engine, _session = await _start_client(settings)
    try:
        for i in range(5):
            failed = await client.get(
                "/v1/reminders",
                headers={"X-Forwarded-For": f"198.51.100.{i+1}"},
            )
            assert failed.status == 401
        bypass = await client.get(
            "/v1/reminders",
            headers={**AUTH, "X-Forwarded-For": "203.0.113.99"},
        )
        assert bypass.status == 429
        assert "authentication" in (await bypass.json())["error"].lower()
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_rate_limit_is_per_forwarded_client(tmp_path):
    settings = _settings(tmp_path / "bot.db", reminder_api_rate_limit_per_minute=2)
    client, scheduler, engine, _session = await _start_client(settings)
    try:
        headers_a = {**AUTH, "X-Forwarded-For": "203.0.113.10"}
        headers_b = {**AUTH, "X-Forwarded-For": "203.0.113.20"}
        assert (await client.get("/v1/reminders", headers=headers_a)).status == 200
        assert (await client.get("/v1/reminders", headers=headers_a)).status == 200
        limited_a = await client.get("/v1/reminders", headers=headers_a)
        assert limited_a.status == 429
        assert (await limited_a.json())["error"] == "Too many requests"
        assert (await client.get("/v1/reminders", headers=headers_b)).status == 200
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


def test_load_settings_default_trusted_proxies(monkeypatch, tmp_path):
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("REMINDER_API_KEY", API_KEY)
    monkeypatch.delenv("REMINDER_API_TRUSTED_PROXIES", raising=False)
    settings = load_settings()
    assert "127.0.0.0/8" in settings.reminder_api_trusted_proxies
    assert "172.16.0.0/12" in settings.reminder_api_trusted_proxies
