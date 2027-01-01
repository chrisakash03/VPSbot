from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import dateparser

from vpsbot.db.models import RecurrenceKind

WEEKDAY_MAP = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
WEEKDAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
WEEKDAYS_MON_FRI = (0, 1, 2, 3, 4)
WEEKDAYS_WEEKEND = (5, 6)

_WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_WEEKDAY_LIST = rf"(?:{_WEEKDAY})(?:\s*(?:,|/|&|and)\s*(?:{_WEEKDAY}))*"
_MONTH_NAME = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?"
)
_DAY_NUM = r"\d{1,2}(?:st|nd|rd|th)?"
_CALENDAR_DATE = (
    rf"(?:"
    rf"\d{{4}}-\d{{1,2}}-\d{{1,2}}"
    rf"|{_DAY_NUM}\s+(?:{_MONTH_NAME})(?:\s+\d{{4}})?"
    rf"|(?:{_MONTH_NAME})\s+{_DAY_NUM}(?:\s+\d{{4}})?"
    rf"|today|tomorrow"
    rf")"
)

_TWICE_A_WEEK = re.compile(
    r"\b(?:twice\s+a\s+week|two\s+times\s+a\s+week|2\s+times\s+a\s+week)\b",
    re.I,
)
_FORTNIGHTLY = re.compile(
    r"\b(?:fortnightly|bi-?weekly|every\s+other\s+week|every\s+fortnight)\b",
    re.I,
)
_EVERY_N_WEEKS = re.compile(r"\bevery\s+(\d+)\s+weeks?\b", re.I)
_EVERY_N_DAYS = re.compile(r"\bevery\s+(\d+)\s+days?\b", re.I)
_EVERY_OTHER_DAY = re.compile(r"\bevery\s+other\s+day\b", re.I)
_EVERY_DAY = re.compile(r"\b(?:every\s+day|daily)\b", re.I)
_EVERY_WEEK = re.compile(r"\b(?:every\s+week|weekly)\b", re.I)
_EVERY_WEEKDAYS = re.compile(
    rf"\bevery\s+(?P<days>{_WEEKDAY_LIST})\b",
    re.I,
)
_WEEKDAYS_WORD = re.compile(r"\b(?:on\s+)?(?:every\s+)?weekdays\b|\bevery\s+weekday\b", re.I)
_WEEKENDS_WORD = re.compile(r"\b(?:on\s+)?(?:every\s+)?weekends\b|\bevery\s+weekend\b", re.I)
_ON_WEEKDAY_LIST = re.compile(
    rf"\bon\s+(?P<days>{_WEEKDAY_LIST})\b",
    re.I,
)
_BARE_WEEKDAY_LIST = re.compile(
    rf"\b(?P<days>{_WEEKDAY}\s*(?:,|/|&|and)\s*{_WEEKDAY_LIST})\b",
    re.I,
)
_START_ANCHOR = re.compile(
    rf"\b(?:from|starting(?:\s+on)?)\s+(?P<date>{_CALENDAR_DATE})\b",
    re.I,
)
_UNTIL_ANCHOR = re.compile(
    rf"\buntil\s+(?P<date>{_CALENDAR_DATE})\b",
    re.I,
)
_UNTIL_VAGUE = re.compile(r"\buntil\b", re.I)
_EVERY_LEFTOVER = re.compile(r"\bevery\b", re.I)
_TIME_CORE = (
    r"(?:\d{1,2}:\d{2}(?:\s*(?:a\.?m\.?|p\.?m\.?))?|"
    r"(?:\d{1,2}\.\d{2}|\d{3,4}|\d{1,2})\s*(?:a\.?m\.?|p\.?m\.?))"
)
_TIME_TOKEN = re.compile(rf"\b{_TIME_CORE}\b", re.I)
_COUNT_WORDS = {
    "once": 1,
    "twice": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
}
_COUNT_A_WEEK = re.compile(
    r"\b(?:(?P<once>once)\s+a\s+week|(?P<twice>twice)\s+a\s+week|"
    r"(?P<word>three|four|five|six|seven|\d+)\s+times\s+a\s+week)\b",
    re.I,
)
_DAY_TIME = re.compile(
    rf"\b(?P<day>{_WEEKDAY})\b(?:\s+at)?\s+(?P<time>{_TIME_CORE})\b",
    re.I,
)


