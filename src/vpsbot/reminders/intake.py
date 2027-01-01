from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vpsbot.bot.delivery import strip_pm_modifier
from vpsbot.config import Settings
from vpsbot.db.models import Reminder
from vpsbot.reminders.bounds import apply_end_bound_from_text
from vpsbot.reminders.formatting import recurrence_label_for_rule, recurrence_label_for_spec
from vpsbot.reminders.parsing import ParseError, parse_multi_time_reminders
from vpsbot.reminders.recurrence import load_rule
from vpsbot.reminders.pipeline import parse_reminder_pipeline
from vpsbot.reminders.prefs import get_user_timezone
from vpsbot.reminders.schedule_spec import (
    ReviewAction,
    ScheduleSpec,
    parsed_reminder_to_spec,
    validate_schedule_spec,
)
from vpsbot.reminders.service import count_active_api_reminders, create_reminder_from_spec
from vpsbot.scheduler.service import BotScheduler
from vpsbot.utils.timezone import ensure_utc, format_local_labeled
from vpsbot.utils.zones import ZoneTokenError, extract_zone_modifier


@dataclass
class IntakeOutcome:
    """Machine-readable result of parsing and optionally scheduling reminder text."""

    status: str
    http_status: int
    error: str | None = None
    timezone: str | None = None
    reminders: list[Reminder] = field(default_factory=list)
    preview: list[dict] | None = None
    review_reason: str | None = None


def reminder_payload(reminder: Reminder, default_tz: str) -> dict:
    zone = reminder.timezone or default_tz
    fire_at = ensure_utc(reminder.next_fire_at)
    local = fire_at.astimezone(ZoneInfo(zone))
    return {
        "id": reminder.id,
        "text": reminder.message,
        "fire_at": local.isoformat(),
        "timezone": zone,
        "fire_at_label": format_local_labeled(fire_at, zone),
        "recurrence": reminder.recurrence,
        "recurrence_label": recurrence_label_for_rule(
            reminder.recurrence, load_rule(reminder.recurrence_rule)
        ),
        "weekdays": (load_rule(reminder.recurrence_rule) or {}).get("weekdays"),
        "interval_weeks": (load_rule(reminder.recurrence_rule) or {}).get("interval_weeks"),
        "interval_days": (load_rule(reminder.recurrence_rule) or {}).get("interval_days"),
        "series_slots": (load_rule(reminder.recurrence_rule) or {}).get("series_slots"),
    }


def spec_preview(spec: ScheduleSpec, tz_name: str) -> dict:
    zone = spec.timezone or tz_name
    fire_at = ensure_utc(spec.start_at_utc)
    local = fire_at.astimezone(ZoneInfo(zone))
    return {
        "text": spec.message,
        "fire_at": local.isoformat(),
        "timezone": zone,
        "fire_at_label": format_local_labeled(fire_at, zone),
        "recurrence": spec.recurrence.value,
        "recurrence_label": recurrence_label_for_spec(spec),
        "weekdays": spec.weekdays,
        "interval_weeks": spec.interval_weeks,
        "interval_days": spec.interval_days,
        "series_slots": spec.series_slots,
    }


