from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import dateparser
from dateparser.search import search_dates

from vpsbot.db.models import RecurrenceKind
from vpsbot.reminders.schedule_parse import (
    ExtractedSchedule,
    ScheduleClarify,
    WeekdaySlot,
    blank_spans,
    extract_schedule,
    extract_weekday_slots,
)
from vpsbot.reminders.text_normalize import (
    interval_days_from_text,
    normalize_reminder_text,
    strip_schedule_duration_phrases,
)
from vpsbot.utils.timezone import format_local, to_utc

RECURRENCE_PATTERNS: list[tuple[re.Pattern[str], RecurrenceKind, str]] = [
    (re.compile(r"\bevery\s+day\b", re.I), RecurrenceKind.DAILY, "every day"),
    (re.compile(r"\bevery\s+week\b", re.I), RecurrenceKind.WEEKLY, "every week"),
    (
        re.compile(r"\bevery\s+monday\b", re.I),
        RecurrenceKind.WEEKLY,
        "every monday",
    ),
    (
        re.compile(r"\bevery\s+tuesday\b", re.I),
        RecurrenceKind.WEEKLY,
        "every tuesday",
    ),
    (
        re.compile(r"\bevery\s+wednesday\b", re.I),
        RecurrenceKind.WEEKLY,
        "every wednesday",
    ),
    (
        re.compile(r"\bevery\s+thursday\b", re.I),
        RecurrenceKind.WEEKLY,
        "every thursday",
    ),
    (
        re.compile(r"\bevery\s+friday\b", re.I),
        RecurrenceKind.WEEKLY,
        "every friday",
    ),
    (
        re.compile(r"\bevery\s+saturday\b", re.I),
        RecurrenceKind.WEEKLY,
        "every saturday",
    ),
    (
        re.compile(r"\bevery\s+sunday\b", re.I),
        RecurrenceKind.WEEKLY,
        "every sunday",
    ),
    (
        re.compile(r"\bevery\s+2\s+weeks?\b", re.I),
        RecurrenceKind.FORTNIGHTLY,
        "every 2 weeks",
    ),
    (
        re.compile(r"\bevery\s+fortnight\b", re.I),
        RecurrenceKind.FORTNIGHTLY,
        "every fortnight",
    ),
    (re.compile(r"\bevery\s+month\b", re.I), RecurrenceKind.MONTHLY, "every month"),
    (re.compile(r"\bevery\s+year\b", re.I), RecurrenceKind.YEARLY, "every year"),
    (
        re.compile(r"\bevery\s+year\s+on\s+my\s+birthday\b", re.I),
        RecurrenceKind.YEARLY,
        "every year on my birthday",
    ),
]

# Times like 12:48pm, 1250pm, 11.00pm, 9 am (dateparser.search often misses these).
_TIME_TOKEN = re.compile(
    r"\b(?P<t>(?:\d{1,2}:\d{2}(?:\s*(?:a\.?m\.?|p\.?m\.?))?|"
    r"(?:\d{1,2}\.\d{2}|\d{3,4}|\d{1,2})\s*(?:a\.?m\.?|p\.?m\.?)))\b",
    re.I,
)
_DAY_ANCHOR = re.compile(r"\b(today|tomorrow|tonight)\b", re.I)
# search_dates drops or splits these ("13 october 2026 6am" -> nothing, or
# "2026" + "6am" read as 11 June). dateparser.parse on the span itself is reliable.
_MONTH_NAME = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?"
)
_DAY_NUM = r"\d{1,2}(?:st|nd|rd|th)?"
_CALENDAR_DATE = re.compile(
    rf"\b(?:"
    rf"\d{{4}}-\d{{1,2}}-\d{{1,2}}"
    rf"|{_DAY_NUM}\s+(?:{_MONTH_NAME})(?:\s+\d{{4}})?"
    rf"|(?:{_MONTH_NAME})\s+{_DAY_NUM}(?:\s+\d{{4}})?"
    rf")\b",
    re.I,
)
_CALENDAR_DATE_PHRASE = re.compile(
    rf"(?:\b(?:on|at|by)\s+)?{_CALENDAR_DATE.pattern}",
    re.I,
)

