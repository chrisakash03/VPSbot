from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from vpsbot.db.models import UserSettings


async def get_user_timezone(session: AsyncSession, user_id: int, fallback: str) -> str:
    """Saved reminder clock, or the env default when the user has not chosen one."""
    row = await session.get(UserSettings, user_id)
    if row is None or not row.timezone:
        return fallback
    return row.timezone


async def set_user_timezone(session: AsyncSession, user_id: int, tz_name: str) -> None:
    row = await session.get(UserSettings, user_id)
    if row is None:
        session.add(UserSettings(user_id=user_id, timezone=tz_name))
    else:
        row.timezone = tz_name
    await session.commit()


async def clear_user_timezone(session: AsyncSession, user_id: int) -> None:
    row = await session.get(UserSettings, user_id)
    if row is None:
        return
    await session.delete(row)
    await session.commit()
