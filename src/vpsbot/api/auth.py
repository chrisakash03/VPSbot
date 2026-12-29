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


def extract_bearer_token(headers: Mapping[str, str]) -> str | None:
    raw = headers.get("Authorization") or headers.get("authorization")
    if not raw:
        return None
    scheme, _, remainder = raw.partition(" ")
    if scheme.lower() != "bearer" or not remainder.strip():
        return None
    return remainder.strip()


def query_contains_secret(query: Mapping[str, str], expected_key: str) -> bool:
    for name, value in query.items():
        if name.lower() in _QUERY_KEY_NAMES:
            return True
        if value and keys_match(value, expected_key):
            return True
    return False
