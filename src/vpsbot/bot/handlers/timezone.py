from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from vpsbot.bot.deps import BotContext
from vpsbot.reminders.prefs import clear_user_timezone, get_user_timezone, set_user_timezone
from vpsbot.utils.zones import ZONE_CHOICES, resolve_zone_name, zone_phrase

router = Router(name="timezone")


def _keyboard(env_timezone: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for choice in ZONE_CHOICES:
        row.append(
            InlineKeyboardButton(
                text=choice.label,
                callback_data=f"tz:set:{choice.iana}",
            )
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(
                text=f"Use default ({env_timezone})",
                callback_data="tz:reset",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _status(current: str, env_timezone: str) -> str:
    phrase = zone_phrase(current)
    if current == env_timezone:
        return (
            f"Reminders use {phrase}, the default from settings.\n"
            "Pick another clock, or add /paris or /sgt on a single /r."
        )
    return (
        f"Reminders use {phrase}.\n"
        "Pick another clock, or add /paris or /sgt on a single /r."
    )


@router.message(Command("timezone"))
async def cmd_timezone(message: Message, command: CommandObject, ctx: BotContext) -> None:
    if message.from_user is None:
        return
    arg = (command.args or "").strip()
    if arg:
        iana = resolve_zone_name(arg)
        if iana is None:
            await message.answer(
                "Unknown timezone. Try /timezone and pick one, or /timezone paris."
            )
            return
        async with ctx.session_factory() as session:
            await set_user_timezone(session, message.from_user.id, iana)
        await message.answer(f"Reminders now use {zone_phrase(iana)}.")
        return

    async with ctx.session_factory() as session:
        current = await get_user_timezone(
            session, message.from_user.id, ctx.settings.timezone
        )
    await message.answer(
        _status(current, ctx.settings.timezone),
        reply_markup=_keyboard(ctx.settings.timezone),
        parse_mode=None,
    )


@router.callback_query(F.data.startswith("tz:set:"))
async def on_timezone_set(query: CallbackQuery, ctx: BotContext) -> None:
    if not query.data or query.from_user is None:
        return
    iana = resolve_zone_name(query.data.split(":", 2)[2])
    if iana is None:
        await query.answer("Unknown timezone.", show_alert=True)
        return
    async with ctx.session_factory() as session:
        await set_user_timezone(session, query.from_user.id, iana)
    await query.answer("Saved.")
    if query.message:
        await query.message.edit_text(
            f"Reminders now use {zone_phrase(iana)}.",
            parse_mode=None,
        )


@router.callback_query(F.data == "tz:reset")
async def on_timezone_reset(query: CallbackQuery, ctx: BotContext) -> None:
    if query.from_user is None:
        return
    async with ctx.session_factory() as session:
        await clear_user_timezone(session, query.from_user.id)
    await query.answer("Saved.")
    if query.message:
        await query.message.edit_text(
            f"Reminders now use {zone_phrase(ctx.settings.timezone)}, the default from settings.",
            parse_mode=None,
        )
