from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from vpsbot.db.models import RecurrenceKind
from vpsbot.reminders.formatting import format_schedule_summary, recurrence_label_for_spec
from vpsbot.reminders.parsing import (
    ClarifyError,
    parse_multi_time_reminders,
    parse_reminder_text,
)
from vpsbot.reminders.recurrence import next_occurrence
from vpsbot.reminders.schedule_parse import format_recurrence_label
from vpsbot.reminders.schedule_spec import parsed_reminder_to_spec
from vpsbot.reminders.text_normalize import normalize_reminder_text
from vpsbot.utils.zones import extract_zone_modifier

PARIS = "Europe/Paris"
# Friday 1 Jan 2027, 19:30 Europe/Paris.
NOW = datetime(2027, 1, 1, 18, 30, tzinfo=ZoneInfo("UTC"))


def _parse(text: str, tz_name: str = PARIS, now: datetime = NOW):
    cleaned, zone = extract_zone_modifier(text)
    return parse_reminder_text(cleaned, zone or tz_name, now_utc=now)


def _local(parsed, tz_name: str = PARIS):
    return parsed.fire_at_utc.astimezone(ZoneInfo(tz_name))


@pytest.mark.parametrize(
    ("text", "message", "when", "kind", "weekdays", "label"),
    [
        (
            "look for internships fortnightly from 1 January 2027 9pm /paris",
            "look for internships",
            (2027, 1, 1, 21, 0),
            RecurrenceKind.FORTNIGHTLY,
            [4],
            "every 2 weeks (Fri)",
        ),
        (
            "look for internships fortnightly 9pm /paris",
            "look for internships",
            (2027, 1, 1, 21, 0),
            RecurrenceKind.FORTNIGHTLY,
            [4],
            "every 2 weeks (Fri)",
        ),
        (
            "look for internships every monday and wednesday 9pm /paris",
            "look for internships",
            (2027, 1, 4, 21, 0),
            RecurrenceKind.WEEKLY,
            [0, 2],
            "weekly on Mon, Wed",
        ),
        (
            "look for internships every monday 9pm /paris",
            "look for internships",
            (2027, 1, 4, 21, 0),
            RecurrenceKind.WEEKLY,
            [0],
            "weekly on Mon",
        ),
    ],
)
def test_owner_failures_from_1_jan_2027(text, message, when, kind, weekdays, label):
    parsed = _parse(text)
    local = _local(parsed)
    assert parsed.message == message
    assert (local.year, local.month, local.day, local.hour, local.minute) == when
    assert parsed.recurrence == kind
    assert parsed.recurrence_rule is not None
    assert parsed.recurrence_rule["weekdays"] == weekdays
    spec = parsed_reminder_to_spec(parsed)
    assert recurrence_label_for_spec(spec) == label
    summary = format_schedule_summary(spec, PARIS)
    assert f"Repeats: {label}." in summary
    assert "look for internships" in summary


@pytest.mark.parametrize(
    "phrase",
    [
        "fortnightly",
        "every other week",
        "biweekly",
        "bi-weekly",
        "every 2 weeks",
        "every fortnight",
    ],
)
def test_fortnightly_phrasings(phrase):
    parsed = _parse(f"look for internships {phrase} 9pm")
    assert parsed.message == "look for internships"
    assert parsed.recurrence == RecurrenceKind.FORTNIGHTLY
    assert parsed.recurrence_rule["interval_weeks"] == 2
    local = _local(parsed)
    assert (local.month, local.day, local.hour) == (1, 1, 21)


@pytest.mark.parametrize(
    ("text", "weekdays", "first"),
    [
        ("every mon and wed 9pm water plants", [0, 2], (1, 4)),
        ("every monday, wednesday and friday 9pm water plants", [0, 2, 4], (1, 1)),
        ("every mon/wed 9pm water plants", [0, 2], (1, 4)),
        ("weekdays 9pm water plants", [0, 1, 2, 3, 4], (1, 1)),
        ("weekends 9pm water plants", [5, 6], (1, 2)),
        ("every monday, wednesday and friday 9pm", [0, 2, 4], (1, 1)),
    ],
)
def test_multi_weekday_phrasings(text, weekdays, first):
    parsed = _parse(text)
    local = _local(parsed)
    assert parsed.recurrence == RecurrenceKind.WEEKLY
    assert parsed.recurrence_rule["weekdays"] == weekdays
    assert (local.month, local.day, local.hour) == (*first, 21)
    if "water plants" in text:
        assert parsed.message == "water plants"


