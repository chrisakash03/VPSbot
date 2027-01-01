from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from vpsbot.bot.deps import BotContext

router = Router(name="start")


def help_text() -> str:
    """Markdown body. Each example is inline code so Telegram can copy it in one tap."""
    return (
        "Reminder syntax. Tap a line to copy it.\n\n"
        "One time:\n"
        "`/r remind me tomorrow at 5pm`\n\n"
        "DM when it fires:\n"
        "`/r remind me tomorrow at 5pm /pm`\n\n"
        "Several times. A later time with no day keeps the day already named:\n"
        "`/r tomorrow 11am, 12pm, 1pm schedule telegram messages, draft emails and update nadya`\n"
        "`/r schedule telegram messages, draft emails and update nadya tomorrow 11am, 12pm, 1pm`\n\n"
        "Several days. 11pm keeps next Wednesday:\n"
        "`/r do this 3pm, tomorrow 5pm, next wednesday 8pm, 11pm`\n\n"
        "Repeats:\n"
        "`/r every day at 9am`\n"
        "`/r every monday at 8pm`\n"
        "`/r every monday and wednesday at 9pm`\n"
        "`/r gym twice a week on tuesdays 6pm and thursdays 8pm`\n"
        "`/r every tue 6pm and thu 8pm`\n"
        "`/r look for internships fortnightly at 9pm`\n"
        "`/r look for internships fortnightly from 1 January 2027 9pm`\n"
        "`/r every day at 9am for 3 times`\n"
        "`/r every 2 days at 8pm for 2 weeks`\n"
        "Biweekly means every 2 weeks. Twice a week needs the days, "
        "for example every monday and thursday.\n\n"
        "One reminder in another timezone:\n"
        "`/r call home at 8pm /sgt`\n\n"
        "Other commands:\n"
        "`/timezone`\n"
        "`/list`\n"
        "`/cancel`"
    )


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Hi! I'm VPSbot.\n\n"
        "• /help — copy-paste reminder syntax\n"
        "• /r … — set a reminder (add /pm for a DM when it fires)\n"
        "• /timezone — reminder clock (France, Europe, Singapore)\n"
        "• /list — your upcoming reminders\n"
        "• /cancel — remove a reminder\n\n"
        "In groups: @mention me with a reminder, or /r@BotName …\n"
        "Digest: /digest on|off in the configured digest group (admin).\n"
        "Admins: /digestnow — run the digest now in this chat.\n\n"
        "Admins (DM only): /addfeed, /removefeed, /listfeeds",
        parse_mode=None,
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(help_text(), parse_mode="Markdown")


@router.message(Command("chatid"))
async def cmd_chatid(message: Message, ctx: BotContext) -> None:
    if message.from_user is None or message.from_user.id != ctx.settings.telegram_admin_user_id:
        await message.answer("Admin only.")
        return
    await message.answer(f"Chat ID: {message.chat.id}", parse_mode=None)
