from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNotFound,
)
from sqlalchemy.ext.asyncio import AsyncSession

from vpsbot.db.models import Reminder, SchedulerAuditLog
from vpsbot.reminders.service import reschedule_after_fire
from vpsbot.utils.timezone import ensure_utc

logger = logging.getLogger(__name__)

_GROUP_SEND_ERRORS = (
    TelegramMigrateToChat,
    TelegramForbiddenError,
    TelegramBadRequest,
    TelegramNotFound,
)


async def send_chat_message(
    bot: Bot,
    chat_id: int,
    text: str,
    *,
    parse_mode: str | None | object = ...,
    message_thread_id: int | None = None,
) -> None:
    """Send through the same bot.send_message path the digest uses."""
    kwargs: dict = {}
    if parse_mode is not ...:
        kwargs["parse_mode"] = parse_mode
    if message_thread_id is not None:
        kwargs["message_thread_id"] = message_thread_id
    await bot.send_message(chat_id, text, **kwargs)


async def deliver_reminder(
    session: AsyncSession,
    bot: Bot,
    reminder: Reminder,
    *,
    job_id: str,
    late: bool = False,
) -> Reminder | None:
    """Send the Telegram message and advance or deactivate the reminder row."""
    fired_at = datetime.now(ZoneInfo("UTC"))
    chat_id = reminder.notify_chat_id or reminder.chat_id
    prefix = "⏰ Reminder (delayed): " if late else "⏰ Reminder: "
    text = f"{prefix}{reminder.message}"
    if reminder.created_via_api:
        # API-created text is untrusted assistant input. Send it as plain text so
        # HTML/Markdown in the reminder cannot inject formatting or hidden links.
        await _deliver_api_reminder(bot, reminder, text)
    else:
        await send_chat_message(bot, chat_id, text)

    session.add(
        SchedulerAuditLog(
            job_id=job_id,
            reminder_id=reminder.id,
            scheduled_for=ensure_utc(reminder.next_fire_at),
            fired_at=fired_at,
            event="fired",
        )
    )
    await session.commit()
    return await reschedule_after_fire(session, reminder)


async def _deliver_api_reminder(bot: Bot, reminder: Reminder, text: str) -> None:
    chat_id = reminder.notify_chat_id or reminder.chat_id
    thread_id = reminder.notify_thread_id
    owner_chat_id = reminder.user_id
    try:
        await send_chat_message(
            bot,
            chat_id,
            text,
            parse_mode=None,
            message_thread_id=thread_id,
        )
        return
    except TelegramMigrateToChat as exc:
        logger.warning(
            "API reminder %s: chat %s migrated to %s; retrying the new id",
            reminder.id,
            chat_id,
            exc.migrate_to_chat_id,
        )
        try:
            await send_chat_message(
                bot,
                exc.migrate_to_chat_id,
                text,
                parse_mode=None,
                message_thread_id=thread_id,
            )
            reminder.notify_chat_id = exc.migrate_to_chat_id
            return
        except TelegramAPIError:
            logger.exception(
                "API reminder %s: migrated chat %s also failed",
                reminder.id,
                exc.migrate_to_chat_id,
            )
    except _GROUP_SEND_ERRORS:
        logger.exception(
            "API reminder %s: group delivery to chat %s failed",
            reminder.id,
            chat_id,
        )
    except TelegramAPIError:
        if chat_id == owner_chat_id:
            raise
        logger.exception(
            "API reminder %s: delivery to chat %s failed",
            reminder.id,
            chat_id,
        )

    if chat_id == owner_chat_id:
        raise RuntimeError(f"API reminder {reminder.id} could not be delivered")

    logger.warning(
        "API reminder %s: falling back to private chat %s",
        reminder.id,
        owner_chat_id,
    )
    await send_chat_message(bot, owner_chat_id, text, parse_mode=None)
