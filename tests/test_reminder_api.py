from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vpsbot.api.server import create_reminder_api_app, start_reminder_api
from vpsbot.config import Settings, load_settings, validate_reminder_api_key
from vpsbot.db.models import RecurrenceKind, Reminder
from vpsbot.db.session import init_db
from vpsbot.reminders.schedule_spec import ParseSource, ReviewAction, ScheduleSpec
from vpsbot.scheduler.service import BotScheduler

OWNER_ID = 4242
OTHER_USER_ID = 9999
API_KEY = "VpSbotTestKey_9f3aK2mQ7xL1nP0wYz"
AUTH = {"Authorization": f"Bearer {API_KEY}"}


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
    }
    base.update(kwargs)
    return Settings(**base)


def _future_text(task: str = "call mom") -> str:
    when = datetime.now(ZoneInfo("Asia/Singapore")) + timedelta(days=2)
    return f"{task} on {when.strftime('%-d %b %Y')} at 5pm"


@pytest.fixture
async def api_env(tmp_path):
    db_path = tmp_path / "bot.db"
    settings = _settings(db_path)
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
    try:
        yield {
            "client": client,
            "settings": settings,
            "session_factory": session_factory,
            "scheduler": scheduler,
            "engine": engine,
        }
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


async def _create(client: TestClient, text: str, key: str, headers: dict | None = None):
    merged = {**AUTH, "Idempotency-Key": key}
    if headers:
        merged.update(headers)
    return await client.post("/v1/reminders", json={"text": text}, headers=merged)


@pytest.mark.asyncio
async def test_auth_failures(api_env):
    client = api_env["client"]
    missing = await client.get("/v1/reminders")
    assert missing.status == 401
    assert (await missing.json())["status"] == "unauthorized"

    wrong = await client.get(
        "/v1/reminders", headers={"Authorization": "Bearer wrong-key-value-not-the-real-one"}
    )
    assert wrong.status == 401

    query = await client.get(f"/v1/reminders?api_key={API_KEY}", headers=AUTH)
    assert query.status == 400
    body = await query.json()
    assert "header" in body["error"].lower()


@pytest.mark.asyncio
async def test_disabled_mode_does_not_start_server(tmp_path):
    db_path = tmp_path / "bot.db"
    settings = _settings(db_path, reminder_api_key=None)
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = MagicMock()
    handle = await start_reminder_api(
        settings=settings,
        session_factory=session_factory,
        scheduler=scheduler,
    )
    assert handle is None
    await engine.dispose()


def test_weak_and_placeholder_keys_are_rejected():
    with pytest.raises(RuntimeError, match="too short"):
        validate_reminder_api_key("short-key")
    with pytest.raises(RuntimeError, match="placeholder"):
        validate_reminder_api_key("please-changeme-this-is-not-a-real-key")
    with pytest.raises(RuntimeError, match="repetitive|weak"):
        validate_reminder_api_key("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    validate_reminder_api_key(API_KEY)


def test_load_settings_disabled_without_key(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", str(OWNER_ID))
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("TIMEZONE", "Asia/Singapore")
    monkeypatch.setenv("DIGEST_TIME", "08:00")
    monkeypatch.setenv("RSS_POLL_INTERVAL_MINUTES", "30")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "bot.db"))
    monkeypatch.delenv("REMINDER_API_KEY", raising=False)
    monkeypatch.delenv("REMINDER_API_KEYS", raising=False)
    settings = load_settings()
    assert settings.reminder_api_enabled is False
    assert settings.reminder_api_key is None


