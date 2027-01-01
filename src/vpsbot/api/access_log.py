from __future__ import annotations

import logging

from aiohttp.abc import AbstractAccessLogger

logger = logging.getLogger("vpsbot.api.access")


class RedactingAccessLogger(AbstractAccessLogger):
    """Log method, path, and status only. Never log query, headers, or bodies."""

    def log(self, request, response, time) -> None:  # noqa: A003
        self.logger.info(
            "Reminder API access %s %s %s",
            request.method,
            request.path,
            response.status,
        )