def test_every_n_weeks_and_days():
    weeks = _parse("check passport every 3 weeks 9pm")
    assert weeks.message == "check passport"
    assert weeks.recurrence_rule["interval_weeks"] == 3
    days = _parse("check passport every 3 days 9pm")
    assert days.recurrence == RecurrenceKind.INTERVAL
    assert days.recurrence_rule["interval_days"] == 3
    assert days.message == "check passport"


def test_starting_anchor_and_until():
    parsed = _parse(
        "look for internships every monday starting 1 January 2027 9pm until 1 March 2027"
    )
    local = _local(parsed)
    assert parsed.message == "look for internships"
    assert (local.year, local.month, local.day, local.hour) == (2027, 1, 4, 21)
    assert parsed.recurrence_rule["ends_at"]


def test_twice_a_week_asks_for_days():
    with pytest.raises(ClarifyError, match="monday and thursday"):
        _parse("look for internships twice a week 9pm")


def test_bare_weekday_list_asks_for_every():
    with pytest.raises(ClarifyError, match="every monday and wednesday"):
        _parse("look for internships monday and wednesday 9pm")


def test_task_keeps_and_and_from():
    parsed = _parse("call mum and dad tomorrow at 5pm")
    assert parsed.message == "call mum and dad"
    parsed = _parse("collect parcel from chop ah tat at 6pm on 23 september 2027")
    assert "from chop ah tat" in parsed.message
    assert parsed.recurrence == RecurrenceKind.NONE


def test_comma_times_keep_weekday_repeat():
    parsed = parse_multi_time_reminders(
        "look for internships every monday and wednesday 9am, 10am",
        PARIS,
        now_utc=NOW,
    )
    assert parsed is not None
    assert len(parsed) == 2
    assert {item.message for item in parsed} == {"look for internships"}
    assert {tuple(item.recurrence_rule["weekdays"]) for item in parsed} == {(0, 2)}
    hours = sorted(_local(item).hour for item in parsed)
    assert hours == [9, 10]
    assert all(_local(item).day == 4 for item in parsed)


def test_next_occurrence_monday_wednesday_and_dst():
    parsed = _parse("look for internships every monday and wednesday 9pm")
    nxt = next_occurrence(
        parsed.recurrence,
        parsed.recurrence_rule,
        parsed.fire_at_utc,
    )
    local = nxt.astimezone(ZoneInfo(PARIS))
    assert (local.year, local.month, local.day, local.hour) == (2027, 1, 6, 21)
    assert local.strftime("%A") == "Wednesday"

    # Europe/Paris springs forward on 28 March 2027. 9am must stay 9am.
    spring = parse_reminder_text(
        "every sunday 9am stretch",
        PARIS,
        now_utc=datetime(2027, 3, 20, 12, 0, tzinfo=ZoneInfo("UTC")),
    )
    after = spring.fire_at_utc
    nxt = next_occurrence(spring.recurrence, spring.recurrence_rule, after)
    local = nxt.astimezone(ZoneInfo(PARIS))
    assert local.hour == 9 and local.minute == 0
    assert local.strftime("%A") == "Sunday"


def test_fortnightly_next_is_two_weeks_later():
    parsed = _parse("look for internships fortnightly 9pm")
    nxt = next_occurrence(parsed.recurrence, parsed.recurrence_rule, parsed.fire_at_utc)
    local = nxt.astimezone(ZoneInfo(PARIS))
    assert (local.year, local.month, local.day, local.hour) == (2027, 1, 15, 21)


def test_legacy_weekly_rule_without_weekdays_still_advances():
    rule = {
        "anchor_utc": "2026-01-05T09:00:00+00:00",
        "weekday": 0,
        "hour": 9,
        "minute": 0,
    }
    after = datetime(2026, 1, 5, 10, 0, tzinfo=ZoneInfo("UTC"))
    nxt = next_occurrence(RecurrenceKind.WEEKLY, rule, after)
    assert nxt.weekday() == 0
    assert nxt > after


def test_abbrev_list_normalizes():
    assert (
        normalize_reminder_text("every mon and wed 9pm")
        == "every monday and wednesday 9pm"
    )


