from __future__ import annotations

import re

FOR_DAYS_RE = re.compile(r"\bfor\s+(?:the\s+next\s+)?(\d+)\s+days?\b", re.I)
FOR_WEEKS_RE = re.compile(r"\bfor\s+(?:the\s+next\s+)?(\d+)\s+weeks?\b", re.I)
TIMES_RE = re.compile(r"\b(\d+)\s+times\b", re.I)
EVERY_N_DAYS_RE = re.compile(r"\bevery\s+(\d+)\s+days?\b", re.I)
EVERY_OTHER_DAY_RE = re.compile(r"\bevery\s+other\s+day\b", re.I)
_EXPLICIT_START_DATE_RE = re.compile(
    r"\b(?:today|tomorrow|tmr|tmrw|tmw|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\b",
    re.I,
)
_NUMERIC_DATE_RE = re.compile(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b")


_AMPM_TRAILING_PERIOD = re.compile(
    r"\b(\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?))\s*\.(?=\s|$)",
    re.I,
)
# dateparser does not treat these as "tomorrow", so "tmr at 1am" never anchors.
# tom+or+ow+ covers tomorrow, tomorow, tommorow, tommorrow, and tomorroww.
_TOMORROW_SLANG = re.compile(
    r"\b(?:tmr+w?|tmw|2mor+ow?|tomarrow|tomorro|tom+or+ow+)\b",
    re.I,
)
# Longer abbrevs first so "thurs" is not read as "thu".
_WEEKDAY_PLURAL = re.compile(
    r"\b(mondays|tuesdays|wednesdays|thursdays|fridays|saturdays|sundays)\b",
    re.I,
)
_WEEKDAY_ABBREV = re.compile(
    r"\b(thurs|thur|thu|tues|tue|mon|wed|fri|sat|sun)\b",
    re.I,
)
_WEEKDAY_ABBREV_MAP = {
    "mon": "monday",
    "tue": "tuesday",
    "tues": "tuesday",
    "wed": "wednesday",
    "thu": "thursday",
    "thur": "thursday",
    "thurs": "thursday",
    "fri": "friday",
    "sat": "saturday",
    "sun": "sunday",
}
_ABBREV_PREP = re.compile(
    r"\b(?:this|next|coming|on|by|every)\s+$"
    r"|(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)"
    r"\s*(?:,|/|&|and)\s*$",
    re.I,
)
_ABBREV_BEFORE_CLOCK = re.compile(
    r"^\s*(?:at|on|by|around)?\s*(?:"
    r"\d{1,2}:\d{2}(?:\s*(?:a\.?m\.?|p\.?m\.?))?"
    r"|(?:\d{1,2}(?:\.\d{2})?|\d{3,4})\s*(?:a\.?m\.?|p\.?m\.?)"
    r")\b",
    re.I,
)
_ABBREV_AFTER_CLOCK = re.compile(
    r"(?:"
    r"\d{1,2}:\d{2}(?:\s*(?:a\.?m\.?|p\.?m\.?))?"
    r"|(?:\d{1,2}(?:\.\d{2})?|\d{3,4})\s*(?:a\.?m\.?|p\.?m\.?)"
    r")\s*(?:at|on|by|around)?\s*$",
    re.I,
)


def _expand_weekday_abbreviations(text: str) -> str:
    """Expand sat/fri/… when it is the schedule day, not an ordinary word.

    "this sat 10am" is Saturday. "apply sun cream at 8am" is not Sunday.
    """

    def repl(match: re.Match[str]) -> str:
        word = match.group(1)
        if not _abbrev_is_schedule(text, match.start(), match.end()):
            return word
        return _WEEKDAY_ABBREV_MAP[word.lower()]

    return _WEEKDAY_ABBREV.sub(repl, text)


def _abbrev_is_schedule(text: str, start: int, end: int) -> bool:
    before, after = text[:start], text[end:]
    if _ABBREV_PREP.search(before):
        return True
    if _ABBREV_BEFORE_CLOCK.match(after):
        return True
    return _ABBREV_AFTER_CLOCK.search(before) is not None


def normalize_reminder_text(text: str) -> str:
    """Normalize common phrasing before fast parse or Jev."""
    text = re.sub(r"^(?:/r(?:@[\w]+)?\s+)+", "", text.strip(), flags=re.I)
    text = re.sub(r"\beveryday\b", "every day", text, flags=re.I)
    text = _TOMORROW_SLANG.sub("tomorrow", text)
    text = _WEEKDAY_PLURAL.sub(lambda match: match.group(1)[:-1], text)
    text = _expand_weekday_abbreviations(text)
    # "11pm. today" breaks dateparser; the period splits time from "today".
    return _AMPM_TRAILING_PERIOD.sub(r"\1", text)


def has_schedule_bound_phrase(text: str) -> bool:
    return bool(FOR_DAYS_RE.search(text) or FOR_WEEKS_RE.search(text) or TIMES_RE.search(text))


def interval_days_from_text(text: str) -> tuple[int, str] | None:
    """Return (N, matched phrase) for 'every N days' or 'every other day'."""
    match = EVERY_N_DAYS_RE.search(text)
    if match:
        n = int(match.group(1))
        if n >= 1:
            return n, match.group(0)
    match = EVERY_OTHER_DAY_RE.search(text)
    if match:
        return 2, match.group(0)
    return None


def has_explicit_start_date(text: str) -> bool:
    """True when the text names a day, not only a repeat interval or a clock time."""
    return bool(_EXPLICIT_START_DATE_RE.search(text) or _NUMERIC_DATE_RE.search(text))


def strip_schedule_duration_phrases(text: str) -> str:
    """Remove duration bounds so dateparser does not treat '3 days' as a date."""
    text = FOR_DAYS_RE.sub(" ", text)
    text = FOR_WEEKS_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()