def test_load_settings_rejects_placeholder_key(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", str(OWNER_ID))
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("TIMEZONE", "Asia/Singapore")
    monkeypatch.setenv("DIGEST_TIME", "08:00")
    monkeypatch.setenv("RSS_POLL_INTERVAL_MINUTES", "30")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("REMINDER_API_KEY", "your-api-key-placeholder-value-here")
    with pytest.raises(RuntimeError, match="placeholder"):
        load_settings()


@pytest.mark.asyncio
async def test_create_single_reminder(api_env):
    client = api_env["client"]
    text = _future_text("email the invoice")
    response = await _create(client, text, "single-1")
    assert response.status == 201
    body = await response.json()
    assert body["status"] == "scheduled"
    assert len(body["reminders"]) == 1
    reminder = body["reminders"][0]
    assert reminder["id"]
    assert "invoice" in reminder["text"]
    assert reminder["timezone"] == "Asia/Singapore"
    assert reminder["fire_at"].endswith("+08:00")
    assert "Asia/Singapore" in reminder["fire_at_label"]

    listed = await client.get("/v1/reminders", headers=AUTH)
    listed_body = await listed.json()
    assert any(item["id"] == reminder["id"] for item in listed_body["reminders"])

    async with api_env["session_factory"]() as session:
        row = await session.get(Reminder, reminder["id"])
        assert row is not None
        assert row.user_id == OWNER_ID
        assert row.chat_id == OWNER_ID
        assert row.notify_chat_id == OWNER_ID
        assert row.active is True


@pytest.mark.asyncio
async def test_create_comma_separated_times(api_env):
    client = api_env["client"]
    when = datetime.now(ZoneInfo("Asia/Singapore")) + timedelta(days=2)
    day = when.strftime("%-d %b %Y")
    text = f"{day} email send out 9am, 10am, 11am, 11:30am, 11:45am, 11:55am"
    response = await _create(client, text, "multi-1")
    assert response.status == 201
    body = await response.json()
    reminders = body["reminders"]
    assert len(reminders) == 6
    hours = []
    for item in reminders:
        assert item["text"] == "email send out"
        assert item["timezone"] == "Asia/Singapore"
        local = datetime.fromisoformat(item["fire_at"])
        hours.append((local.hour, local.minute))
        assert item["id"]
    assert hours == [(9, 0), (10, 0), (11, 0), (11, 30), (11, 45), (11, 55)]


@pytest.mark.asyncio
async def test_invalid_and_ambiguous_text_schedule_nothing(api_env, monkeypatch):
    client = api_env["client"]
    invalid = await _create(client, "please remind me sometime", "bad-1")
    assert invalid.status == 400
    invalid_body = await invalid.json()
    assert invalid_body["status"] == "invalid"
    assert "reminders" not in invalid_body

    listed = await client.get("/v1/reminders", headers=AUTH)
    assert (await listed.json())["reminders"] == []

    confirm_spec = ScheduleSpec(
        message="maybe this",
        start_at_utc=datetime.now(ZoneInfo("UTC")) + timedelta(days=1),
        recurrence=RecurrenceKind.NONE,
        source=ParseSource.JEV,
        review=ReviewAction.CONFIRM,
        review_reason="Please confirm this schedule.",
        timezone="Asia/Singapore",
    )

    async def fake_pipeline(*_args, **_kwargs):
        from vpsbot.reminders.pipeline import PipelineResult

        return PipelineResult(spec=confirm_spec)

    monkeypatch.setattr(
        "vpsbot.reminders.intake.parse_reminder_pipeline", fake_pipeline
    )
    confirm = await _create(client, "every 2 days at 8pm until march do task", "amb-1")
    assert confirm.status == 409
    confirm_body = await confirm.json()
    assert confirm_body["status"] == "needs_confirmation"
    assert confirm_body["preview"]
    listed = await client.get("/v1/reminders", headers=AUTH)
    assert (await listed.json())["reminders"] == []

    clarify_spec = ScheduleSpec(
        message="maybe this",
        start_at_utc=datetime.now(ZoneInfo("UTC")) + timedelta(days=1),
        recurrence=RecurrenceKind.NONE,
        source=ParseSource.JEV,
        review=ReviewAction.CLARIFY,
        review_reason="I need a clearer date or schedule.",
        timezone="Asia/Singapore",
    )

    async def fake_clarify(*_args, **_kwargs):
        from vpsbot.reminders.pipeline import PipelineResult

        return PipelineResult(spec=clarify_spec)

    monkeypatch.setattr(
        "vpsbot.reminders.intake.parse_reminder_pipeline", fake_clarify
    )
    clarify = await _create(client, "sometime later maybe", "amb-2")
    assert clarify.status == 409
    assert (await clarify.json())["status"] == "needs_rephrase"
    listed = await client.get("/v1/reminders", headers=AUTH)
    assert (await listed.json())["reminders"] == []


@pytest.mark.asyncio
async def test_list_and_cancel(api_env):
    client = api_env["client"]
    created = await _create(client, _future_text("buy milk"), "list-1")
    reminder_id = (await created.json())["reminders"][0]["id"]

    listed = await client.get("/v1/reminders", headers=AUTH)
    assert listed.status == 200
    ids = [item["id"] for item in (await listed.json())["reminders"]]
    assert reminder_id in ids

    cancelled = await client.delete(f"/v1/reminders/{reminder_id}", headers=AUTH)
    assert cancelled.status == 200
    assert (await cancelled.json()) == {"status": "cancelled", "id": reminder_id}

    listed = await client.get("/v1/reminders", headers=AUTH)
    ids = [item["id"] for item in (await listed.json())["reminders"]]
    assert reminder_id not in ids

    missing = await client.delete(f"/v1/reminders/{reminder_id}", headers=AUTH)
    assert missing.status == 404


@pytest.mark.asyncio
async def test_owner_isolation(api_env):
    session_factory = api_env["session_factory"]
    now = datetime.now(ZoneInfo("UTC"))
    async with session_factory() as session:
        other = Reminder(
            user_id=OTHER_USER_ID,
            chat_id=OTHER_USER_ID,
            notify_chat_id=OTHER_USER_ID,
            message="secret other user reminder",
            next_fire_at=now + timedelta(days=3),
            recurrence=RecurrenceKind.NONE.value,
            recurrence_rule=None,
            created_at=now,
            active=True,
            timezone="Asia/Singapore",
        )
        session.add(other)
        await session.commit()
        await session.refresh(other)
        other_id = other.id

    client = api_env["client"]
    listed = await client.get("/v1/reminders", headers=AUTH)
    texts = [item["text"] for item in (await listed.json())["reminders"]]
    assert "secret other user reminder" not in texts

    cancel_other = await client.delete(f"/v1/reminders/{other_id}", headers=AUTH)
    assert cancel_other.status == 404

    sneaky = await client.post(
        "/v1/reminders",
        json={"text": _future_text("nope"), "user_id": OTHER_USER_ID},
        headers={**AUTH, "Idempotency-Key": "iso-1"},
    )
    assert sneaky.status == 400

    async with session_factory() as session:
        row = await session.get(Reminder, other_id)
        assert row is not None
        assert row.active is True


@pytest.mark.asyncio
async def test_retry_does_not_duplicate(api_env):
    client = api_env["client"]
    text = _future_text("retry me")
    first = await _create(client, text, "retry-1")
    second = await _create(client, text, "retry-1")
    assert first.status == 201
    assert second.status == 201
    first_body = await first.json()
    second_body = await second.json()
    assert second_body["idempotent_replay"] is True
    assert [item["id"] for item in first_body["reminders"]] == [
        item["id"] for item in second_body["reminders"]
    ]

    listed = await client.get("/v1/reminders", headers=AUTH)
    matches = [
        item
        for item in (await listed.json())["reminders"]
        if item["text"] == first_body["reminders"][0]["text"]
    ]
    assert len(matches) == 1

    conflict = await _create(client, _future_text("different text"), "retry-1")
    assert conflict.status == 409


@pytest.mark.asyncio
async def test_timezone_token_and_saved_preference(api_env):
    from vpsbot.reminders.prefs import set_user_timezone

    async with api_env["session_factory"]() as session:
        await set_user_timezone(session, OWNER_ID, "Europe/Paris")

    client = api_env["client"]
    when = datetime.now(ZoneInfo("Europe/Paris")) + timedelta(days=2)
    paris = await _create(
        client,
        f"call home on {when.strftime('%-d %b %Y')} at 8pm",
        "tz-paris",
    )
    paris_body = await paris.json()
    assert paris_body["reminders"][0]["timezone"] == "Europe/Paris"

    sgt = await _create(
        client,
        f"call home on {when.strftime('%-d %b %Y')} at 8pm /sgt",
        "tz-sgt",
    )
    sgt_body = await sgt.json()
    assert sgt_body["reminders"][0]["timezone"] == "Asia/Singapore"


@pytest.mark.asyncio
async def test_live_server_with_stub_bot(tmp_path):
    """Bind a real localhost socket and talk to it with HTTP, using a stub bot."""
    import httpx

    from vpsbot.app_state import AppState, set_state

    db_path = tmp_path / "live.db"
    settings = _settings(db_path, reminder_api_port=0)
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = BotScheduler(settings, session_factory)
    scheduler.start()
    stub_bot = AsyncMock()
    stub_bot.send_message = AsyncMock()
    set_state(
        AppState(
            settings=settings,
            session_factory=session_factory,
            scheduler=scheduler,
            bot=stub_bot,
        )
    )
    handle = await start_reminder_api(
        settings=settings,
        session_factory=session_factory,
        scheduler=scheduler,
    )
    assert handle is not None
    base = f"http://127.0.0.1:{handle.port}"
    try:
        async with httpx.AsyncClient() as client:
            health = await client.get(f"{base}/health")
            assert health.status_code == 200
            created = await client.post(
                f"{base}/v1/reminders",
                headers={**AUTH, "Idempotency-Key": "live-1"},
                json={"text": _future_text("live check")},
            )
            assert created.status_code == 201
            reminder_id = created.json()["reminders"][0]["id"]
            listed = await client.get(f"{base}/v1/reminders", headers=AUTH)
            assert any(item["id"] == reminder_id for item in listed.json()["reminders"])
            cancelled = await client.delete(
                f"{base}/v1/reminders/{reminder_id}", headers=AUTH
            )
            assert cancelled.status_code == 200
            stub_bot.send_message.assert_not_called()
    finally:
        await handle.cleanup()
        scheduler.shutdown()
        await engine.dispose()