def test_biweekly_label_documents_two_weeks():
    assert "2 weeks" in format_recurrence_label(
        RecurrenceKind.FORTNIGHTLY, weekdays=[4], interval_weeks=2
    )


def _slot_parse(text: str):
    cleaned, zone = extract_zone_modifier(text)
    multi = parse_multi_time_reminders(cleaned, zone or PARIS, now_utc=NOW)
    if multi:
        return multi
    return [_parse(text)]


@pytest.mark.parametrize(
    "text",
    [
        "gym twice a week on tuesdays 6pm and thursdays 8pm /paris",
        "gym every tue 6pm and thu 8pm /paris",
        "gym tuesdays at 6pm and thursdays at 8pm /paris",
        "gym on tue at 18:00, thu at 20:00 /paris",
    ],
)
def test_tue_thu_per_day_times(text):
    parsed = _slot_parse(text)
    assert len(parsed) == 2
    assert {item.message for item in parsed} == {"gym"}
    locals_ = [_local(item) for item in parsed]
    assert [(item.day, item.hour, item.minute) for item in locals_] == [(5, 18, 0), (7, 20, 0)]
    assert locals_[0].strftime("%A") == "Tuesday"
    assert locals_[1].strftime("%A") == "Thursday"
    specs = [parsed_reminder_to_spec(item) for item in parsed]
    assert recurrence_label_for_spec(specs[0]) == "weekly on Tue 18:00, Thu 20:00"
    summary = format_schedule_summary(specs[0], PARIS)
    assert "Repeats: weekly on Tue 18:00, Thu 20:00." in summary


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "gym mon 9am, wed 2pm and fri 5pm",
            [(4, 9, 0), (6, 14, 0), (8, 17, 0)],
        ),
        (
            "gym every monday 9am and 5pm",
            [(4, 9, 0), (4, 17, 0)],
        ),
        (
            "gym fortnightly on tue 6pm and thu 8pm",
            [(5, 18, 0), (7, 20, 0)],
        ),
    ],
)
def test_other_per_day_time_permutations(text, expected):
    parsed = _slot_parse(text)
    assert [(_local(item).day, _local(item).hour, _local(item).minute) for item in parsed] == expected
    assert {item.message for item in parsed} == {"gym"}
    if "fortnightly" in text:
        assert {item.recurrence for item in parsed} == {RecurrenceKind.FORTNIGHTLY}
        assert recurrence_label_for_spec(parsed_reminder_to_spec(parsed[0])).startswith(
            "every 2 weeks on Tue 18:00, Thu 20:00"
        )


def test_same_time_twice_a_week_stays_one_reminder():
    parsed = _parse("gym twice a week on tue and thu 6pm")
    local = _local(parsed)
    assert parsed.message == "gym"
    assert parsed.recurrence_rule["weekdays"] == [1, 3]
    assert (local.day, local.hour) == (5, 18)
    assert recurrence_label_for_spec(parsed_reminder_to_spec(parsed)) == "weekly on Tue, Thu"


def test_three_times_a_week_same_clock():
    parsed = _parse("gym three times a week on mon, wed, fri 7am")
    assert parsed.message == "gym"
    assert parsed.recurrence_rule["weekdays"] == [0, 2, 4]
    assert _local(parsed).hour == 7
    assert _local(parsed).day == 4


def test_count_mismatch_and_missing_days_ask():
    with pytest.raises(ClarifyError, match="exactly 2 days"):
        _parse("gym twice a week on mon, wed, fri 7am")
    with pytest.raises(ClarifyError, match="needs the days"):
        _parse("gym twice a week")


def test_slots_keep_from_and_until():
    parsed = _slot_parse(
        "gym twice a week on tue 6pm and thu 8pm from 1 January 2027 until 1 March 2027"
    )
    assert len(parsed) == 2
    assert parsed[0].recurrence_rule["ends_at"]
    assert _local(parsed[0]).day == 5
    assert {item.message for item in parsed} == {"gym"}


def test_comma_times_still_work_after_slot_parser():
    now = datetime(2026, 10, 21, 23, 0, tzinfo=ZoneInfo("UTC"))
    parsed = parse_multi_time_reminders(
        "take meds at 8am, 3pm, 8pm",
        "Asia/Singapore",
        now_utc=now,
    )
    assert parsed is not None
    assert len(parsed) == 3
    assert {item.message for item in parsed} == {"take meds"}
