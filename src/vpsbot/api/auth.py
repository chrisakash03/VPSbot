from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping

_QUERY_KEY_NAMES = {
    "key",
    "api_key",
    "apikey",
    "token",
    "access_token",
    "authorization",
    "reminder_api_key",
}


def hash_secret(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def keys_match(provided: str, expected: str) -> bool:
    """Compare secrets in constant time, including when lengths differ."""
    return hmac.compare_digest(hash_secret(provided), hash_secret(expected))


def match_named_key(
    provided: str, named_keys: tuple[tuple[str, str], ...] | list[tuple[str, str]]
) -> str | None:
    """Return the matching key name, comparing every configured key."""
    matched: str | None = None
    provided_hash = hash_secret(provided)
    for name, expected in named_keys:
        if hmac.compare_digest(provided_hash, hash_secret(expected)):
            matched = name
    return matched


def extract_bearer_token(headers: Mapping[str, str]) -> str | None:
    raw = headers.get("Authorization") or headers.get("authorization")
    if not raw:
        return None
    scheme, _, remainder = raw.partition(" ")
    if scheme.lower() != "bearer" or not remainder.strip():
        return None
    return remainder.strip()


def query_contains_secret(
    query: Mapping[str, str],
    expected_keys: str | tuple[tuple[str, str], ...] | list[tuple[str, str]],
) -> bool:
    if isinstance(expected_keys, str):
        named_keys: tuple[tuple[str, str], ...] = (("default", expected_keys),)
    else:
        named_keys = tuple(expected_keys)
    for name, value in query.items():
        if name.lower() in _QUERY_KEY_NAMES:
            return True
        if value and match_named_key(value, named_keys) is not None:
            return True
    return False
