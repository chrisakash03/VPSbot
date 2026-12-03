from __future__ import annotations

import calendar
import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from vpsbot.db.models import RecurrenceKind


def load_rule(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    return json.loads(raw)


def next_occurrence(
    kind: RecurrenceKind,
    rule: dict[str, Any],
    after_utc: datetime,
) -> datetime:
    """Compute the next fire time strictly after ``after_utc`` (UTC)."""
    if kind == RecurrenceKind.NONE:
        raise ValueError("No recurrence for one-off reminder")

    anchor = datetime.fromisoformat(rule["anchor_utc"])
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=ZoneInfo("UTC"))
    else:
        anchor = anchor.astimezone(ZoneInfo("UTC"))

    if after_utc.tzinfo is None:
        after_utc = after_utc.replace(tzinfo=ZoneInfo("UTC"))
    else:
        after_utc = after_utc.astimezone(ZoneInfo("UTC"))

    tz_name = rule.get("timezone")
    if tz_name:
        return _next_in_zone(kind, rule, after_utc, anchor, ZoneInfo(tz_name))

    hour = int(rule.get("hour", anchor.hour))
    minute = int(rule.get("minute", anchor.minute))

    cursor = max(after_utc, anchor)
    if kind == RecurrenceKind.DAILY:
        candidate = cursor.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= after_utc:
            candidate += timedelta(days=1)
        return candidate

    if kind == RecurrenceKind.WEEKLY:
        weekday = rule.get("weekday")
        if weekday is None:
            weekday = anchor.weekday()
        candidate = cursor.replace(hour=hour, minute=minute, second=0, microsecond=0)
        days_ahead = (int(weekday) - candidate.weekday()) % 7
        candidate += timedelta(days=days_ahead)
        if candidate <= after_utc:
            candidate += timedelta(days=7)
        return candidate

    if kind == RecurrenceKind.FORTNIGHTLY:
        weekday = int(rule.get("weekday", anchor.weekday()))
        candidate = cursor.replace(hour=hour, minute=minute, second=0, microsecond=0)
        days_since = (candidate.date() - anchor.date()).days
        weeks_since = max(0, days_since // 7)
        if weeks_since % 2 != 0:
            weeks_since += 1
        candidate = anchor + timedelta(weeks=weeks_since)
        candidate = candidate.replace(hour=hour, minute=minute, second=0, microsecond=0)
        while candidate.weekday() != weekday:
            candidate += timedelta(days=1)
        if candidate <= after_utc:
            candidate += timedelta(weeks=2)
        return candidate

    if kind == RecurrenceKind.MONTHLY:
        day = int(rule.get("day", anchor.day))
        year, month = after_utc.year, after_utc.month
        candidate = _safe_month_day(year, month, day, hour, minute)
        if candidate <= after_utc:
            year, month = _next_month(year, month)
            candidate = _safe_month_day(year, month, day, hour, minute)
        return candidate

    if kind == RecurrenceKind.YEARLY:
        month = int(rule.get("month", anchor.month))
        day = int(rule.get("day", anchor.day))
        year = after_utc.year
        candidate = _safe_month_day(year, month, day, hour, minute)
        if candidate <= after_utc:
            candidate = _safe_month_day(year + 1, month, day, hour, minute)
        return candidate

    if kind == RecurrenceKind.INTERVAL:
        interval_days = int(rule.get("interval_days", 1))
        candidate = anchor
        while candidate <= after_utc:
            candidate += timedelta(days=interval_days)
        return candidate

    raise ValueError(f"Unsupported recurrence kind: {kind}")


def series_should_end(rule: dict[str, Any], next_fire_utc: datetime) -> bool:
    ends_at = rule.get("ends_at")
    if ends_at:
        end_dt = datetime.fromisoformat(ends_at)
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=ZoneInfo("UTC"))
        if next_fire_utc > end_dt:
            return True
    remaining = rule.get("remaining_occurrences")
    if remaining is not None and int(remaining) <= 0:
        return True
    return False