class ScheduleClarify(Exception):
    """The schedule is ambiguous, so nothing should be stored."""


@dataclass(frozen=True)
class WeekdaySlot:
    weekday: int
    time_token: str


@dataclass
class ExtractedSchedule:
    recurrence: RecurrenceKind = RecurrenceKind.NONE
    weekdays: tuple[int, ...] = ()
    interval_weeks: int | None = None
    interval_days: int | None = None
    start_on: date | None = None
    until_on: date | None = None
    spans: list[tuple[int, int]] = field(default_factory=list)
    phrase: str | None = None
    weekly_count: int | None = None
    slots: tuple[WeekdaySlot, ...] = ()

    @property
    def has_repeat(self) -> bool:
        return self.recurrence != RecurrenceKind.NONE


def _parse_weekday_list(raw: str) -> tuple[int, ...]:
    found: list[int] = []
    for name in re.findall(_WEEKDAY, raw, flags=re.I):
        idx = WEEKDAY_MAP[name.lower()]
        if idx not in found:
            found.append(idx)
    return tuple(found)


def _dateparser_settings(tz_name: str, now_utc: datetime | None) -> dict[str, Any]:
    base = (now_utc or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(tz_name))
    return {
        "TIMEZONE": tz_name,
        "RETURN_AS_TIMEZONE_AWARE": True,
        "PREFER_DATES_FROM": "future",
        "RELATIVE_BASE": base,
    }


def parse_anchor_date(
    phrase: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> date | None:
    lowered = phrase.strip().lower()
    now = now_utc or datetime.now(ZoneInfo("UTC"))
    today = now.astimezone(ZoneInfo(tz_name)).date()
    if lowered == "today":
        return today
    if lowered == "tomorrow":
        return today + timedelta(days=1)
    parsed = dateparser.parse(phrase, settings=_dateparser_settings(tz_name, now_utc))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(tz_name))
    return parsed.astimezone(ZoneInfo(tz_name)).date()


def _add_span(spans: list[tuple[int, int]], start: int, end: int) -> None:
    spans.append((start, end))


