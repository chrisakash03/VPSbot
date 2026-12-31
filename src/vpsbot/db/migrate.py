from __future__ import annotations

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