def decrement_occurrence_rule(rule: dict[str, Any]) -> dict[str, Any]:
    updated = dict(rule)
    remaining = updated.get("remaining_occurrences")
    if remaining is not None:
        updated["remaining_occurrences"] = max(0, int(remaining) - 1)
    return updated


def _next_in_zone(
    kind: RecurrenceKind,
    rule: dict[str, Any],
    after_utc: datetime,
    anchor: datetime,
    tz: ZoneInfo,
) -> datetime:
    """Next fire on the local wall clock, then converted to UTC.

    Hour and minute in the rule are local to ``tz``. Building a new datetime
    for each civil date keeps 09:00 at 09:00 across daylight-saving changes.
    """
    anchor_local = anchor.astimezone(tz)
    hour = int(rule.get("hour", anchor_local.hour))
    minute = int(rule.get("minute", anchor_local.minute))
    cursor = max(after_utc, anchor)
    cursor_local = cursor.astimezone(tz)

    if kind == RecurrenceKind.DAILY:
        day = cursor_local.date()
        candidate = _wall(tz, day, hour, minute)
        if candidate <= after_utc:
            candidate = _wall(tz, day + timedelta(days=1), hour, minute)
        return candidate.astimezone(ZoneInfo("UTC"))

    if kind == RecurrenceKind.WEEKLY:
        weekday = rule.get("weekday")
        if weekday is None:
            weekday = anchor_local.weekday()
        day = cursor_local.date()
        day = day + timedelta(days=(int(weekday) - day.weekday()) % 7)
        candidate = _wall(tz, day, hour, minute)
        if candidate <= after_utc:
            candidate = _wall(tz, day + timedelta(days=7), hour, minute)
        return candidate.astimezone(ZoneInfo("UTC"))

    if kind == RecurrenceKind.FORTNIGHTLY:
        return _step_local_days(anchor_local.date(), 14, hour, minute, tz, after_utc)

    if kind == RecurrenceKind.MONTHLY:
        day_num = int(rule.get("day", anchor_local.day))
        year, month = cursor_local.year, cursor_local.month
        candidate = _wall_month(year, month, day_num, hour, minute, tz)
        if candidate <= after_utc:
            year, month = _next_month(year, month)
            candidate = _wall_month(year, month, day_num, hour, minute, tz)
        return candidate.astimezone(ZoneInfo("UTC"))

    if kind == RecurrenceKind.YEARLY:
        month = int(rule.get("month", anchor_local.month))
        day_num = int(rule.get("day", anchor_local.day))
        year = cursor_local.year
        candidate = _wall_month(year, month, day_num, hour, minute, tz)
        if candidate <= after_utc:
            candidate = _wall_month(year + 1, month, day_num, hour, minute, tz)
        return candidate.astimezone(ZoneInfo("UTC"))

    if kind == RecurrenceKind.INTERVAL:
        step = max(1, int(rule.get("interval_days", 1)))
        return _step_local_days(anchor_local.date(), step, hour, minute, tz, after_utc)

    raise ValueError(f"Unsupported recurrence kind: {kind}")


def _wall(tz: ZoneInfo, day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)


def _wall_month(
    year: int, month: int, day: int, hour: int, minute: int, tz: ZoneInfo
) -> datetime:
    last = calendar.monthrange(year, month)[1]
    return _wall(tz, date(year, month, min(day, last)), hour, minute)


def _step_local_days(
    start: date,
    step_days: int,
    hour: int,
    minute: int,
    tz: ZoneInfo,
    after_utc: datetime,
) -> datetime:
    day = start
    while True:
        candidate = _wall(tz, day, hour, minute)
        if candidate > after_utc:
            return candidate.astimezone(ZoneInfo("UTC"))
        day = day + timedelta(days=step_days)


def _next_month(year: int, month: int) -> tuple[int, int]:
    if month == 12:
        return year + 1, 1
    return year, month + 1


def _safe_month_day(year: int, month: int, day: int, hour: int, minute: int) -> datetime:
    last = calendar.monthrange(year, month)[1]
    safe_day = min(day, last)
    return datetime(year, month, safe_day, hour, minute, tzinfo=ZoneInfo("UTC"))
