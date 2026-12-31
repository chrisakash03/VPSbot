from __future__ import annotations

import time
from collections import defaultdict, deque


class AuthLockout:
    """Back off a source address after repeated failed API authentication."""

    def __init__(self, fail_limit: int, lockout_seconds: float) -> None:
        self.fail_limit = max(1, fail_limit)
        self.lockout_seconds = max(1.0, float(lockout_seconds))
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}

    def is_locked(self, source: str) -> bool:
        until = self._locked_until.get(source)
        if until is None:
            return False
        if time.monotonic() >= until:
            self._locked_until.pop(source, None)
            self._failures.pop(source, None)
            return False
        return True

    def record_failure(self, source: str) -> bool:
        """Record a failed auth. Return True when this source is now locked out."""
        now = time.monotonic()
        window = self._failures[source]
        cutoff = now - self.lockout_seconds
        while window and window[0] <= cutoff:
            window.popleft()
        window.append(now)
        if len(window) >= self.fail_limit:
            self._locked_until[source] = now + self.lockout_seconds
            return True
        return False

    def record_success(self, source: str) -> None:
        self._failures.pop(source, None)
        self._locked_until.pop(source, None)