async def owner_timezone(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> str:
    async with session_factory() as session:
        return await get_user_timezone(
            session, settings.telegram_admin_user_id, settings.timezone
        )


async def create_owner_reminders_from_text(
    *,
    text: str,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    scheduler: BotScheduler,
    now_utc: datetime | None = None,
    created_via_api: bool = False,
    max_pending: int | None = None,
    max_schedules_per_request: int | None = None,
) -> IntakeOutcome:
    """Parse /r-style text and schedule it for the configured owner only.

    Uses the same parsing, timezone tokens, validation, and limits as /r.
    Confirmation or rephrase outcomes schedule nothing.
    """
    owner_id = settings.telegram_admin_user_id
    cleaned, _pm_from_text = strip_pm_modifier(text)
    try:
        cleaned, zone_override = extract_zone_modifier(cleaned)
    except ZoneTokenError as exc:
        return IntakeOutcome(status="invalid", http_status=400, error=str(exc))
    if not cleaned:
        return IntakeOutcome(
            status="invalid",
            http_status=400,
            error="Reminder text is empty.",
        )

    default_tz = await owner_timezone(session_factory, settings)
    tz_name = zone_override or default_tz
    now = now_utc or datetime.now(ZoneInfo("UTC"))

    try:
        multi = parse_multi_time_reminders(cleaned, tz_name, now_utc=now)
    except ParseError as exc:
        return IntakeOutcome(
            status="invalid",
            http_status=400,
            error=str(exc),
            timezone=tz_name,
        )

    if multi:
        specs: list[ScheduleSpec] = []
        for parsed in multi:
            spec = apply_end_bound_from_text(cleaned, parsed_reminder_to_spec(parsed))
            spec.timezone = tz_name
            errors = validate_schedule_spec(spec, now)
            if errors:
                return IntakeOutcome(
                    status="invalid",
                    http_status=400,
                    error="; ".join(errors),
                    timezone=tz_name,
                )
            specs.append(spec)
        cap_error = await _api_cap_error(
            specs,
            owner_id=owner_id,
            session_factory=session_factory,
            created_via_api=created_via_api,
            max_pending=max_pending,
            max_schedules_per_request=max_schedules_per_request,
            tz_name=tz_name,
        )
        if cap_error is not None:
            return cap_error
        reminders = await _persist_specs(
            specs,
            owner_id=owner_id,
            session_factory=session_factory,
            scheduler=scheduler,
            created_via_api=created_via_api,
            notify_chat_id=_api_notify_chat_id(settings, created_via_api, owner_id),
            notify_thread_id=_api_notify_thread_id(settings, created_via_api),
        )
        return IntakeOutcome(
            status="scheduled",
            http_status=201,
            timezone=tz_name,
            reminders=reminders,
        )

    result = await parse_reminder_pipeline(
        cleaned, settings, now_utc=now, tz_name=tz_name
    )
    if result.error:
        return IntakeOutcome(
            status="invalid",
            http_status=400,
            error=result.error,
            timezone=tz_name,
        )
    spec = result.spec
    if spec is None:
        return IntakeOutcome(
            status="invalid",
            http_status=400,
            error="Could not parse reminder.",
            timezone=tz_name,
        )

    if spec.review == ReviewAction.CONFIRM:
        return IntakeOutcome(
            status="needs_confirmation",
            http_status=409,
            error=spec.review_reason or "Please confirm this schedule.",
            timezone=spec.timezone or tz_name,
            preview=[spec_preview(spec, spec.timezone or tz_name)],
            review_reason=spec.review_reason,
        )
    if spec.review == ReviewAction.CLARIFY:
        return IntakeOutcome(
            status="needs_rephrase",
            http_status=409,
            error=spec.review_reason or "I need a clearer date or schedule.",
            timezone=spec.timezone or tz_name,
            preview=[spec_preview(spec, spec.timezone or tz_name)],
            review_reason=spec.review_reason,
        )

    cap_error = await _api_cap_error(
        [spec],
        owner_id=owner_id,
        session_factory=session_factory,
        created_via_api=created_via_api,
        max_pending=max_pending,
        max_schedules_per_request=max_schedules_per_request,
        tz_name=spec.timezone or tz_name,
    )
    if cap_error is not None:
        return cap_error
    reminders = await _persist_specs(
        [spec],
        owner_id=owner_id,
        session_factory=session_factory,
        scheduler=scheduler,
        created_via_api=created_via_api,
        notify_chat_id=_api_notify_chat_id(settings, created_via_api, owner_id),
        notify_thread_id=_api_notify_thread_id(settings, created_via_api),
    )
    return IntakeOutcome(
        status="scheduled",
        http_status=201,
        timezone=spec.timezone or tz_name,
        reminders=reminders,
    )


async def _api_cap_error(
    specs: list[ScheduleSpec],
    *,
    owner_id: int,
    session_factory: async_sessionmaker[AsyncSession],
    created_via_api: bool,
    max_pending: int | None,
    max_schedules_per_request: int | None,
    tz_name: str,
) -> IntakeOutcome | None:
    if not created_via_api:
        return None
    if max_schedules_per_request is not None and len(specs) > max_schedules_per_request:
        return IntakeOutcome(
            status="invalid",
            http_status=400,
            error=(
                f"This request would schedule {len(specs)} reminders. "
                f"The API allows at most {max_schedules_per_request} per request."
            ),
            timezone=tz_name,
        )
    if max_pending is None:
        return None
    async with session_factory() as session:
        pending = await count_active_api_reminders(session, owner_id)
    if pending + len(specs) > max_pending:
        return IntakeOutcome(
            status="limit_reached",
            http_status=409,
            error=(
                f"Too many pending API-created reminders "
                f"({pending} of {max_pending} used). "
                "Cancel some reminders and try again."
            ),
            timezone=tz_name,
        )
    return None


def _api_notify_chat_id(settings: Settings, created_via_api: bool, owner_id: int) -> int:
    if created_via_api and settings.reminder_api_chat_id is not None:
        return settings.reminder_api_chat_id
    return owner_id


def _api_notify_thread_id(settings: Settings, created_via_api: bool) -> int | None:
    if created_via_api and settings.reminder_api_chat_id is not None:
        return settings.reminder_api_thread_id
    return None


async def _persist_specs(
    specs: list[ScheduleSpec],
    *,
    owner_id: int,
    session_factory: async_sessionmaker[AsyncSession],
    scheduler: BotScheduler,
    created_via_api: bool = False,
    notify_chat_id: int | None = None,
    notify_thread_id: int | None = None,
) -> list[Reminder]:
    delivery_chat_id = notify_chat_id if notify_chat_id is not None else owner_id
    async with session_factory() as session:
        reminders = [
            await create_reminder_from_spec(
                session,
                user_id=owner_id,
                chat_id=owner_id,
                notify_chat_id=delivery_chat_id,
                spec=spec,
                created_via_api=created_via_api,
                notify_thread_id=notify_thread_id,
            )
            for spec in specs
        ]
    for reminder in reminders:
        await scheduler.schedule_reminder(reminder)
    return reminders
