from __future__ import annotations

from vpsbot.db.models import RecurrenceKind
from vpsbot.reminders.schedule_parse import format_recurrence_label
from vpsbot.reminders.schedule_spec import EndKind, ScheduleSpec
from vpsbot.utils.timezone import format_local_labeled


def recurrence_label_for_spec(spec: ScheduleSpec) -> str:
    return format_recurrence_label(
        spec.recurrence,
        weekdays=spec.weekdays,
        interval_weeks=spec.interval_weeks,
        interval_days=spec.interval_days,
        weekday=spec.weekday,
    )


def recurrence_label_for_rule(kind: str, rule: dict | None) -> str:
    rule = rule or {}
    return format_recurrence_label(
        kind,
        weekdays=rule.get("weekdays"),
        interval_weeks=rule.get("interval_weeks"),
        interval_days=rule.get("interval_days"),
        weekday=rule.get("weekday"),
    )


def _append_repeat_lines(lines: list[str], spec: ScheduleSpec, tz_name: str) -> None:
    if spec.recurrence == RecurrenceKind.NONE:
        return
    lines.append(f"Repeats: {recurrence_label_for_spec(spec)}.")
    if spec.end.kind == EndKind.UNTIL_UTC and spec.end.until_utc:
        lines.append(f"Until {format_local_labeled(spec.end.until_utc, tz_name)}.")
    elif spec.end.kind == EndKind.MAX_OCCURRENCES and spec.end.remaining_occurrences:
        lines.append(f"For {spec.end.remaining_occurrences} times.")
    elif spec.end.kind == EndKind.DURATION_DAYS and spec.end.duration_days:
        lines.append(f"For {spec.end.duration_days} days.")


def format_schedule_preview(spec: ScheduleSpec, tz_name: str) -> str:
    when = format_local_labeled(spec.start_at_utc, tz_name)
    parts = [f"Reminder: '{spec.message}' — {when}"]
    if spec.recurrence != RecurrenceKind.NONE:
        parts.append(f"Repeats: {recurrence_label_for_spec(spec)}.")
        if spec.end.kind == EndKind.MAX_OCCURRENCES and spec.end.remaining_occurrences:
            parts.append(f"For {spec.end.remaining_occurrences} times.")
        elif spec.end.kind == EndKind.DURATION_DAYS and spec.end.duration_days:
            parts.append(f"For {spec.end.duration_days} days.")
    return " ".join(parts)


def format_multi_schedule_summary(
    specs: list[ScheduleSpec],
    tz_name: str,
    *,
    deliver_via_pm: bool = False,
) -> str:
    """One reply listing each fire time, in the order the user typed them."""
    message = specs[0].message
    if deliver_via_pm:
        opener = f"Got it — I'll DM you about '{message}' at:"
    else:
        opener = f"Got it — I'll remind this chat about '{message}' at:"
    lines = [opener, *[format_local_labeled(spec.start_at_utc, tz_name) for spec in specs]]
    _append_repeat_lines(lines, specs[0], tz_name)
    return "\n".join(lines)


def format_schedule_summary(
    spec: ScheduleSpec,
    tz_name: str,
    *,
    deliver_via_pm: bool = False,
) -> str:
    when = format_local_labeled(spec.start_at_utc, tz_name)
    if deliver_via_pm:
        opener = f"Got it — I'll DM you about '{spec.message}' on {when}."
    else:
        opener = f"Got it — I'll remind this chat about '{spec.message}' on {when}."
    lines = [opener]
    _append_repeat_lines(lines, spec, tz_name)
    return "\n".join(lines)