def _merge_connector_spans(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Swallow and/on/at/commas that only join schedule pieces."""
    if not spans:
        return spans
    ordered = sorted(spans)
    merged = [ordered[0]]
    connector = re.compile(r"^[\s,]*(?:(?:and|on|at|&|/)\s*)*$", re.I)
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        gap = text[prev_end:start]
        if start >= prev_end and connector.match(gap):
            merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def blank_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for index in range(max(0, start), min(len(chars), end)):
            chars[index] = " "
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def _count_from_match(match: re.Match[str]) -> int:
    if match.group("once"):
        return 1
    if match.group("twice"):
        return 2
    word = match.group("word").lower()
    if word.isdigit():
        return int(word)
    return _COUNT_WORDS[word]


def extract_weekday_slots(text: str) -> tuple[WeekdaySlot, ...]:
    """Return per-day or multi-time slots when the clocks are not all the same."""
    pairs = [
        WeekdaySlot(WEEKDAY_MAP[match.group("day").lower()], match.group("time"))
        for match in _DAY_TIME.finditer(text)
    ]
    times = [match.group(0) for match in _TIME_TOKEN.finditer(text)]
    days = [WEEKDAY_MAP[name.lower()] for name in re.findall(_WEEKDAY, text, flags=re.I)]
    unique_days: list[int] = []
    for day in days:
        if day not in unique_days:
            unique_days.append(day)

    slots: list[WeekdaySlot] = []
    if len(pairs) >= 2:
        slots = pairs
        paired_times = {slot.time_token.lower() for slot in pairs}
        leftover_times = [token for token in times if token.lower() not in paired_times]
        if leftover_times and pairs:
            last_day = pairs[-1].weekday
            for token in leftover_times:
                slots.append(WeekdaySlot(last_day, token))
    elif (
        len(pairs) == 1
        and len(times) >= 2
        and len(unique_days) == 1
        and re.search(r"\b(?:every|weekly|once|twice|times\s+a\s+week)\b", text, re.I)
        and not re.search(r"\b(?:today|tomorrow|tonight|next)\b", text, re.I)
    ):
        day = pairs[0].weekday
        slots = [WeekdaySlot(day, token) for token in times]
    elif len(unique_days) >= 2 and len(times) == 1 and len(pairs) <= 1:
        slots = [WeekdaySlot(day, times[0]) for day in unique_days]
    else:
        return ()

    clocks = {slot.time_token.lower().replace(" ", "") for slot in slots}
    days_used = {slot.weekday for slot in slots}
    if len(slots) < 2:
        return ()
    if len(clocks) == 1 and len(days_used) >= 2 and len(times) == 1:
        # Same clock on several days stays one reminder with a weekday set.
        return ()
    return tuple(slots)


def extract_schedule(
    text: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> ExtractedSchedule:
    """Find the repeat, start, and until spans. Raise when the wording is ambiguous."""
    extracted = ExtractedSchedule()
    spans: list[tuple[int, int]] = []

    count_match = _COUNT_A_WEEK.search(text)
    if count_match:
        extracted.weekly_count = _count_from_match(count_match)
        extracted.recurrence = RecurrenceKind.WEEKLY
        extracted.interval_weeks = 1
        extracted.phrase = count_match.group(0)
        _add_span(spans, count_match.start(), count_match.end())

    slots = extract_weekday_slots(text)
    extracted.slots = slots

    bare_list = _BARE_WEEKDAY_LIST.search(text)
    every_days = _EVERY_WEEKDAYS.search(text)
    has_clock = text_has_clock(text)
    if (
        bare_list
        and every_days is None
        and not slots
        and not (has_clock and extracted.weekly_count)
        and not (has_clock and re.search(r"\bon\s+", text, re.I))
    ):
        raise ScheduleClarify(
            "Name the repeat, for example 'every monday and wednesday at 9pm'."
        )

    fortnight = _FORTNIGHTLY.search(text)
    n_weeks = _EVERY_N_WEEKS.search(text)
    n_days = _EVERY_N_DAYS.search(text)
    other_day = _EVERY_OTHER_DAY.search(text)
    every_day = _EVERY_DAY.search(text)
    every_week = _EVERY_WEEK.search(text)
    weekdays_word = _WEEKDAYS_WORD.search(text)
    weekends_word = _WEEKENDS_WORD.search(text)

    if n_days:
        n = int(n_days.group(1))
        if n < 1:
            raise ScheduleClarify("Use at least every 1 day.")
        extracted.recurrence = RecurrenceKind.INTERVAL
        extracted.interval_days = n
        extracted.phrase = n_days.group(0)
        _add_span(spans, n_days.start(), n_days.end())
    elif other_day:
        extracted.recurrence = RecurrenceKind.INTERVAL
        extracted.interval_days = 2
        extracted.phrase = other_day.group(0)
        _add_span(spans, other_day.start(), other_day.end())
    elif every_day:
        extracted.recurrence = RecurrenceKind.DAILY
        extracted.phrase = every_day.group(0)
        _add_span(spans, every_day.start(), every_day.end())
    elif n_weeks:
        n = int(n_weeks.group(1))
        if n < 1:
            raise ScheduleClarify("Use at least every 1 week.")
        extracted.interval_weeks = n
        extracted.recurrence = (
            RecurrenceKind.WEEKLY
            if n == 1
            else RecurrenceKind.FORTNIGHTLY
            if n == 2
            else RecurrenceKind.WEEKLY
        )
        extracted.phrase = n_weeks.group(0)
        _add_span(spans, n_weeks.start(), n_weeks.end())
    elif fortnight:
        extracted.recurrence = RecurrenceKind.FORTNIGHTLY
        extracted.interval_weeks = 2
        extracted.phrase = fortnight.group(0)
        _add_span(spans, fortnight.start(), fortnight.end())
    elif every_week:
        extracted.recurrence = RecurrenceKind.WEEKLY
        extracted.interval_weeks = 1
        extracted.phrase = every_week.group(0)
        _add_span(spans, every_week.start(), every_week.end())

    if slots:
        days = []
        for slot in slots:
            if slot.weekday not in days:
                days.append(slot.weekday)
        extracted.weekdays = tuple(days)
        if extracted.recurrence == RecurrenceKind.NONE:
            extracted.recurrence = RecurrenceKind.WEEKLY
            extracted.interval_weeks = 1
        for match in _DAY_TIME.finditer(text):
            _add_span(spans, match.start(), match.end())
        for match in _TIME_TOKEN.finditer(text):
            _add_span(spans, match.start(), match.end())
        for match in re.finditer(rf"\b{_WEEKDAY}\b", text, flags=re.I):
            _add_span(spans, match.start(), match.end())
        extracted.phrase = extracted.phrase or "weekday slots"
        for match in re.finditer(r"\bevery\b", text, flags=re.I):
            _add_span(spans, match.start(), match.end())
    elif every_days:
        days = _parse_weekday_list(every_days.group("days"))
        extracted.weekdays = days
        if extracted.recurrence == RecurrenceKind.NONE:
            extracted.recurrence = RecurrenceKind.WEEKLY
            extracted.interval_weeks = 1
        elif extracted.recurrence == RecurrenceKind.DAILY:
            raise ScheduleClarify(
                "Use either every day or named weekdays, not both."
            )
        extracted.phrase = extracted.phrase or every_days.group(0)
        _add_span(spans, every_days.start(), every_days.end())
    elif weekdays_word and extracted.recurrence in {
        RecurrenceKind.NONE,
        RecurrenceKind.WEEKLY,
        RecurrenceKind.FORTNIGHTLY,
    }:
        extracted.weekdays = WEEKDAYS_MON_FRI
        if extracted.recurrence == RecurrenceKind.NONE:
            extracted.recurrence = RecurrenceKind.WEEKLY
            extracted.interval_weeks = 1
        extracted.phrase = extracted.phrase or weekdays_word.group(0)
        _add_span(spans, weekdays_word.start(), weekdays_word.end())
    elif weekends_word and extracted.recurrence in {
        RecurrenceKind.NONE,
        RecurrenceKind.WEEKLY,
        RecurrenceKind.FORTNIGHTLY,
    }:
        extracted.weekdays = WEEKDAYS_WEEKEND
        if extracted.recurrence == RecurrenceKind.NONE:
            extracted.recurrence = RecurrenceKind.WEEKLY
            extracted.interval_weeks = 1
        extracted.phrase = extracted.phrase or weekends_word.group(0)
        _add_span(spans, weekends_word.start(), weekends_word.end())
    elif bare_list and has_clock and not extracted.weekdays:
        extracted.weekdays = _parse_weekday_list(bare_list.group("days"))
        if extracted.recurrence == RecurrenceKind.NONE:
            extracted.recurrence = RecurrenceKind.WEEKLY
            extracted.interval_weeks = 1
        extracted.phrase = extracted.phrase or bare_list.group(0)
        _add_span(spans, bare_list.start(), bare_list.end())

    if extracted.has_repeat and not extracted.weekdays:
        on_days = _ON_WEEKDAY_LIST.search(text)
        if on_days:
            extracted.weekdays = _parse_weekday_list(on_days.group("days"))
            _add_span(spans, on_days.start(), on_days.end())

    start = _START_ANCHOR.search(text)
    if start:
        parsed = parse_anchor_date(start.group("date"), tz_name, now_utc)
        if parsed is None:
            raise ScheduleClarify(
                "I could not read that start date. Try 'from 1 January 2027'."
            )
        extracted.start_on = parsed
        _add_span(spans, start.start(), start.end())

    until = _UNTIL_ANCHOR.search(text)
    if until:
        parsed = parse_anchor_date(until.group("date"), tz_name, now_utc)
        if parsed is None:
            raise ScheduleClarify(
                "I could not read that end date. Try 'until 1 March 2027'."
            )
        extracted.until_on = parsed
        _add_span(spans, until.start(), until.end())
    elif _UNTIL_VAGUE.search(blank_spans(text, spans)):
        raise ScheduleClarify(
            "Give a full end date, for example 'until 1 March 2027'."
        )

    spans = _merge_connector_spans(text, spans)
    named_days = extracted.weekdays or tuple(slot.weekday for slot in extracted.slots)
    if extracted.weekly_count is not None:
        if not named_days:
            raise ScheduleClarify(
                "Twice a week needs the days. Try 'every monday and thursday at 9pm'."
                if extracted.weekly_count == 2
                else f"{extracted.weekly_count} times a week needs the days named."
            )
        if len(named_days) != extracted.weekly_count:
            raise ScheduleClarify(
                f"That says {extracted.weekly_count} times a week, but "
                f"{len(named_days)} days were named. Name exactly "
                f"{extracted.weekly_count} days."
            )

    remainder = blank_spans(text, spans)
    leftover_every = _EVERY_LEFTOVER.search(remainder)
    if leftover_every:
        raise ScheduleClarify(
            "I could not read that repeat. Try 'every monday and wednesday at 9pm' "
            "or 'fortnightly at 9pm'."
        )

    extracted.spans = spans
    if extracted.recurrence == RecurrenceKind.WEEKLY and extracted.interval_weeks is None:
        extracted.interval_weeks = 1
    if extracted.recurrence == RecurrenceKind.FORTNIGHTLY and extracted.interval_weeks is None:
        extracted.interval_weeks = 2
    return extracted


def text_has_clock(text: str) -> bool:
    return _TIME_TOKEN.search(text) is not None


def weekday_short(index: int) -> str:
    return WEEKDAY_SHORT[index]


def format_weekday_list(weekdays: tuple[int, ...] | list[int]) -> str:
    days = tuple(weekdays)
    if days == WEEKDAYS_MON_FRI:
        return "weekdays"
    if days == WEEKDAYS_WEEKEND:
        return "weekends"
    return ", ".join(weekday_short(day) for day in days)


def format_slot_clock(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


def format_series_slots(
    kind: RecurrenceKind | str,
    slots: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    interval_weeks: int | None = None,
) -> str:
    kind_value = kind.value if isinstance(kind, RecurrenceKind) else str(kind)
    weeks = interval_weeks
    if weeks is None:
        weeks = 2 if kind_value == RecurrenceKind.FORTNIGHTLY.value else 1
    bits = [
        f"{weekday_short(int(slot['weekday']))} {format_slot_clock(int(slot['hour']), int(slot['minute']))}"
        for slot in slots
    ]
    joined = ", ".join(bits)
    if weeks == 1:
        return f"weekly on {joined}"
    if weeks == 2:
        return f"every 2 weeks on {joined}"
    return f"every {weeks} weeks on {joined}"


def format_recurrence_label(
    kind: RecurrenceKind | str,
    *,
    weekdays: tuple[int, ...] | list[int] | None = None,
    interval_weeks: int | None = None,
    interval_days: int | None = None,
    weekday: int | None = None,
    series_slots: list[dict[str, Any]] | None = None,
) -> str:
    if series_slots:
        return format_series_slots(kind, series_slots, interval_weeks)
    kind_value = kind.value if isinstance(kind, RecurrenceKind) else str(kind)
    days = tuple(weekdays or ())
    if not days and weekday is not None:
        days = (int(weekday),)
    if kind_value == RecurrenceKind.NONE.value:
        return "once"
    if kind_value == RecurrenceKind.DAILY.value:
        return "every day"
    if kind_value == RecurrenceKind.INTERVAL.value:
        n = int(interval_days or 1)
        return "every day" if n == 1 else f"every {n} days"
    weeks = interval_weeks
    if weeks is None:
        weeks = 2 if kind_value == RecurrenceKind.FORTNIGHTLY.value else 1
    if kind_value in {RecurrenceKind.WEEKLY.value, RecurrenceKind.FORTNIGHTLY.value} or weeks:
        if weeks == 1:
            if not days:
                return "weekly"
            if len(days) == 1:
                return f"weekly on {weekday_short(days[0])}"
            return f"weekly on {format_weekday_list(days)}"
        if weeks == 2:
            if len(days) == 1:
                return f"every 2 weeks ({weekday_short(days[0])})"
            if days:
                return f"every 2 weeks on {format_weekday_list(days)}"
            return "every 2 weeks"
        if days:
            return f"every {weeks} weeks on {format_weekday_list(days)}"
        return f"every {weeks} weeks"
    if kind_value == RecurrenceKind.MONTHLY.value:
        return "monthly"
    if kind_value == RecurrenceKind.YEARLY.value:
        return "yearly"
    return kind_value
