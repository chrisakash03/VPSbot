# VPSbot

Telegram bot for natural-language reminders, recurring schedules, RSS monitoring, and a daily LLM-summarized news digest. Runs with **long polling** (no public URL required).

## Stack

- Python 3.12, [aiogram](https://docs.aiogram.dev/) 3.x
- APScheduler (`AsyncIOScheduler`) with SQLAlchemy job store
- SQLite via async SQLAlchemy (`aiosqlite`)
- `dateparser`, `feedparser`, OpenAI Python SDK (`gpt-5.6-luna`, low reasoning effort)
- Optional [TypeSafe Jev](https://docs.typesafe.ai/introduction) for complex reminder schedules

## Quick start (local)

1. Copy environment template and fill in values:

   ```bash
   cp .env.example .env
   ```

   Use a **separate test bot token** from [@BotFather](https://t.me/BotFather) for local development.

2. Run with Docker Compose (dev bind-mounts `src/` for live edits):

   ```bash
   docker compose up --build
   ```

3. In Telegram, talk to your bot:

   | Command | Description |
   |---------|-------------|
   | `/r <text>` | Create a reminder (natural language date/time). Add `/sgt` or `/paris` to use that clock for one reminder |
   | `/timezone` | Show or set your reminder timezone (France and other European zones, plus Singapore) |
   | `/list` | List your upcoming reminders |
   | `/cancel` | Pick a reminder to delete (inline buttons) |
   | `/addfeed <url>` | Add RSS feed (admin only) |
   | `/removefeed <url\|id>` | Remove feed (admin) |
   | `/listfeeds` | List feeds (admin) |
   | `/digest on` / `/digest off` | Enable daily digest in the configured group (admin) |
   | `/digestnow` | Run the digest pipeline now and send it here (admin) |
   | `/chatid` | Show this chat’s ID (admin; use for `DIGEST_GROUP_CHAT_ID` or `REMINDER_API_CHAT_ID`) |

Static feeds can also be listed in `feeds.yaml` (merged on startup).

### Groups

1. Add the bot to your group. Keep **privacy mode enabled** in [@BotFather](https://t.me/BotFather) (`/setprivacy`) unless you need the bot to read every message.
2. With privacy on, the bot receives **commands**, **@mentions**, and **replies** to its messages.
3. Set a reminder: `@YourBot remind me tomorrow at 9am` or `/r@YourBot …`
4. Add **`/pm`** in the text to receive the notification in **DM** (you must `/start` the bot in private first).
5. Reminders default to posting in the **group**; `/list` and `/cancel` are per user.
6. Set `DIGEST_GROUP_CHAT_ID` in `.env` (use `/chatid` in the target group). Admin runs `/digest on` **in that group only**.
7. RSS feed commands (`/addfeed`, etc.) work in **DM only**.

## Configuration

See `.env.example` for all variables:

- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_USER_ID`
- `OPENAI_API_KEY`
- `TIMEZONE` (IANA, e.g. `Asia/Singapore`) — default reminder clock and the daily digest clock. `/timezone` overrides reminders for your user; the digest stays on this value
- `DIGEST_TIME` (`HH:MM` local)
- `DIGEST_SEND_EMPTY` — if `true`, send a short message when no RSS items queued
- `RSS_POLL_INTERVAL_MINUTES`
- `DATABASE_PATH` — use `/data/bot.db` in Docker (named volume `bot_data`)
- `DIGEST_GROUP_CHAT_ID` — supergroup id for the single daily digest channel
- `REMINDER_API_CHAT_ID` — optional group chat for API-created reminders; empty keeps private-chat delivery. Same `/chatid` value as the digest group if you want both in one place
- `REMINDER_API_KEY` — leave empty (and leave `REMINDER_API_KEYS` empty) to keep the private reminder HTTP API off
- `REMINDER_API_KEYS` — optional extra named keys as `name:key,name2:key2`

Times are stored in **UTC** internally and shown in the timezone used for that reminder. `/timezone paris` switches the default to `Europe/Paris`. `/r call home at 8pm /sgt` schedules that one reminder in Singapore time.

### Private reminder API

The bot can expose a small HTTP API so a trusted assistant can add, list, and cancel **your** reminders without pasting `/r` in Telegram. It is **off** until `REMINDER_API_KEY` or `REMINDER_API_KEYS` is set. With no key, the process does not open a port and Telegram behaviour is unchanged.

Reminders created this way are normal owner reminders: they belong to `TELEGRAM_ADMIN_USER_ID`, show up in `/list`, can be removed with `/cancel`, and survive restarts. By default they fire in your private chat. Set `REMINDER_API_CHAT_ID` to deliver new API reminders to a group instead. The API cannot pick another user, and it cannot touch feeds, digests, or settings.

Generate a key and put it only in `.env` on the VPS:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Every reminder request needs:

```http
Authorization: Bearer <REMINDER_API_KEY>
```

You can keep that single key, or add named keys with `REMINDER_API_KEYS=phone:<key>,laptop:<key>`. Each key must be at least 32 characters. The process refuses to start if a key is shorter, or if `REMINDER_API_BIND` is not localhost unless `REMINDER_API_ALLOW_NONLOCAL_BIND=true`.

Create requests also need a unique `Idempotency-Key`. Retrying the same key with the same text returns the original result and does not create duplicates. If a create is left in progress by a crash, a retry after `REMINDER_API_IDEMPOTENCY_IN_PROGRESS_SECONDS` (default 300) can proceed instead of staying stuck on 409.

Failed authentication attempts count against the 30/minute rate limit. A missing `Authorization` header counts as a failed attempt, because it is still an unauthenticated call to a protected route. After `REMINDER_API_AUTH_FAIL_LIMIT` failures from the same client address (default 5), that address is locked out for `REMINDER_API_AUTH_LOCKOUT_SECONDS` (default 60). The rate limit and lockout are per client address, so one caller cannot lock out another.

When the direct peer is a trusted proxy, the client address comes from `X-Forwarded-For`: the rightmost hop that is not itself a trusted proxy. `REMINDER_API_TRUSTED_PROXIES` defaults to loopback plus Docker bridge ranges (`127.0.0.0/8,::1/128,172.16.0.0/12`). A spoofed `X-Forwarded-For` from an untrusted peer is ignored.

The API will not keep more than `REMINDER_API_MAX_PENDING` active API-created reminders (default 200), and one request cannot schedule more than `REMINDER_API_MAX_SCHEDULES_PER_REQUEST` reminders (default 8). Hitting either cap returns a clear error and schedules nothing. Reminders created with `/r` do not count toward the API pending cap.

When an API-created reminder fires, Telegram receives it as plain text (`parse_mode` off) so reminder text cannot inject formatting or hidden links. `/r` delivery is unchanged.

**Group delivery:** leave `REMINDER_API_CHAT_ID` empty to keep private-chat delivery. To post API reminders in a group, add the bot to that group and run `/chatid` there as admin. Put that number in `.env`, for example:

```bash
REMINDER_API_CHAT_ID=-1001234567890
```

If you want the same group the daily digest already uses, copy the value from `DIGEST_GROUP_CHAT_ID`. The two settings stay separate so digest posts and API reminders can go to different chats. For a forum topic, also set `REMINDER_API_THREAD_ID` to the topic id.

The delivery chat is stored on each reminder when it is created. Changing `REMINDER_API_CHAT_ID` later does not reroute reminders that are already scheduled. If the group send fails — the bot was removed, the group migrated to a new supergroup id, or a topic send fails — the bot logs the error and falls back to your private chat so the reminder is not dropped.

`/list` and `/cancel` still use the owner’s user id, so they keep working in your private chat. In a group, only the owner can run those commands. Other members cannot list or cancel your reminders.

Logs record the key **name**, reminder id, and status. They do not record the Authorization header, the key, the `Idempotency-Key`, or the reminder text.

```bash
# Create (same text /r accepts, including comma-separated times and /sgt or /paris)
curl -sS http://127.0.0.1:8787/v1/reminders \
  -H "Authorization: Bearer $REMINDER_API_KEY" \
  -H "Idempotency-Key: $(python -c 'import uuid; print(uuid.uuid4())')" \
  -H "Content-Type: application/json" \
  -d '{"text":"30 Dec email send out 9am, 10am, 11am, 11:30am, 11:45am, 11:55am"}'

# List
curl -sS http://127.0.0.1:8787/v1/reminders \
  -H "Authorization: Bearer $REMINDER_API_KEY"

# Cancel
curl -sS -X DELETE http://127.0.0.1:8787/v1/reminders/12 \
  -H "Authorization: Bearer $REMINDER_API_KEY"
```

If `/r` would ask you to confirm or rephrase, the API returns `needs_confirmation` or `needs_rephrase` and schedules nothing. Invalid text returns `invalid`.

Docker Compose publishes the API on **host localhost only** (`127.0.0.1:8787`). Do not publish plain HTTP on a public interface.

**HTTPS from another machine:** keep the bot on localhost and put TLS in front of it, for example with Caddy:

```caddyfile
reminders.example.com {
  reverse_proxy 127.0.0.1:8787
}
```

Caddy's default `reverse_proxy` already sends `X-Forwarded-For`. No extra Caddy config is required. Inside Docker the API sees the proxy or Docker gateway as the peer, trusts that hop, and uses the forwarded client address for lockout and rate limits. Then call `https://reminders.example.com/v1/reminders` with the same headers. An SSH tunnel is another option: `ssh -L 8787:127.0.0.1:8787 you@your-vps`.

**Turn it off:** clear `REMINDER_API_KEY` and `REMINDER_API_KEYS` in `.env` and recreate the container. **Rotate a key:** put a new value in `.env` and recreate the container. The old key stops working immediately. **Revoke one named key:** delete that `name:key` entry from `REMINDER_API_KEYS` and recreate the container. The other keys keep working.

### Complex reminders (Jev)

Simple `/r` phrases use **dateparser + regex** (fast, no API). Repeats include `every monday and wednesday`, `weekdays`, `fortnightly` / `biweekly` (every 2 weeks), `every N weeks`, and `from` / `until` dates. `twice a week` asks which days. Complex leftover patterns can still go to **Jev** when `JEV_ENABLED=true` and `TYPESAFE_API_KEY` is set.

- Confidence ≥ `JEV_CONFIDENCE_AUTO` → schedule immediately
- Between `JEV_CONFIDENCE_MIN` and auto → inline **confirm**
- Below min → ask to rephrase

Fire times and recurrence are always computed in Python (`schedule_spec`, `recurrence.py`), not by the model.

## Tests

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest
```

Or inside Docker:

```bash
docker compose run --rm bot pytest
```

(For local pytest without Docker, set `DATABASE_PATH=./data/bot.db` in `.env` if you run the bot locally.)

## Project layout

```
src/vpsbot/
  bot/handlers/     # Telegram commands
  db/               # SQLAlchemy models
  reminders/        # NL parsing, recurrence, persistence
  scheduler/        # APScheduler + reload on startup
  rss/              # Feed poll, diff, queue, digest runner
  llm/              # OpenAI digest summarization (swappable)
  api/              # Optional private reminder HTTP API
  config.py         # dotenv settings
  main.py           # entrypoint (long polling)
```

## Deploy (Ubuntu VPS)

1. Clone the repo on the server and create `.env` (production token and secrets).
2. Build and run without source bind-mount:

   ```bash
   docker compose -f docker-compose.prod.yml up -d --build
   ```

3. Updates: `git pull` then re-run the same compose command.

The SQLite database persists in the `bot_data` Docker volume across restarts and image rebuilds.

To enable the reminder API on the VPS, set `REMINDER_API_KEY` in `.env` to a long random value (at least 32 characters), then recreate the container with the same compose command. The API is reachable at `http://127.0.0.1:8787` on the server. Optional named keys can go in `REMINDER_API_KEYS`.

## Scheduling notes

- One-off and recurring reminders are stored in SQLite; on startup the bot reloads pending jobs into APScheduler.
- **Missed while offline:** on startup, any overdue active reminder is sent once (`Reminder (delayed): …`). One-offs are then deactivated; recurring reminders advance to the next occurrence (not every missed slot).
- **Retention:** inactive reminder rows and old `scheduler_audit` entries are purged on startup (`REMINDER_RETENTION_DAYS`, `SCHEDULER_AUDIT_RETENTION_DAYS` in `.env`; `0` = disable).
- Reminder fire times and actual send times are logged to `scheduler_audit` and application logs for drift checks.
- RSS items are queued in the database and summarized once per day at `DIGEST_TIME`.
