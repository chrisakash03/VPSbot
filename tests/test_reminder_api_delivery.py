from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramForbiddenError, TelegramMigrateToChat
from aiogram.methods import SendMessage
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vpsbot.api.server import create_reminder_api_app
from vpsbot.bot.deps import BotContext
from vpsbot.bot.handlers.reminders import cmd_cancel, cmd_list, on_cancel_pick
from vpsbot.config import Settings, load_settings
from vpsbot.db.models import RecurrenceKind, Reminder
from vpsbot.db.session import init_db
from vpsbot.reminders.delivery import deliver_reminder
from vpsbot.scheduler.service import BotScheduler

OWNER_ID = 4242
OTHER_USER_ID = 9999
GROUP_ID = -1001234567890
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


def _base_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", str(OWNER_ID))
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("TIMEZONE", "Asia/Singapore")
    monkeypatch.setenv("DIGEST_TIME", "08:00")
    monkeypatch.setenv("RSS_POLL_INTERVAL_MINUTES", "30")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "bot.db"))
    monkeypatch.delenv("REMINDER_API_CHAT_ID", raising=False)
    monkeypatch.delenv("REMINDER_API_THREAD_ID", raising=False)


async def _api(settings: Settings):
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = BotScheduler(settings, session_factory)
    scheduler.start()
    from aiohttp.test_utils import TestClient, TestServer

    app = create_reminder_api_app(
        settings=settings,
        session_factory=session_factory,
        scheduler=scheduler,
    )
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, scheduler, engine, session_factory


def _send_error(cls, message: str, **kwargs):
    method = SendMessage(chat_id=GROUP_ID, text="x")
    return cls(method=method, message=message, **kwargs)