WEEKDAY_MAP = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
# "this sat 10am" is a weekday plus a clock. search_dates reads the "10" as
# October and returns midnight on a later year, and the clock-token path
# otherwise assumes today whenever that clock is still ahead.
_RELATIVE_WEEKDAY = re.compile(
    r"\b(?:(?P<prep>on|by|this|next|coming)\s+)?"
    r"(?P<day>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)


@dataclass(frozen=True)
class ParsedReminder:
    message: str
    fire_at_utc: datetime
    recurrence: RecurrenceKind
    recurrence_rule: dict[str, Any] | None


class ParseError(Exception):
    pass


class ClarifyError(ParseError):
    """Ambiguous schedule wording. Nothing should be stored."""


# "now" is the current instant. It shows up in reminder text ("can do now")
# and should not be a second fire time.
_NOW_FRAGMENT = re.compile(r"^now(?:\s*\+)?$", re.I)
# "to" after a clock time is an infinitive ("5pm to ask"). Other languages
# read "to" as a weekday, which drops the real day word such as "friday".
_INFINITIVE_TO_AFTER_TIME = re.compile(r"((?:a|p)\.?m\.?)\s+to\b", re.I)


def _dateparser_settings(tz_name: str, now_utc: datetime | None = None) -> dict[str, Any]:
    base = (now_utc or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(tz_name))
    return {
        "TIMEZONE": tz_name,
        "RETURN_AS_TIMEZONE_AWARE": True,
        "PREFER_DATES_FROM": "future",
        "RELATIVE_BASE": base,
    }


def _text_for_date_search(text: str) -> str:
    text = _INFINITIVE_TO_AFTER_TIME.sub(r"\1", text)
    return re.sub(r"\bnow\b", " ", text, flags=re.I)


def _strip_phrase(text: str, phrase: str) -> str:
    return re.sub(re.escape(phrase), "", text, flags=re.IGNORECASE).strip()


def _extract_or_clarify(
    text: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> ExtractedSchedule:
    try:
        return extract_schedule(text, tz_name, now_utc)
    except ScheduleClarify as exc:
        raise ClarifyError(str(exc)) from exc


def _detect_recurrence(
    text: str,
    tz_name: str = "UTC",
    now_utc: datetime | None = None,
) -> tuple[RecurrenceKind, str | None, str, int | None]:
    extracted = _extract_or_clarify(text, tz_name, now_utc)
    remainder = blank_spans(text, extracted.spans)
    if extracted.recurrence != RecurrenceKind.NONE:
        return (
            extracted.recurrence,
            extracted.phrase,
            remainder,
            extracted.interval_days,
        )
    interval = interval_days_from_text(text)
    if interval is not None:
        n, phrase = interval
        return RecurrenceKind.INTERVAL, phrase, _strip_phrase(text, phrase), n
    lowered = text.lower()
    for pattern, kind, phrase in RECURRENCE_PATTERNS:
        if pattern.search(lowered):
            remaining = _strip_phrase(text, phrase)
            return kind, phrase, remaining, None
    return RecurrenceKind.NONE, None, text, None


def _extract_weekday(phrase: str | None) -> int | None:
    if not phrase:
        return None
    for name, idx in WEEKDAY_MAP.items():
        if name in phrase.lower():
            return idx
    return None


def _strip_reminder_prefix(text: str) -> str:
    return re.sub(
        r"^(remind me to|remind me|reminder to|reminder)\s+",
        "",
        text.strip(),
        flags=re.I,
    ).strip()


def _best_time_match(text: str) -> re.Match[str] | None:
    best: re.Match[str] | None = None
    for match in _TIME_TOKEN.finditer(text):
        token = match.group("t")
        if not _normalize_time_token(token):
            continue
        if best is None or len(token) > len(best.group("t")):
            best = match
    return best


def _find_time_token(text: str) -> str | None:
    match = _best_time_match(text)
    if match is None:
        return None
    return match.group("t")


def _normalize_time_token(token: str) -> str | None:
    """Turn 1250pm / 12:50pm / 9am into something dateparser understands."""
    raw = token.strip().lower().replace(".", "")
    m = re.match(r"^(\d{1,2}):(\d{2})\s*(am|pm)$", raw)
    if m:
        return f"{int(m.group(1))}:{m.group(2)}{m.group(3)}"
    m = re.match(r"^(\d{1,2}):(\d{2})$", raw)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour}:{minute:02d}"
        return None
    m = re.match(r"^(\d{3,4})\s*(am|pm)$", raw)
    if m:
        digits = m.group(1)
        ampm = m.group(2)
        if len(digits) == 3:
            hour, minute = int(digits[0]), int(digits[1:])
        else:
            hour, minute = int(digits[:2]), int(digits[2:])
        if hour < 1 or hour > 12 or minute < 0 or minute > 59:
            return None
        return f"{hour}:{minute:02d}{ampm}"
    m = re.match(r"^(\d{1,2})\s*(am|pm)$", raw)
    if m:
        return f"{int(m.group(1))}{m.group(2)}"
    return None


def _explicit_calendar_span(text: str) -> str | None:
    match = _CALENDAR_DATE.search(text)
    if not match:
        return None
    return match.group(0)


def _parse_explicit_calendar(
    text: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> datetime | None:
    """Parse a written calendar date, with the clock token if one is present."""
    span = _explicit_calendar_span(text)
    if not span:
        return None
    settings = _dateparser_settings(tz_name, now_utc)
    token = _find_time_token(text)
    normalized = _normalize_time_token(token) if token else None
    phrases = [span]
    if normalized:
        phrases = [f"{span} {normalized}", f"{normalized} on {span}", span]
    for phrase in phrases:
        dt = dateparser.parse(phrase, settings=settings)
        if dt is not None:
            return dt
    return None


def _explicit_day_anchor(text: str) -> str | None:
    match = _DAY_ANCHOR.search(text)
    if not match:
        return None
    word = match.group(1).lower()
    # "tonight" is today. dateparser otherwise reads it as the current minute.
    if word == "tonight":
        return "today"
    return word


def _day_anchor_in_text(text: str) -> str:
    return _explicit_day_anchor(text) or "today"


_CLOCK_FILLER = re.compile(r"\b(?:at|on|by|around|the|a|an)\b", re.I)
_DATE_WORD = re.compile(
    r"\b(?:today|tomorrow|tonight|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\b",
    re.I,
)


def _fragment_is_real_date(fragment: str) -> bool:
    """Ignore dateparser hits on ordinary words such as 'are' or 'do'."""
    if re.search(r"\d", fragment):
        return True
    return _DATE_WORD.search(fragment) is not None


def _fragment_is_only_a_weekday(fragment: str) -> bool:
    """True when the hit is a weekday phrase with no clock and no calendar date."""
    words = [word.strip(".,:;").lower() for word in fragment.split() if word.strip(".,:;")]
    if not words or _explicit_calendar_span(fragment):
        return False
    fillers = {"at", "on", "by", "the", "a", "an", "this", "next", "coming", "around"}
    saw_day = False
    for word in words:
        if word in WEEKDAY_MAP:
            saw_day = True
            continue
        if word in fillers:
            continue
        return False
    return saw_day


def _schedule_words_only(fragment: str) -> str | None:
    """Return text to keep when a date hit also swallowed task words.

    None means the whole fragment is schedule text and should be removed.
    """
    kept: list[str] = []
    for word in fragment.split():
        core = word.strip(".,:;").lower()
        if not core:
            continue
        if _DATE_WORD.fullmatch(core) or _CLOCK_FILLER.fullmatch(core):
            continue
        if re.search(r"\d", core) or _normalize_time_token(word):
            continue
        kept.append(word)
    if not kept:
        return None
    return " ".join(kept)


def _fragment_is_clock_only(fragment: str, token: str) -> bool:
    """True when search_dates latched onto the clock token and nothing else."""
    rest = re.sub(re.escape(token), " ", fragment, count=1, flags=re.I)
    rest = _CLOCK_FILLER.sub(" ", rest)
    return rest.strip(" .,:;-") == ""


def _matches_are_clock_only(matches: list[tuple[str, datetime]], token: str) -> bool:
    if not matches:
        return True
    return all(_fragment_is_clock_only(fragment, token) for fragment, _ in matches)


def _parse_time_with_anchor(
    time_token: str,
    text: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> datetime | None:
    settings = _dateparser_settings(tz_name, now_utc)
    normalized = _normalize_time_token(time_token)
    if not normalized:
        return None
    day = _day_anchor_in_text(text)
    for phrase in (f"{day} at {normalized}", f"at {normalized} {day}", normalized):
        dt = dateparser.parse(phrase, settings=settings)
        if dt is not None:
            return dt
    return None


def _utc_minute(dt: datetime, tz_name: str) -> datetime:
    return to_utc(dt, tz_name).replace(second=0, microsecond=0)


def _local_calendar_date(dt: datetime, tz_name: str) -> date:
    tz = ZoneInfo(tz_name)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz).date()


def _should_use_calendar_match_over_token(
    matches: list[tuple[str, datetime]],
    anchored: datetime,
    working: str,
    tz_name: str,
    now_utc: datetime,
) -> bool:
    """Keep a full calendar date from search_dates instead of today+time from the token."""
    if len(matches) != 1:
        # Several hits are a split calendar date ("27 sept" + "10am"). A weekday
        # mentioned in the task ("the monday meeting at 10am") is not one.
        return any(_explicit_calendar_span(fragment) for fragment, _ in matches)
    frag, match_dt = matches[0]
    token = _find_time_token(working)
    if not token:
        return False
    compact = token.replace(" ", "").lower()
    frag_norm = frag.replace(" ", "").lower()
    if compact not in frag_norm:
        return False
    now_cmp = _utc_minute(now_utc, "UTC")
    match_utc = _utc_minute(match_dt, tz_name)
    if match_utc <= now_cmp:
        return False
    if _local_calendar_date(anchored, tz_name) == _local_calendar_date(match_dt, tz_name):
        return False
    local_match = match_dt.astimezone(ZoneInfo(tz_name))
    if (
        local_match.hour == 0
        and local_match.minute == 0
        and (anchored.hour != 0 or anchored.minute != 0)
    ):
        # e.g. "10am on 27 sept" -> 10 Sep 2027 00:00 from search_dates.
        return False
    return True


def _search_dates_filtered(text: str, settings: dict[str, Any]) -> list[tuple[str, datetime]]:
    noise = {"me", "at", "on", "by", "to", "the", "a", "an"}
    matches = search_dates(_text_for_date_search(text), settings=settings) or []
    return [
        (fragment, dt)
        for fragment, dt in matches
        if fragment.lower() not in noise
        and len(fragment.strip()) >= 3
        and _NOW_FRAGMENT.match(fragment.strip()) is None
    ]


def _parse_anchor_datetime(text: str, tz_name: str, now_utc: datetime | None = None) -> datetime:
    settings = _dateparser_settings(tz_name, now_utc)
    working = strip_schedule_duration_phrases(_strip_reminder_prefix(text))
    calendar = _parse_explicit_calendar(working, tz_name, now_utc)
    if calendar is not None:
        return to_utc(calendar, tz_name)
    # A named weekday owns the day. The clock token below would otherwise use
    # today whenever that clock is still ahead ("this sat 10am" on Thursday).
    named = _parse_named_weekday(working, tz_name, now_utc)
    if named is not None:
        return to_utc(named, tz_name)
    matches = _search_dates_filtered(working, settings)
    token = _find_time_token(working)
    if token and _normalize_time_token(token):
        anchored = _parse_time_with_anchor(token, working, tz_name, now_utc)
        if anchored is not None:
            now = now_utc or datetime.now(ZoneInfo("UTC"))
            anchored_utc = _utc_minute(anchored, tz_name)
            now_cmp = _utc_minute(now, "UTC")
            use_calendar = _should_use_calendar_match_over_token(
                matches, anchored, working, tz_name, now
            )
            if anchored_utc > now_cmp and not use_calendar:
                return to_utc(anchored, tz_name)
            # "at 1am" with no calendar date: search_dates reads "1" as January
            # and midnight. Keep the clock time instead (next day if today passed).
            if (
                anchored_utc <= now_cmp
                and not use_calendar
                and _explicit_day_anchor(working) is None
                and _explicit_calendar_span(working) is None
                and _matches_are_clock_only(matches, token)
            ):
                return to_utc(anchored + timedelta(days=1), tz_name)
            if (
                anchored_utc <= now_cmp
                and not use_calendar
                and _explicit_day_anchor(working) == "today"
            ):
                # search_dates reads "today 10am" as the current minute once
                # 10am has passed. Keep the clock the user typed.
                return to_utc(anchored, tz_name)

    if not matches:
        raise ParseError("Could not find a date or time. Try something like 'tomorrow at 5pm'.")

    if len(matches) == 1:
        _, dt = matches[0]
    else:
        combined = " ".join(fragment for fragment, _ in matches)
        dt = dateparser.parse(combined, settings=settings)
        if dt is None:
            dt = matches[-1][1]
        unique = {m[1].replace(second=0, microsecond=0) for m in matches}
        if len(unique) > 1 and dateparser.parse(combined, settings=settings) is None:
            raise ParseError(
                "Multiple possible times found. Please use one clear date/time expression."
            )
    return to_utc(dt, tz_name)


def _clean_message(
    text: str,
    tz_name: str,
    recurrence_phrase: str | None,
    now_utc: datetime | None = None,
) -> str:
    settings = _dateparser_settings(tz_name, now_utc)
    working = strip_schedule_duration_phrases(text)
    try:
        extracted = extract_schedule(working, tz_name, now_utc)
        working = blank_spans(working, extracted.spans)
    except ScheduleClarify:
        pass
    interval = interval_days_from_text(working)
    if interval is not None:
        working = _strip_phrase(working, interval[1])
    if recurrence_phrase:
        working = _strip_phrase(working, recurrence_phrase)
    working = _strip_schedule_weekday(working)
    working = _CALENDAR_DATE_PHRASE.sub(" ", working)
    matches = _search_dates_filtered(working, settings)
    for fragment, _ in reversed(matches):
        if not _fragment_is_real_date(fragment):
            continue
        # "the monday meeting" names a topic. Leave that weekday in the message
        # unless it is the day the reminder fires on.
        if _fragment_is_only_a_weekday(fragment) and _schedule_weekday_match(working) is None:
            continue
        kept = _schedule_words_only(fragment)
        working = working.replace(fragment, f" {kept} " if kept else " ")
    token = _find_time_token(working)
    if token:
        working = working.replace(token, " ")
    working = re.sub(r"\b(today|tomorrow)\b", " ", working, flags=re.I)
    working = re.sub(r"(?:^|\s)[\-–—]+(?=\s|$)", " ", working)
    working = re.sub(r"^\s*(?:at|on|by)\b", " ", working, flags=re.I)
    working = re.sub(r"\b(?:at|on|by)\s*$", "", working, flags=re.I)
    working = re.sub(r"^[\s\-–—:,]+|[\s\-–—:,]+$", "", working)
    working = re.sub(r"\s+", " ", working).strip()
    working = re.sub(
        r"^(remind me to|remind me|reminder to|reminder)\s+",
        "",
        working,
        flags=re.I,
    ).strip()
    working = re.sub(r"^to\s+", "", working, flags=re.I).strip()
    return working or "Reminder"


def _until_utc(until_on: date, tz_name: str) -> datetime:
    local = datetime(
        until_on.year,
        until_on.month,
        until_on.day,
        23,
        59,
        tzinfo=ZoneInfo(tz_name),
    )
    return local.astimezone(ZoneInfo("UTC"))


def _first_structured_fire(
    text: str,
    extracted: ExtractedSchedule,
    tz_name: str,
    now_utc: datetime,
) -> datetime:
    token = _find_time_token(text)
    if not token or not _normalize_time_token(token):
        raise ParseError("Could not find a date or time. Try something like 'tomorrow at 5pm'.")
    tz = ZoneInfo(tz_name)
    local_now = now_utc.astimezone(tz)
    start = extracted.start_on or local_now.date()
    if extracted.start_on is not None and extracted.start_on < local_now.date():
        probe = _clock_on_date(extracted.start_on, token, tz_name)
        if probe is not None:
            raise ParseError(
                f"That time is in the past ({format_local(to_utc(probe, tz_name), tz_name)}; "
                f"now is {format_local(now_utc, tz_name)} in {tz_name}). "
                "Please choose a future date and time."
            )
    weekdays = extracted.weekdays
    day = start
    for _ in range(400):
        if weekdays and day.weekday() not in weekdays:
            day += timedelta(days=1)
            continue
        local = _clock_on_date(day, token, tz_name)
        if local is None:
            break
        if _utc_minute(local, tz_name) > _utc_minute(now_utc, "UTC"):
            return to_utc(local, tz_name)
        if extracted.start_on is not None and day == extracted.start_on and not weekdays:
            raise ParseError(
                f"That time is in the past ({format_local(to_utc(local, tz_name), tz_name)}; "
                f"now is {format_local(now_utc, tz_name)} in {tz_name}). "
                "Please choose a future date and time."
            )
        day += timedelta(days=1)
    raise ParseError("Could not find a future time for that schedule.")


def parse_reminder_text(text: str, tz_name: str, now_utc: datetime | None = None) -> ParsedReminder:
    """Parse free-text reminder input into message, UTC fire time, and recurrence."""
    now_utc = now_utc or datetime.now(ZoneInfo("UTC"))
    text = normalize_reminder_text(text)
    extracted = _extract_or_clarify(text, tz_name, now_utc)
    recurrence, phrase, remainder, interval_days = _detect_recurrence(text, tz_name, now_utc)
    if extracted.recurrence != RecurrenceKind.NONE:
        recurrence = extracted.recurrence
        phrase = extracted.phrase
        remainder = blank_spans(text, extracted.spans)
        interval_days = extracted.interval_days
    anchor_text = remainder if (phrase or extracted.spans) else text
    use_structured = bool(extracted.weekdays or extracted.start_on)
    if use_structured:
        fire_at = _first_structured_fire(text, extracted, tz_name, now_utc)
    else:
        # "every saturday at 10am" strips the day before the clock is read, which
        # would fire today. Put the weekday back so the first fire is that day.
        if (
            phrase
            and _explicit_day_anchor(anchor_text) is None
            and _explicit_calendar_span(anchor_text) is None
        ):
            named_weekday = _extract_weekday(phrase)
            if named_weekday is not None and _schedule_weekday_match(anchor_text) is None:
                anchor_text = f"{_weekday_name(named_weekday)} {anchor_text}"
        try:
            fire_at = _parse_anchor_datetime(anchor_text, tz_name, now_utc)
        except ParseError:
            raise
    fire_at = fire_at.replace(second=0, microsecond=0)
    now_cmp = now_utc.replace(second=0, microsecond=0)
    if fire_at <= now_cmp:
        raise ParseError(
            f"That time is in the past ({format_local(fire_at, tz_name)}; "
            f"now is {format_local(now_utc, tz_name)} in {tz_name}). "
            "Please choose a future date and time."
        )

    message = _clean_message(text, tz_name, phrase, now_utc)
    rule = _rule_for_fire(
        fire_at,
        recurrence,
        phrase,
        interval_days,
        tz_name,
        extracted=extracted,
    )
    if extracted.until_on is not None:
        if recurrence == RecurrenceKind.NONE:
            raise ClarifyError("Until needs a repeating reminder, such as 'every monday at 9pm until 1 March 2027'.")
        ends_at = _until_utc(extracted.until_on, tz_name)
        if ends_at <= fire_at:
            raise ParseError("The end date must be after the first reminder.")
        if rule is None:
            rule = {}
        rule["ends_at"] = ends_at.isoformat()
    return ParsedReminder(
        message=message,
        fire_at_utc=fire_at,
        recurrence=recurrence,
        recurrence_rule=rule,
    )


def recurrence_rule_to_json(rule: dict[str, Any] | None) -> str | None:
    if rule is None:
        return None
    return json.dumps(rule)


_MAX_TIME_SLOTS = 8
_WEEKDAY_NAME = re.compile(
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)
_NEXT_WEEKDAY = re.compile(
    r"\bnext\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)
_FOR_TIMES = re.compile(r"\bfor\s+\d+\s+times\b", re.I)


def _clock_tokens(text: str) -> list[str]:
    return [
        match.group("t")
        for match in _TIME_TOKEN.finditer(text)
        if _normalize_time_token(match.group("t"))
    ]


def _slot_has_day(text: str) -> bool:
    return _explicit_day_phrase(text) is not None


def _explicit_day_phrase(text: str) -> str | None:
    """Return the day words on a slot, if it names one."""
    match = _NEXT_WEEKDAY.search(text)
    if match:
        return match.group(0)
    span = _explicit_calendar_span(text)
    if span:
        return span
    match = _DAY_ANCHOR.search(text)
    if match:
        word = match.group(1).lower()
        return "today" if word == "tonight" else word
    match = _WEEKDAY_NAME.search(text)
    if match:
        return match.group(0)
    return None


def _weekday_name(index: int) -> str:
    for name, idx in WEEKDAY_MAP.items():
        if idx == index:
            return name
    raise ValueError(index)


def _filler_gap(gap: str) -> bool:
    cleaned = re.sub(r"[\s.,:;\-–—]+", " ", gap).strip()
    if not cleaned:
        return True
    return all(word in {"at", "on", "by", "around", "the"} for word in cleaned.lower().split())


def _spans_touch(text: str, left: re.Match[str], right: re.Match[str]) -> bool:
    if left.end() <= right.start():
        gap = text[left.end() : right.start()]
    elif right.end() <= left.start():
        gap = text[right.end() : left.start()]
    else:
        return True
    return _filler_gap(gap)


def _schedule_weekday_match(text: str) -> re.Match[str] | None:
    """Weekday that names the fire day, not a weekday mentioned in the task."""
    matches = list(_RELATIVE_WEEKDAY.finditer(text))
    if not matches:
        return None
    time_match = _best_time_match(text)
    explicit = [match for match in matches if match.group("prep")]
    pool = explicit or matches
    if not explicit:
        if time_match is None:
            return None
        pool = [match for match in matches if _spans_touch(text, match, time_match)]
        if not pool:
            return None
    if time_match is None or len(pool) == 1:
        return pool[0]

    def distance(match: re.Match[str]) -> int:
        if match.end() <= time_match.start():
            return time_match.start() - match.end()
        if time_match.end() <= match.start():
            return match.start() - time_match.end()
        return 0

    return min(pool, key=distance)


def _clock_on_date(day: date, token: str, tz_name: str) -> datetime | None:
    normalized = _normalize_time_token(token)
    if not normalized:
        return None
    match = re.match(r"^(\d{1,2})(?::(\d{2}))?(am|pm)?$", normalized)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    ampm = match.group(3)
    if minute > 59:
        return None
    if ampm:
        if hour < 1 or hour > 12:
            return None
        if ampm == "am":
            hour = 0 if hour == 12 else hour
        elif hour != 12:
            hour += 12
    elif hour > 23:
        return None
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo(tz_name))


def _parse_named_weekday(
    text: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> datetime | None:
    """Place a clock on this/next/bare weekday. None when the day is not the schedule."""
    if _explicit_day_anchor(text) is not None:
        return None
    day_match = _schedule_weekday_match(text)
    time_match = _best_time_match(text)
    if day_match is None or time_match is None:
        return None
    weekday = WEEKDAY_MAP[day_match.group("day").lower()]
    prep = (day_match.group("prep") or "").lower()
    now = now_utc or datetime.now(ZoneInfo("UTC"))
    today = now.astimezone(ZoneInfo(tz_name)).date()
    if prep == "next":
        day = _weekday_in_following_week(today, weekday)
    else:
        day = today + timedelta(days=(weekday - today.weekday()) % 7)
    local = _clock_on_date(day, time_match.group("t"), tz_name)
    if local is None:
        return None
    if prep != "next" and _utc_minute(local, tz_name) <= _utc_minute(now, "UTC"):
        local = _clock_on_date(day + timedelta(days=7), time_match.group("t"), tz_name)
    return local


def _strip_schedule_weekday(text: str) -> str:
    if _explicit_day_anchor(text) is not None or _best_time_match(text) is None:
        return text
    match = _schedule_weekday_match(text)
    if match is None:
        return text
    return f"{text[: match.start()]} {text[match.end() :]}"


def _weekday_in_following_week(today: date, weekday: int) -> date:
    """Weekday in the week after the one that contains ``today`` (Monday-start)."""
    days_until_next_monday = 7 - today.weekday()
    next_monday = today + timedelta(days=days_until_next_monday)
    return next_monday + timedelta(days=weekday)


def _slot_time_phrase(slot: str, tz_name: str, now_utc: datetime) -> str:
    """Turn one comma slot into a single date phrase the fast parser accepts."""
    working = strip_schedule_duration_phrases(slot)
    recurrence, phrase, remainder, _interval = _detect_recurrence(working, tz_name, now_utc)
    if recurrence != RecurrenceKind.NONE and phrase:
        working = remainder
    next_day = _NEXT_WEEKDAY.search(working)
    if next_day:
        weekday = WEEKDAY_MAP[next_day.group(1).lower()]
        local_today = now_utc.astimezone(ZoneInfo(tz_name)).date()
        day = _weekday_in_following_week(local_today, weekday)
        working = _NEXT_WEEKDAY.sub(day.isoformat(), working, count=1)
        return working
    if not _slot_has_day(working):
        return f"today {working}"
    return working


def _message_fragment(slot: str, recurrence_phrase: str | None) -> str:
    """Task words left in one comma part after its clock time and day are removed."""
    working = strip_schedule_duration_phrases(slot)
    try:
        extracted = extract_schedule(working, "UTC")
        working = blank_spans(working, extracted.spans)
    except ScheduleClarify:
        pass
    interval = interval_days_from_text(working)
    if interval is not None:
        working = _strip_phrase(working, interval[1])
    if recurrence_phrase:
        working = _strip_phrase(working, recurrence_phrase)
    working = _FOR_TIMES.sub(" ", working)
    working = _NEXT_WEEKDAY.sub(" ", working)
    working = re.sub(
        r"\b(?:this|coming)\s+(?=(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b)",
        " ",
        working,
        flags=re.I,
    )
    working = _CALENDAR_DATE_PHRASE.sub(" ", working)
    working = _TIME_TOKEN.sub(" ", working)
    working = re.sub(r"\b(?:today|tomorrow|tonight)\b", " ", working, flags=re.I)
    working = _WEEKDAY_NAME.sub(" ", working)
    working = re.sub(r"\b(?:at|on|by)\b", " ", working, flags=re.I)
    working = re.sub(r"\s+", " ", working).strip(" ,.-")
    return working


def _clock_phrase(slot: str, carried_day: str | None, tz_name: str, now_utc: datetime) -> tuple[str, str]:
    """Return a day-and-time phrase, and the day later bare times should keep."""
    working = strip_schedule_duration_phrases(slot)
    _recurrence, phrase, remainder, _interval = _detect_recurrence(working, tz_name, now_utc)
    if phrase:
        working = remainder
    day = _explicit_day_phrase(working) or carried_day or "today"
    token = _find_time_token(working)
    normalized = _normalize_time_token(token or "")
    if not normalized:
        raise ParseError(f"Could not use '{slot}'.")
    return _slot_time_phrase(f"{day} {normalized}", tz_name, now_utc), day


def _rule_for_fire(
    fire_at: datetime,
    recurrence: RecurrenceKind,
    phrase: str | None,
    interval_days: int | None,
    tz_name: str,
    extracted: ExtractedSchedule | None = None,
) -> dict[str, Any] | None:
    if recurrence == RecurrenceKind.NONE:
        return None
    local = fire_at.astimezone(ZoneInfo(tz_name))
    weekdays = list(extracted.weekdays) if extracted and extracted.weekdays else []
    weekday = weekdays[0] if len(weekdays) == 1 else _extract_weekday(phrase or "")
    if not weekdays and recurrence in {RecurrenceKind.WEEKLY, RecurrenceKind.FORTNIGHTLY}:
        weekdays = [weekday if weekday is not None else local.weekday()]
        weekday = weekdays[0]
    rule: dict[str, Any] = {
        "kind": recurrence.value,
        "anchor_utc": fire_at.isoformat(),
        "weekday": weekday,
        "weekdays": weekdays or None,
        "month": local.month,
        "day": local.day,
        "hour": local.hour,
        "minute": local.minute,
        "timezone": tz_name,
    }
    if interval_days is not None:
        rule["interval_days"] = interval_days
    interval_weeks = extracted.interval_weeks if extracted else None
    if interval_weeks is None and recurrence == RecurrenceKind.FORTNIGHTLY:
        interval_weeks = 2
    if interval_weeks is None and recurrence == RecurrenceKind.WEEKLY:
        interval_weeks = 1
    if interval_weeks is not None:
        rule["interval_weeks"] = interval_weeks
    if extracted and extracted.start_on is not None:
        rule["start_on"] = extracted.start_on.isoformat()
    return rule


def _slot_hour_minute(token: str, tz_name: str) -> tuple[int, int]:
    local = _clock_on_date(date(2027, 1, 1), token, tz_name)
    if local is None:
        raise ParseError(f"Could not use '{token}'.")
    return local.hour, local.minute


def _first_fire_for_slot(
    slot: WeekdaySlot,
    extracted: ExtractedSchedule,
    tz_name: str,
    now_utc: datetime,
) -> datetime:
    local_now = now_utc.astimezone(ZoneInfo(tz_name))
    start = extracted.start_on or local_now.date()
    day = start
    for _ in range(400):
        if day.weekday() != slot.weekday:
            day += timedelta(days=1)
            continue
        local = _clock_on_date(day, slot.time_token, tz_name)
        if local is None:
            break
        if _utc_minute(local, tz_name) > _utc_minute(now_utc, "UTC"):
            if extracted.interval_weeks and extracted.interval_weeks > 1 and extracted.start_on:
                # Keep the first fire on the start week when a start date was named.
                pass
            return to_utc(local, tz_name)
        day += timedelta(days=1)
    raise ParseError("Could not find a future time for that schedule.")


def parse_weekday_slot_reminders(
    text: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> list[ParsedReminder] | None:
    """Split per-day clocks into one reminder per slot. None when this is not that shape."""
    now_utc = now_utc or datetime.now(ZoneInfo("UTC"))
    text = normalize_reminder_text(text)
    if len(extract_weekday_slots(text)) < 2:
        return None
    extracted = _extract_or_clarify(text, tz_name, now_utc)
    if len(extracted.slots) < 2:
        return None
    if extracted.recurrence == RecurrenceKind.NONE:
        extracted.recurrence = RecurrenceKind.WEEKLY
        extracted.interval_weeks = 1
    message = _clean_message(text, tz_name, extracted.phrase, now_utc)
    series_slots = []
    parsed: list[ParsedReminder] = []
    for slot in extracted.slots:
        hour, minute = _slot_hour_minute(slot.time_token, tz_name)
        series_slots.append({"weekday": slot.weekday, "hour": hour, "minute": minute})
    for slot in extracted.slots:
        fire_at = _first_fire_for_slot(slot, extracted, tz_name, now_utc).replace(
            second=0, microsecond=0
        )
        slot_extracted = ExtractedSchedule(
            recurrence=extracted.recurrence,
            weekdays=(slot.weekday,),
            interval_weeks=extracted.interval_weeks,
            interval_days=extracted.interval_days,
            start_on=extracted.start_on,
            until_on=extracted.until_on,
            phrase=extracted.phrase,
        )
        rule = _rule_for_fire(
            fire_at,
            extracted.recurrence,
            extracted.phrase,
            extracted.interval_days,
            tz_name,
            extracted=slot_extracted,
        )
        if rule is None:
            raise ParseError("Could not store that repeating slot.")
        rule["series_slots"] = series_slots
        if extracted.until_on is not None:
            ends_at = _until_utc(extracted.until_on, tz_name)
            if ends_at <= fire_at:
                raise ParseError("The end date must be after the first reminder.")
            rule["ends_at"] = ends_at.isoformat()
        parsed.append(
            ParsedReminder(
                message=message,
                fire_at_utc=fire_at,
                recurrence=extracted.recurrence,
                recurrence_rule=rule,
            )
        )
    if len(parsed) > _MAX_TIME_SLOTS:
        raise ParseError("Use at most 8 times in one message.")
    return parsed


def parse_multi_time_reminders(
    text: str,
    tz_name: str,
    now_utc: datetime | None = None,
) -> list[ParsedReminder] | None:
    """Parse a comma-separated list of times into one reminder per slot.

    Returns None when the text is not a multi-time list (no comma, or fewer
    than two clock times), so the caller can use the single-reminder parser.
    Commas inside the task stay in the message. A bare time keeps the day
    named by the previous time, and otherwise means today.
    """
    now_utc = now_utc or datetime.now(ZoneInfo("UTC"))
    slotted = parse_weekday_slot_reminders(text, tz_name, now_utc)
    if slotted is not None:
        return slotted
    text = normalize_reminder_text(text)
    if "," not in text or len(_clock_tokens(text)) < 2:
        return None

    slots = [part.strip() for part in text.split(",")]
    if any(not slot for slot in slots):
        raise ParseError("One of the comma-separated times is empty.")

    extracted = _extract_or_clarify(text, tz_name, now_utc)
    recurrence, phrase, _remainder, interval_days = _detect_recurrence(text, tz_name, now_utc)
    if extracted.recurrence != RecurrenceKind.NONE:
        recurrence = extracted.recurrence
        phrase = extracted.phrase
        interval_days = extracted.interval_days
    message_bits: list[str] = []
    time_slots: list[tuple[str, str]] = []
    carried_day: str | None = None
    for slot in slots:
        count = len(_clock_tokens(slot))
        if count > 1:
            raise ParseError(f"Each part needs one time: '{slot}'.")
        fragment = _message_fragment(slot, phrase)
        if fragment:
            message_bits.append(fragment)
        if count == 0:
            continue
        phrase_for_slot, carried_day = _clock_phrase(slot, carried_day, tz_name, now_utc)
        time_slots.append((slot, phrase_for_slot))

    if len(time_slots) < 2:
        return None
    if len(time_slots) > _MAX_TIME_SLOTS:
        raise ParseError("Use at most 8 times in one message.")

    message = ", ".join(message_bits)
    message = re.sub(
        r"^(remind me to|remind me|reminder to|reminder)\s+",
        "",
        message,
        flags=re.I,
    ).strip()
    message = re.sub(r"^to\s+", "", message, flags=re.I).strip() or "Reminder"

    parsed: list[ParsedReminder] = []
    seen: set[datetime] = set()
    for slot, phrase_for_slot in time_slots:
        try:
            if extracted.weekdays or extracted.start_on:
                fire_at = _first_structured_fire(slot, extracted, tz_name, now_utc)
            else:
                slot_parsed = parse_reminder_text(phrase_for_slot, tz_name, now_utc=now_utc)
                fire_at = slot_parsed.fire_at_utc
        except ParseError as exc:
            raise ParseError(f"Could not use '{slot}': {exc}") from exc
        if fire_at in seen:
            continue
        seen.add(fire_at)
        rule = _rule_for_fire(
            fire_at,
            recurrence,
            phrase,
            interval_days,
            tz_name,
            extracted=extracted,
        )
        if extracted.until_on is not None and rule is not None:
            ends_at = _until_utc(extracted.until_on, tz_name)
            if ends_at <= fire_at:
                raise ParseError("The end date must be after the first reminder.")
            rule["ends_at"] = ends_at.isoformat()
        parsed.append(
            ParsedReminder(
                message=message,
                fire_at_utc=fire_at,
                recurrence=recurrence,
                recurrence_rule=rule,
            )
        )
    return parsed
