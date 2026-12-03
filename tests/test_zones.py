from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from vpsbot.db.models import RecurrenceKind
from vpsbot.reminders.parsing import parse_reminder_text
from vpsbot.reminders.recurrence import next_occurrence
from vpsbot.reminders.schedule_spec import ScheduleSpec
from vpsbot.utils.zones import (
    ZoneTokenError,
    extract_zone_modifier,
    resolve_alias,
    resolve_zone_name,
)


def test_aliases_cover_france_and_singapore():
    assert resolve_alias("paris") == "Europe/Paris"
    assert resolve_alias("/FR") == "Europe/Paris"
    assert resolve_alias("sgt") == "Asia/Singapore"
    assert resolve_zone_name("Europe/Paris") == "Europe/Paris"
    assert resolve_zone_name("not-a-zone") is None


def test_zone_token_is_stripped_and_pm_is_kept():
    text, zone = extract_zone_modifier("remind me tomorrow at 9am /sgt")
    assert zone == "Asia/Singapore"
    assert text == "remind me tomorrow at 9am"

    text, zone = extract_zone_modifier("call home at 8pm /paris /pm")
    assert zone == "Europe/Paris"
    assert text == "call home at 8pm /pm"


def test_unknown_or_two_zone_tokens_fail():
    with pytest.raises(ZoneTokenError):
        extract_zone_modifier("hello /mars")
    with pytest.raises(ZoneTokenError):
        extract_zone_modifier("hello /paris /sgt")


def test_tomorrow_9am_differs_between_paris_and_singapore():
    now = datetime(2026, 12, 3, 0, 0, tzinfo=ZoneInfo("UTC"))
    paris = parse_reminder_text("tomorrow at 9am", "Europe/Paris", now_utc=now)
    singapore = parse_reminder_text("tomorrow at 9am", "Asia/Singapore", now_utc=now)
    paris_local = paris.fire_at_utc.astimezone(ZoneInfo("Europe/Paris"))
    sg_local = singapore.fire_at_utc.astimezone(ZoneInfo("Asia/Singapore"))
    assert paris_local.date() == date(2026, 12, 4)
    assert paris_local.hour == 9
    assert sg_local.date() == date(2026, 12, 4)
    assert sg_local.hour == 9
    assert paris.fire_at_utc != singapore.fire_at_utc


def test_daily_rule_stores_local_hour_and_zone():
    now = datetime(2026, 12, 3, 0, 0, tzinfo=ZoneInfo("UTC"))
    parsed = parse_reminder_text("every day at 9am", "Europe/Paris", now_utc=now)
    assert parsed.recurrence_rule is not None
    assert parsed.recurrence_rule["timezone"] == "Europe/Paris"
    assert parsed.recurrence_rule["hour"] == 9
    spec = ScheduleSpec.from_json(
        ScheduleSpec(
            message=parsed.message,
            start_at_utc=parsed.fire_at_utc,
            recurrence=parsed.recurrence,
            timezone="Europe/Paris",
        ).to_json()
    )
    rule = spec.to_parsed_reminder().recurrence_rule
    assert rule is not None
    assert rule["timezone"] == "Europe/Paris"
    assert rule["hour"] == 9


def test_daily_paris_keeps_wall_clock_across_spring_dst():
    paris = ZoneInfo("Europe/Paris")
    before = datetime(2027, 3, 27, 9, 0, tzinfo=paris)
    rule = {
        "anchor_utc": before.astimezone(ZoneInfo("UTC")).isoformat(),
        "hour": 9,
        "minute": 0,
        "timezone": "Europe/Paris",
    }
    nxt = next_occurrence(RecurrenceKind.DAILY, rule, before)
    local = nxt.astimezone(paris)
    assert local.date() == date(2027, 3, 28)
    assert (local.hour, local.minute) == (9, 0)
    assert nxt.astimezone(ZoneInfo("UTC")).hour == 7

    nxt2 = next_occurrence(RecurrenceKind.DAILY, rule, nxt)
    local2 = nxt2.astimezone(paris)
    assert local2.date() == date(2027, 3, 29)
    assert (local2.hour, local2.minute) == (9, 0)
