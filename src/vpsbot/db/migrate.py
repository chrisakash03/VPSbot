from __future__ import annotations

import json

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection


def run_sqlite_migrations(connection: Connection) -> None:
    inspector = inspect(connection)
    if inspector.has_table("reminders"):
        cols = {c["name"] for c in inspector.get_columns("reminders")}
        if "notify_chat_id" not in cols:
            connection.execute(
                text("ALTER TABLE reminders ADD COLUMN notify_chat_id BIGINT")
            )
            connection.execute(
                text("UPDATE reminders SET notify_chat_id = chat_id WHERE notify_chat_id IS NULL")
            )
        if "timezone" not in cols:
            connection.execute(text("ALTER TABLE reminders ADD COLUMN timezone VARCHAR(64)"))
        _upgrade_recurrence_rules(connection)
        if "created_via_api" not in cols:
            connection.execute(
                text(
                    "ALTER TABLE reminders ADD COLUMN created_via_api BOOLEAN "
                    "DEFAULT 0 NOT NULL"
                )
            )
        if "notify_thread_id" not in cols:
            connection.execute(
                text("ALTER TABLE reminders ADD COLUMN notify_thread_id INTEGER")
            )

    if inspector.has_table("pending_reminders"):
        cols = {c["name"] for c in inspector.get_columns("pending_reminders")}
        if "notify_chat_id" not in cols:
            connection.execute(
                text("ALTER TABLE pending_reminders ADD COLUMN notify_chat_id BIGINT")
            )
            connection.execute(
                text(
                    "UPDATE pending_reminders SET notify_chat_id = chat_id "
                    "WHERE notify_chat_id IS NULL"
                )
            )

    if inspector.has_table("rss_queue"):
        cols = {c["name"] for c in inspector.get_columns("rss_queue")}
        if "summary" not in cols:
            connection.execute(text("ALTER TABLE rss_queue ADD COLUMN summary TEXT"))
        if "excerpt" not in cols:
            connection.execute(text("ALTER TABLE rss_queue ADD COLUMN excerpt TEXT"))
        if "excerpt_status" not in cols:
            connection.execute(
                text(
                    "ALTER TABLE rss_queue ADD COLUMN excerpt_status VARCHAR(16) "
                    "DEFAULT 'pending'"
                )
            )


def _upgrade_recurrence_rules(connection: Connection) -> None:
    """Fill weekdays and interval_weeks on stored rules. Safe to run more than once."""
    rows = connection.execute(
        text(
            "SELECT id, recurrence, recurrence_rule FROM reminders "
            "WHERE recurrence_rule IS NOT NULL AND recurrence != 'none'"
        )
    ).fetchall()
    for reminder_id, kind, raw in rows:
        try:
            rule = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(rule, dict):
            continue
        changed = False
        if not rule.get("weekdays"):
            weekday = rule.get("weekday")
            if weekday is not None:
                rule["weekdays"] = [int(weekday)]
                changed = True
        if kind in {"weekly", "fortnightly"} and rule.get("interval_weeks") is None:
            rule["interval_weeks"] = 2 if kind == "fortnightly" else 1
            changed = True
        if changed:
            connection.execute(
                text("UPDATE reminders SET recurrence_rule = :rule WHERE id = :id"),
                {"rule": json.dumps(rule), "id": reminder_id},
            )
