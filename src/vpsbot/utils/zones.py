from __future__ import annotations

import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class ZoneChoice:
    iana: str
    label: str
    aliases: tuple[str, ...]


# Curated clocks for /timezone. France is Europe/Paris (CET/CEST).
ZONE_CHOICES: tuple[ZoneChoice, ...] = (
    ZoneChoice("Europe/Paris", "France", ("paris", "fr", "france")),
    ZoneChoice("Europe/London", "UK", ("london", "uk", "gb")),
    ZoneChoice("Europe/Dublin", "Ireland", ("dublin", "ireland", "ie")),
    ZoneChoice("Europe/Lisbon", "Portugal", ("lisbon", "portugal", "pt")),
    ZoneChoice("Europe/Madrid", "Spain", ("madrid", "spain", "es")),
    ZoneChoice("Europe/Berlin", "Germany", ("berlin", "germany", "de")),
    ZoneChoice("Europe/Amsterdam", "Netherlands", ("amsterdam", "netherlands", "nl")),
    ZoneChoice("Europe/Brussels", "Belgium", ("brussels", "belgium", "be")),
    ZoneChoice("Europe/Zurich", "Switzerland", ("zurich", "switzerland", "ch")),
    ZoneChoice("Europe/Vienna", "Austria", ("vienna", "austria", "at")),
    ZoneChoice("Europe/Rome", "Italy", ("rome", "italy", "it")),
    ZoneChoice("Europe/Warsaw", "Poland", ("warsaw", "poland", "pl")),
    ZoneChoice("Europe/Stockholm", "Sweden", ("stockholm", "sweden", "se")),
    ZoneChoice("Europe/Helsinki", "Finland", ("helsinki", "finland", "fi")),
    ZoneChoice("Europe/Athens", "Greece", ("athens", "greece", "gr")),
    ZoneChoice("Asia/Singapore", "Singapore", ("singapore", "sg", "sgt")),
)

_BY_ALIAS: dict[str, str] = {}
_BY_IANA: dict[str, ZoneChoice] = {}
for _choice in ZONE_CHOICES:
    _BY_IANA[_choice.iana.lower()] = _choice
    for _alias in _choice.aliases:
        _BY_ALIAS[_alias] = _choice.iana

_SLASH_TOKEN = re.compile(r"(?:^|\s)/([A-Za-z][A-Za-z0-9_+-]*)(?=\s|$)")


class ZoneTokenError(ValueError):
    """A /token in reminder text is not /pm and not a known timezone alias."""


def zone_label(iana: str) -> str | None:
    choice = _BY_IANA.get(iana.lower())
    if choice is None:
        return None
    return choice.label


def zone_phrase(iana: str) -> str:
    """Human confirmation, e.g. 'Europe/Paris (France)'."""
    label = zone_label(iana)
    if label:
        return f"{iana} ({label})"
    return iana


def resolve_alias(token: str) -> str | None:
    """Map a short name such as 'paris' or 'sgt' to an IANA zone."""
    return _BY_ALIAS.get(token.strip().lower().lstrip("/"))


def resolve_zone_name(raw: str) -> str | None:
    """Resolve a picker alias or any valid IANA name. None when unknown."""
    text = raw.strip()
    if not text:
        return None
    alias = resolve_alias(text)
    if alias:
        return alias
    known = _BY_IANA.get(text.lower())
    if known:
        return known.iana
    try:
        ZoneInfo(text)
    except ZoneInfoNotFoundError:
        return None
    return text


def extract_zone_modifier(text: str) -> tuple[str, str | None]:
    """Remove one timezone slash token. /pm is left for delivery handling.

    Raises ZoneTokenError for an unknown slash token or two different zones.
    """
    found: list[re.Match[str]] = []
    zone: str | None = None
    for match in _SLASH_TOKEN.finditer(text):
        token = match.group(1)
        if token.lower() == "pm":
            continue
        iana = resolve_alias(token)
        if iana is None:
            raise ZoneTokenError(
                f"Unknown timezone /{token}. Try /paris, /sgt, or /timezone to set a default."
            )
        if zone is not None and zone != iana:
            raise ZoneTokenError("Use one timezone token, for example /paris or /sgt.")
        zone = iana
        found.append(match)
    if not found:
        return text.strip(), None
    cleaned = text
    for match in reversed(found):
        cleaned = f"{cleaned[: match.start()]} {cleaned[match.end() :]}"
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, zone