@pytest.mark.asyncio
async def test_api_reminder_stores_group_chat_at_creation(tmp_path):
    settings = _settings(
        tmp_path / "bot.db",
        reminder_api_chat_id=GROUP_ID,
        reminder_api_thread_id=17,
    )
    client, scheduler, engine, session_factory = await _api(settings)
    try:
        created = await client.post(
            "/v1/reminders",
            json={"text": _future_text("group delivery")},
            headers={**AUTH, "Idempotency-Key": "group-1"},
        )
        assert created.status == 201
        reminder_id = (await created.json())["reminders"][0]["id"]
        async with session_factory() as session:
            row = await session.get(Reminder, reminder_id)
            assert row is not None
            assert row.user_id == OWNER_ID
            assert row.chat_id == OWNER_ID
            assert row.notify_chat_id == GROUP_ID
            assert row.notify_thread_id == 17
            assert row.created_via_api is True
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_empty_chat_id_keeps_private_delivery(tmp_path):
    settings = _settings(tmp_path / "bot.db")
    client, scheduler, engine, session_factory = await _api(settings)
    try:
        created = await client.post(
            "/v1/reminders",
            json={"text": _future_text("private delivery")},
            headers={**AUTH, "Idempotency-Key": "priv-1"},
        )
        reminder_id = (await created.json())["reminders"][0]["id"]
        async with session_factory() as session:
            row = await session.get(Reminder, reminder_id)
            assert row.notify_chat_id == OWNER_ID
            assert row.notify_thread_id is None
    finally:
        await client.close()
        scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_stored_chat_is_used_even_if_setting_later_changes(tmp_path):
    settings = _settings(tmp_path / "bot.db", reminder_api_chat_id=GROUP_ID)
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(ZoneInfo("UTC"))
    async with session_factory() as session:
        row = Reminder(
            user_id=OWNER_ID,
            chat_id=OWNER_ID,
            notify_chat_id=GROUP_ID,
            notify_thread_id=9,
            message="already scheduled",
            next_fire_at=now,
            recurrence=RecurrenceKind.NONE.value,
            created_at=now,
            active=True,
            created_via_api=True,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        reminder_id = row.id

    bot = AsyncMock()
    async with session_factory() as session:
        reminder = await session.get(Reminder, reminder_id)
        await deliver_reminder(session, bot, reminder, job_id="stored")
    assert bot.send_message.await_args.args[0] == GROUP_ID
    assert bot.send_message.await_args.kwargs["parse_mode"] is None
    assert bot.send_message.await_args.kwargs["message_thread_id"] == 9
    await engine.dispose()


@pytest.mark.asyncio
async def test_group_send_failure_falls_back_to_private_chat(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bot.db'}")
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(ZoneInfo("UTC"))
    async with session_factory() as session:
        row = Reminder(
            user_id=OWNER_ID,
            chat_id=OWNER_ID,
            notify_chat_id=GROUP_ID,
            message="fallback me",
            next_fire_at=now,
            recurrence=RecurrenceKind.NONE.value,
            created_at=now,
            active=True,
            created_via_api=True,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        reminder_id = row.id

    bot = AsyncMock()

    async def send(chat_id, text, **kwargs):
        if chat_id == GROUP_ID:
            raise _send_error(TelegramForbiddenError, "bot was kicked")
        return MagicMock()

    bot.send_message.side_effect = send
    async with session_factory() as session:
        reminder = await session.get(Reminder, reminder_id)
        await deliver_reminder(session, bot, reminder, job_id="fallback")
    chats = [call.args[0] for call in bot.send_message.await_args_list]
    assert chats == [GROUP_ID, OWNER_ID]
    assert bot.send_message.await_args_list[1].kwargs["parse_mode"] is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_supergroup_migration_retries_new_id(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bot.db'}")
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(ZoneInfo("UTC"))
    old_group = -12345
    new_group = GROUP_ID
    async with session_factory() as session:
        row = Reminder(
            user_id=OWNER_ID,
            chat_id=OWNER_ID,
            notify_chat_id=old_group,
            message="migrate me",
            next_fire_at=now,
            recurrence=RecurrenceKind.NONE.value,
            created_at=now,
            active=True,
            created_via_api=True,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        reminder_id = row.id

    bot = AsyncMock()

    async def send(chat_id, text, **kwargs):
        if chat_id == old_group:
            raise TelegramMigrateToChat(
                method=SendMessage(chat_id=old_group, text="x"),
                message="group migrated",
                migrate_to_chat_id=new_group,
            )
        return MagicMock()

    bot.send_message.side_effect = send
    async with session_factory() as session:
        reminder = await session.get(Reminder, reminder_id)
        await deliver_reminder(session, bot, reminder, job_id="migrate")
        refreshed = await session.get(Reminder, reminder_id)
        assert refreshed.notify_chat_id == new_group
    chats = [call.args[0] for call in bot.send_message.await_args_list]
    assert chats == [old_group, new_group]
    await engine.dispose()


@pytest.mark.asyncio
async def test_r_reminder_delivery_is_unchanged(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bot.db'}")
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(ZoneInfo("UTC"))
    async with session_factory() as session:
        row = Reminder(
            user_id=OWNER_ID,
            chat_id=OWNER_ID,
            notify_chat_id=OWNER_ID,
            message="from slash r",
            next_fire_at=now,
            recurrence=RecurrenceKind.NONE.value,
            created_at=now,
            active=True,
            created_via_api=False,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        reminder_id = row.id
    bot = AsyncMock()
    async with session_factory() as session:
        reminder = await session.get(Reminder, reminder_id)
        await deliver_reminder(session, bot, reminder, job_id="r")
    assert bot.send_message.await_args.args[0] == OWNER_ID
    assert "parse_mode" not in bot.send_message.await_args.kwargs
    await engine.dispose()


def test_load_settings_api_chat_and_thread(monkeypatch, tmp_path):
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("REMINDER_API_KEY", API_KEY)
    monkeypatch.setenv("REMINDER_API_CHAT_ID", str(GROUP_ID))
    monkeypatch.setenv("REMINDER_API_THREAD_ID", "17")
    settings = load_settings()
    assert settings.reminder_api_chat_id == GROUP_ID
    assert settings.reminder_api_thread_id == 17

    monkeypatch.delenv("REMINDER_API_CHAT_ID", raising=False)
    with pytest.raises(RuntimeError, match="REMINDER_API_CHAT_ID"):
        load_settings()


@pytest.mark.asyncio
async def test_group_list_and_cancel_are_owner_only(tmp_path):
    settings = _settings(tmp_path / "bot.db", reminder_api_chat_id=GROUP_ID)
    engine = create_async_engine(settings.database_url_async)
    await init_db(engine)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    scheduler = MagicMock()
    scheduler.unschedule_reminder = AsyncMock()
    ctx = BotContext(settings=settings, session_factory=session_factory, scheduler=scheduler)
    now = datetime.now(ZoneInfo("UTC"))
    async with session_factory() as session:
        row = Reminder(
            user_id=OWNER_ID,
            chat_id=OWNER_ID,
            notify_chat_id=GROUP_ID,
            message="owner api reminder",
            next_fire_at=now + timedelta(days=1),
            recurrence=RecurrenceKind.NONE.value,
            created_at=now,
            active=True,
            created_via_api=True,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        reminder_id = row.id

    stranger = MagicMock()
    stranger.from_user.id = OTHER_USER_ID
    stranger.chat.type = ChatType.SUPERGROUP
    stranger.chat.id = GROUP_ID
    stranger.answer = AsyncMock()
    await cmd_list(stranger, ctx)
    stranger.answer.assert_awaited()
    assert "Only the owner" in stranger.answer.await_args.args[0]
    await cmd_cancel(stranger, ctx)
    assert "Only the owner" in stranger.answer.await_args.args[0]

    owner = MagicMock()
    owner.from_user.id = OWNER_ID
    owner.chat.type = ChatType.PRIVATE
    owner.chat.id = OWNER_ID
    owner.answer = AsyncMock()
    await cmd_list(owner, ctx)
    listed = owner.answer.await_args.args[0]
    assert f"#{reminder_id}" in listed
    assert "owner api reminder" in listed

    query = MagicMock()
    query.data = f"cancel:{reminder_id}"
    query.from_user.id = OTHER_USER_ID
    query.message.chat.type = ChatType.SUPERGROUP
    query.answer = AsyncMock()
    await on_cancel_pick(query, ctx)
    query.answer.assert_awaited()
    async with session_factory() as session:
        still = await session.get(Reminder, reminder_id)
        assert still.active is True
    await engine.dispose()
