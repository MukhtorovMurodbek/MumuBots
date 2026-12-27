# Postgres layer for DownloaderBot -- these tables are this bot's alone.
import logging
import os
from contextlib import closing
from datetime import datetime, timezone


from database import (
    _column, check_database_url, connect, DATABASE_URL, DB_SCHEMA, ensure_schema, pooled, pooled_read,
)


def init_db(dsn: str = DATABASE_URL) -> None:
    for _problem in check_database_url(dsn):
        logging.getLogger(__name__).warning("%s", _problem)

    # A plain connection, so another database can be given.
    ensure_schema(dsn)
    with closing(connect(dsn)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                user_id BIGINT PRIMARY KEY,
                caption_enabled INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        # NULL: no language picked yet.
        if _column(conn, "settings", "language") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS language TEXT")
        if _column(conn, "settings", "lossless_enabled") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS lossless_enabled INTEGER NOT NULL DEFAULT 0")
        if _column(conn, "settings", "large_files_enabled") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS large_files_enabled INTEGER NOT NULL DEFAULT 0")
        # How many free large downloads this person had left when the row was last written, and which week that was (its
        # Monday).
        if _column(conn, "settings", "large_free_left") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS large_free_left INTEGER")
        if _column(conn, "settings", "large_free_week") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS large_free_week DATE")
        # Which large files a person has had, so that the same link sent again takes nothing.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS large_had (
                user_id BIGINT NOT NULL,
                post    UUID NOT NULL,
                had_on  DATE NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date),
                PRIMARY KEY (user_id, post)
            )
            """
        )
        # Megabytes fetched for everybody's free large downloads, by UTC day: the day's limit
        # (large_files.FREE_WEEK_MB).
        conn.execute("CREATE TABLE IF NOT EXISTS large_free_days (day DATE PRIMARY KEY, mb BIGINT NOT NULL)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS star_transactions (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                username TEXT,
                amount_stars BIGINT NOT NULL,
                item TEXT NOT NULL,
                status TEXT NOT NULL,
                payload TEXT NOT NULL UNIQUE,
                charge_id TEXT,
                currency TEXT NOT NULL DEFAULT 'XTR',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        if _column(conn, "star_transactions", "username") is None:
            conn.execute("ALTER TABLE star_transactions ADD COLUMN IF NOT EXISTS username TEXT")
        amount = _column(conn, "star_transactions", "amount_stars")
        if amount is not None and amount[0] != "bigint":
            conn.execute("ALTER TABLE star_transactions ALTER COLUMN amount_stars TYPE BIGINT")
        if _column(conn, "star_transactions", "currency") is None:
            conn.execute("ALTER TABLE star_transactions ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'XTR'")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS donation_prompts (
                user_id BIGINT PRIMARY KEY,
                action_count INTEGER NOT NULL DEFAULT 0,
                last_shown_at TEXT
            )
            """
        )
        # How many times this person has ever been shown the nudge.
        if _column(conn, "donation_prompts", "times_shown") is None:
            conn.execute("ALTER TABLE donation_prompts ADD COLUMN IF NOT EXISTS times_shown INTEGER NOT NULL DEFAULT 0")
        # Set only when DONATION_PIN is on.
        if _column(conn, "donation_prompts", "pinned_message_id") is None:
            conn.execute("ALTER TABLE donation_prompts ADD COLUMN IF NOT EXISTS pinned_message_id BIGINT")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS activity_events (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_activity_events_occurred_at ON activity_events (occurred_at)"
        )
        # One row per download this bot actually started for somebody.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS download_events (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                platform TEXT,
                occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_download_events_user_time "
            "ON download_events (user_id, occurred_at DESC)"
        )
        # Which download provider is currently working, and which is not.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_health (
                provider TEXT PRIMARY KEY,
                ok_count BIGINT NOT NULL DEFAULT 0,
                fail_count BIGINT NOT NULL DEFAULT 0,
                consecutive_fails INTEGER NOT NULL DEFAULT 0,
                last_ok_at DOUBLE PRECISION,
                last_fail_at DOUBLE PRECISION,
                last_error TEXT
            )
            """
        )
        # Telegram's file ids for what this bot has sent.
        old = _column(conn, "sent_files", "post_key")
        if old is not None and old[0] != "uuid":
            conn.execute("DROP TABLE IF EXISTS sent_files")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sent_files (
                post_key     UUID PRIMARY KEY,
                items        BYTEA NOT NULL,
                confirmed_at TIMESTAMPTZ NOT NULL,
                last_used    DATE NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date)
            ) WITH (fillfactor = 90)
            """
        )
        # A large file's size in bytes: what its price is counted from when it is sent again.
        if _column(conn, "sent_files", "large_bytes") is None:
            conn.execute("ALTER TABLE sent_files ADD COLUMN IF NOT EXISTS large_bytes BIGINT")
        # When a post was last fetched again with /refresh, so that it is refetched at most once a day, whoever asks.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS refreshed_posts (
                post_key     UUID PRIMARY KEY,
                refreshed_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        # A group chat's settings (groups.py), as JSON so a setting added later needs no new column.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS group_settings (
                chat_id    BIGINT PRIMARY KEY,
                settings   JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS copyright_note_off (
                chat_id BIGINT PRIMARY KEY,
                turned_off_by BIGINT NOT NULL,
                turned_off_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


# ---- group chats (groups.py) ----
# The stored settings of a group.
def get_group_settings(chat_id: int):
    with pooled_read() as conn:
        row = conn.execute("SELECT settings FROM group_settings WHERE chat_id = %s", (chat_id,)).fetchone()
        return row[0] if row else None


def set_group_settings(chat_id: int, settings: dict) -> None:
    from psycopg.types.json import Jsonb
    with pooled() as conn:
        conn.execute(
            "INSERT INTO group_settings (chat_id, settings, updated_at) VALUES (%s, %s, now()) "
            "ON CONFLICT (chat_id) DO UPDATE SET settings = excluded.settings, updated_at = now()",
            (chat_id, Jsonb(settings)),
        )
        conn.commit()


# When this chat turned the copyright note off, or None while it is on.
def get_copyright_note_off(chat_id: int) -> "str | None":
    with pooled_read() as conn:
        row = conn.execute("SELECT turned_off_at FROM copyright_note_off WHERE chat_id = %s",
                           (chat_id,)).fetchone()
        return row[0] if row else None


# Turn the note off for a chat, recording who confirmed it and when.
def set_copyright_note_off(chat_id: int, user_id: int, off: bool) -> None:
    with pooled() as conn:
        if off:
            conn.execute(
                "INSERT INTO copyright_note_off (chat_id, turned_off_by, turned_off_at) VALUES (%s, %s, %s) "
                "ON CONFLICT (chat_id) DO UPDATE SET turned_off_by = excluded.turned_off_by, "
                "turned_off_at = excluded.turned_off_at",
                (chat_id, user_id, datetime.now(timezone.utc).isoformat()),
            )
        else:
            conn.execute("DELETE FROM copyright_note_off WHERE chat_id = %s", (chat_id,))
        conn.commit()


# The bot has left the group, or was removed: nothing of it is kept.
def forget_group(chat_id: int) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM group_settings WHERE chat_id = %s", (chat_id,))
        conn.execute("DELETE FROM copyright_note_off WHERE chat_id = %s", (chat_id,))
        conn.commit()


# The channels the bot is in (channels.py: their rows here are marked kind "channel"), the most recently changed first.
def channel_ids() -> "list[int]":
    with pooled_read() as conn:
        rows = conn.execute(
            "SELECT chat_id FROM group_settings WHERE settings->>'kind' = 'channel' "
            "ORDER BY updated_at DESC LIMIT 500"
        ).fetchall()
        return [row[0] for row in rows]


# The group became a supergroup, under a new id: its settings go with it.
def move_group_settings(old_chat_id: int, new_chat_id: int) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO group_settings (chat_id, settings, updated_at) "
            "SELECT %s, settings, updated_at FROM group_settings WHERE chat_id = %s "
            "ON CONFLICT (chat_id) DO NOTHING",
            (new_chat_id, old_chat_id),
        )
        conn.execute("DELETE FROM group_settings WHERE chat_id = %s", (old_chat_id,))
        conn.execute(
            "INSERT INTO copyright_note_off (chat_id, turned_off_by, turned_off_at) "
            "SELECT %s, turned_off_by, turned_off_at FROM copyright_note_off WHERE chat_id = %s "
            "ON CONFLICT (chat_id) DO NOTHING",
            (new_chat_id, old_chat_id),
        )
        conn.execute("DELETE FROM copyright_note_off WHERE chat_id = %s", (old_chat_id,))
        conn.commit()


# ---- /status active-user tracking ----
# One row per user per flush window.
def record_activity_batch(user_ids) -> None:
    ids = list(user_ids)
    if not ids:
        return
    with pooled() as conn:
        conn.execute(
            "INSERT INTO activity_events (user_id, occurred_at) "
            "SELECT unnest(%s::bigint[]), now()",
            (ids,),
        )
        conn.commit()


def count_active_users_since(since) -> int:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM activity_events WHERE occurred_at >= %s",
            (since,),
        )
        return cur.fetchone()[0]


# Everyone with activity since `since`.
def active_user_ids_since(since) -> list[int]:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT DISTINCT user_id FROM activity_events WHERE occurred_at >= %s",
            (since,),
        )
        return [row[0] for row in cur.fetchall()]


# Everyone this bot could send an unprompted message to.
def list_all_users() -> list[int]:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT user_id FROM settings "
            "UNION "
            "SELECT DISTINCT user_id FROM activity_events"
        )
        return [int(r[0]) for r in cur.fetchall()]


def get_caption_enabled(user_id: int) -> bool:
    with pooled_read() as conn:
        cur = conn.execute("SELECT caption_enabled FROM settings WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        return bool(row[0]) if row else True


def set_caption_enabled(user_id: int, enabled: bool) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO settings (user_id, caption_enabled) VALUES (%s, %s)
            ON CONFLICT (user_id) DO UPDATE SET caption_enabled = excluded.caption_enabled
            """,
            (user_id, int(enabled)),
        )
        conn.commit()


# Whether to send downloads as files rather than as photos/videos.
def get_lossless_enabled(user_id: int) -> bool:
    with pooled_read() as conn:
        cur = conn.execute("SELECT lossless_enabled FROM settings WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        return bool(row[0]) if row else False


def set_lossless_enabled(user_id: int, enabled: bool) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO settings (user_id, lossless_enabled) VALUES (%s, %s)
            ON CONFLICT (user_id) DO UPDATE SET lossless_enabled = excluded.lossless_enabled
            """,
            (user_id, int(enabled)),
        )
        conn.commit()


# Whether this person has switched on downloads over the free ceiling, which cost credit. Off for everyone who has never
# said otherwise.
def get_large_files_enabled(user_id: int) -> bool:
    with pooled_read() as conn:
        cur = conn.execute("SELECT large_files_enabled FROM settings WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        return bool(row[0]) if row else False


def set_large_files_enabled(user_id: int, enabled: bool) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO settings (user_id, large_files_enabled) VALUES (%s, %s)
            ON CONFLICT (user_id) DO UPDATE SET large_files_enabled = excluded.large_files_enabled
            """,
            (user_id, int(enabled)),
        )
        conn.commit()


# ---- Free large downloads ----
# The Monday this week began on, in UTC: `weekly` more are given then.
_THIS_WEEK = "date_trunc('week', now() AT TIME ZONE 'UTC')::date"
# How many this person has now.
_FREE_NOW = (f"CASE WHEN settings.large_free_left IS NULL THEN %(weekly)s ELSE least(%(most)s, settings.large_free_left"
             f" + %(weekly)s * (({_THIS_WEEK} - settings.large_free_week) / 7)) END")


# Take one of this person's free large downloads: how many are left after it, or None when there is none.
def take_free_large(user_id: int, weekly: int, most: int) -> "int | None":
    if weekly <= 0:
        return None
    with pooled() as conn:
        row = conn.execute(
            f"""
            INSERT INTO settings (user_id, large_free_left, large_free_week)
            VALUES (%(user)s, %(weekly)s - 1, {_THIS_WEEK})
            ON CONFLICT (user_id) DO UPDATE SET large_free_left = {_FREE_NOW} - 1, large_free_week = {_THIS_WEEK}
                WHERE {_FREE_NOW} >= 1
            RETURNING large_free_left
            """,
            {"user": user_id, "weekly": weekly, "most": most},
        ).fetchone()
        conn.commit()
    return row[0] if row else None


def _add_free_large(user_id: int, weekly: int, most: int, add: int) -> int:
    with pooled() as conn:
        row = conn.execute(f"UPDATE settings SET large_free_left = least(%(most)s, {_FREE_NOW} + %(add)s), "
                           f"large_free_week = {_THIS_WEEK} WHERE user_id = %(user)s RETURNING large_free_left",
                           {"user": user_id, "weekly": weekly, "most": most, "add": add}).fetchone()
        conn.commit()
    return row[0] if row else 0


# One free download so large that it takes a second one with it; without one left, next week's.
def take_another_free_large(user_id: int, weekly: int, most: int) -> int:
    return _add_free_large(user_id, weekly, most, -1)


def give_back_free_large(user_id: int, weekly: int, most: int, count: int = 1) -> None:
    _add_free_large(user_id, weekly, most, count)


def free_large_left(user_id: int, weekly: int, most: int) -> int:
    with pooled_read() as conn:
        row = conn.execute(f"SELECT {_FREE_NOW} FROM settings WHERE user_id = %(user)s",
                           {"user": user_id, "weekly": weekly, "most": most}).fetchone()
    return max(0, row[0] if row else weekly)


# ---- The same link sent again takes nothing ----
# Whether this person has had this post (sent_files.refresh_key) as a large download before.
def had_large(user_id: int, post) -> bool:
    with pooled_read() as conn:
        return conn.execute("SELECT 1 FROM large_had WHERE user_id = %s AND post = %s",
                            (user_id, post)).fetchone() is not None


def note_had_large(user_id: int, post) -> None:
    with pooled() as conn:
        conn.execute("INSERT INTO large_had (user_id, post) VALUES (%s, %s) "
                     "ON CONFLICT (user_id, post) DO UPDATE SET had_on = EXCLUDED.had_on "
                     "WHERE large_had.had_on < EXCLUDED.had_on", (user_id, post))
        conn.commit()


# Megabytes of free large downloads sent this week, for everybody together.
def free_large_mb_this_week() -> int:
    with pooled_read() as conn:
        row = conn.execute(f"SELECT coalesce(sum(mb), 0) FROM large_free_days WHERE day >= {_THIS_WEEK}").fetchone()
    return int(row[0])


def add_free_large_mb(mb: int) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO large_free_days (day, mb) VALUES ((now() AT TIME ZONE 'UTC')::date, %s) "
            "ON CONFLICT (day) DO UPDATE SET mb = large_free_days.mb + EXCLUDED.mb",
            (mb,),
        )
        conn.commit()


# None means the user hasn't picked a language yet (no row, or a row with caption prefs but no language set).
def get_user_language(user_id: int) -> str | None:
    with pooled_read() as conn:
        cur = conn.execute("SELECT language FROM settings WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        return row[0] if row else None


def set_user_language(user_id: int, language: str) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO settings (user_id, language) VALUES (%s, %s)
            ON CONFLICT (user_id) DO UPDATE SET language = excluded.language
            """,
            (user_id, language),
        )
        conn.commit()


# ---- Telegram Stars ledger (this bot's /donate only) ----
# amount_stars is in the currency's smallest unit for fiat currencies (see shared_features.py's FIAT_CURRENCIES).
def record_star_invoice(
    user_id: int,
    username: str | None,
    amount_stars: int,
    item: str,
    payload: str,
    status: str = "invoiced",
    currency: str = "XTR",
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO star_transactions
                (user_id, username, amount_stars, item, status, payload, currency, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (user_id, username, amount_stars, item, status, payload, currency, now, now),
        )
        conn.commit()


def update_star_transaction(payload: str, status: str, charge_id: str | None = None) -> None:
    with pooled() as conn:
        conn.execute(
            "UPDATE star_transactions SET status = %s, charge_id = COALESCE(%s, charge_id), updated_at = %s "
            "WHERE payload = %s AND (status <> 'refunded' OR %s = 'refunded')",
            (status, charge_id, datetime.now(timezone.utc).isoformat(), payload, status),
        )
        conn.commit()


# ---- donation-reminder cooldown ----
# Increments this user's action counter and returns everything the nudge decision needs.
def bump_donation_action(user_id: int) -> tuple[int, str | None, int, bool]:
    with pooled() as conn:
        cur = conn.execute(
            """
            WITH bumped AS (
                INSERT INTO donation_prompts (user_id, action_count, last_shown_at)
                VALUES (%(uid)s, 1, NULL)
                ON CONFLICT (user_id) DO UPDATE
                   SET action_count = donation_prompts.action_count + 1
                RETURNING action_count, last_shown_at, times_shown
            )
            SELECT b.action_count, b.last_shown_at, b.times_shown,
                   EXISTS (SELECT 1 FROM star_transactions t
                            WHERE t.user_id = %(uid)s AND t.status = 'paid')
            FROM bumped b
            """,
            {"uid": user_id},
        )
        row = cur.fetchone()
        conn.commit()
        return row[0], row[1], row[2] or 0, bool(row[3])


# Zeroes the action counter, stamps 'last_shown_at' and counts the showing.
def reset_donation_prompt(user_id: int) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO donation_prompts (user_id, action_count, last_shown_at, times_shown)
            VALUES (%s, 0, %s, 1)
            ON CONFLICT (user_id) DO UPDATE SET
                action_count = 0,
                last_shown_at = excluded.last_shown_at,
                times_shown = donation_prompts.times_shown + 1
            """,
            (user_id, now),
        )
        conn.commit()


# The id of the nudge this bot pinned in that person's chat, if any.
def get_pinned_donation_message(user_id: int) -> int | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT pinned_message_id FROM donation_prompts WHERE user_id = %s", (user_id,)
        )
        row = cur.fetchone()
        return row[0] if row else None


def set_pinned_donation_message(user_id: int, message_id: int | None) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO donation_prompts (user_id, action_count, pinned_message_id)
            VALUES (%s, 0, %s)
            ON CONFLICT (user_id) DO UPDATE SET pinned_message_id = excluded.pinned_message_id
            """,
            (user_id, message_id),
        )
        conn.commit()


# ---- how much of the day one person may have ----
DOWNLOADS_PER_HOUR = int(os.environ.get("DBOT_DOWNLOADS_PER_HOUR", "12"))
DOWNLOADS_PER_DAY = int(os.environ.get("DBOT_DOWNLOADS_PER_DAY", "40"))
DONOR_MULTIPLIER = float(os.environ.get("DBOT_DONOR_MULTIPLIER", "4"))
DOWNLOAD_RETENTION_DAYS = int(os.environ.get("DBOT_DOWNLOAD_RETENTION_DAYS", "2"))


# What this person has left, and when the next one frees up.
def download_allowance(user_id: int, premium: bool = False) -> dict:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT
              count(*) FILTER (WHERE occurred_at > now() - interval '1 hour'),
              count(*) FILTER (WHERE occurred_at > now() - interval '1 day'),
              min(occurred_at) FILTER (WHERE occurred_at > now() - interval '1 hour'),
              min(occurred_at) FILTER (WHERE occurred_at > now() - interval '1 day'),
              EXISTS (SELECT 1 FROM star_transactions t
                       WHERE t.user_id = %(uid)s AND t.status = 'paid')
            FROM download_events WHERE user_id = %(uid)s
            """,
            {"uid": user_id},
        )
        used_hour, used_day, oldest_hour, oldest_day, donor = cur.fetchone()

    donor = donor or premium
    factor = DONOR_MULTIPLIER if donor else 1
    hour_max = int(DOWNLOADS_PER_HOUR * factor) if DOWNLOADS_PER_HOUR > 0 else 0
    day_max = int(DOWNLOADS_PER_DAY * factor) if DOWNLOADS_PER_DAY > 0 else 0
    state = {
        "hour": used_hour or 0, "day": used_day or 0,
        "hour_max": hour_max, "day_max": day_max,
        "donor": bool(donor), "allowed": True, "scope": None, "wait_min": 0,
    }

    def _minutes_until(oldest, seconds: int) -> int:
        if oldest is None:
            return 1
        gone = (datetime.now(timezone.utc) - oldest).total_seconds()
        return max(1, int((seconds - gone) // 60) + 1)

    # The day is checked first: being told "about 40 minutes" when the real answer is nine hours is worse than not being
    # told at all.
    if day_max and state["day"] >= day_max:
        state.update(allowed=False, scope="day",
                     wait_min=_minutes_until(oldest_day, 86400))
    elif hour_max and state["hour"] >= hour_max:
        state.update(allowed=False, scope="hour",
                     wait_min=_minutes_until(oldest_hour, 3600))
    return state


# Whether this person has ever donated here (free_limits.py; family_link.has_paid asks about the others).
def has_donated(user_id: int) -> bool:
    with pooled_read() as conn:
        return bool(conn.execute(
            "SELECT EXISTS (SELECT 1 FROM star_transactions WHERE user_id = %s AND status = 'paid')",
            (user_id,)).fetchone()[0])


# Counted when a download is STARTED, not when it succeeds.
def record_download(user_id: int, platform: str | None = None) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO download_events (user_id) VALUES (%s)",
            (user_id,),
        )
        conn.commit()


# Take the last one back: a link sent again and answered from what is kept uses nothing up.
def uncount_download(user_id: int) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM download_events WHERE id = (SELECT id FROM download_events WHERE user_id = %s "
                     "ORDER BY occurred_at DESC, id DESC LIMIT 1)", (user_id,))
        conn.commit()


# ---- housekeeping ----
# activity_events is append-only and powers nothing older than the retention window below (/status counts the last hour
# and since-start, ManagerBot's /users the last N hours).
ACTIVITY_RETENTION_DAYS = int(os.environ.get("ACTIVITY_RETENTION_DAYS", "90"))


# ---- download provider health (resolvers.py) ----
# Everything known at startup.
def load_provider_health() -> list[dict]:
    with pooled_read() as conn:
        rows = conn.execute(
            "SELECT provider, ok_count, fail_count, consecutive_fails, "
            "last_ok_at, last_fail_at, last_error FROM provider_health"
        ).fetchall()
    cols = ("provider", "ok_count", "fail_count", "consecutive_fails",
            "last_ok_at", "last_fail_at", "last_error")
    return [dict(zip(cols, row)) for row in rows]


# Upsert the counters that changed since the last flush.
def save_provider_health(rows: list[tuple]) -> None:
    if not rows:
        return
    with pooled() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO provider_health (provider, ok_count, fail_count,
                        consecutive_fails, last_ok_at, last_fail_at, last_error)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (provider) DO UPDATE SET
                    ok_count = EXCLUDED.ok_count,
                    fail_count = EXCLUDED.fail_count,
                    consecutive_fails = EXCLUDED.consecutive_fails,
                    last_ok_at = EXCLUDED.last_ok_at,
                    last_fail_at = EXCLUDED.last_fail_at,
                    last_error = EXCLUDED.last_error
                """,
                rows,
            )
        conn.commit()


# ---- Telegram file ids of what was sent (sent_files.py) ----
# A whole number of days, `default` when it is unset, unreadable or under 1.
def _days_from_env(name: str, default: int) -> int:
    try:
        days = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return days if days >= 1 else default


# Rows nobody has used for this long are deleted by prune_old_data.
SENT_FILES_KEEP_DAYS = _days_from_env("DBOT_FILEID_KEEP_DAYS", 90)


# (items bytes, confirmed_at, last_used, large_bytes) of this post's row, or None.
def sent_files_get(post_key):
    with pooled_read() as conn:
        row = conn.execute(
            "SELECT items, confirmed_at, last_used, large_bytes FROM sent_files WHERE post_key = %s",
            (post_key,),
        ).fetchone()
    return (bytes(row[0]), row[1], row[2], row[3]) if row else None


# "Today" for the file-id store is the UTC date on both sides.
def sent_files_put(post_key, items: bytes, large_bytes: "int | None" = None) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO sent_files (post_key, items, confirmed_at, last_used, large_bytes)
            VALUES (%s, %s, now(), (now() AT TIME ZONE 'UTC')::date, %s)
            ON CONFLICT (post_key) DO UPDATE SET
                items = EXCLUDED.items,
                confirmed_at = now(),
                last_used = (now() AT TIME ZONE 'UTC')::date,
                large_bytes = EXCLUDED.large_bytes
            """,
            (post_key, items, large_bytes),
        )
        conn.commit()


# The post was seen public just now (a lookup found it), and the row was used.
def sent_files_confirmed(post_key) -> None:
    with pooled() as conn:
        conn.execute(
            "UPDATE sent_files SET confirmed_at = now(), last_used = (now() AT TIME ZONE 'UTC')::date "
            "WHERE post_key = %s",
            (post_key,),
        )
        conn.commit()


# The row was used today. confirmed_at stays: only a fetch or a lookup proves that the post is still public.
def sent_files_used(post_key) -> None:
    with pooled() as conn:
        conn.execute(
            "UPDATE sent_files SET last_used = (now() AT TIME ZONE 'UTC')::date "
            "WHERE post_key = %s AND last_used < (now() AT TIME ZONE 'UTC')::date",
            (post_key,),
        )
        conn.commit()


def sent_files_drop(post_key) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM sent_files WHERE post_key = %s", (post_key,))
        conn.commit()


# Delete several posts' rows at once: every form and quality of a post /refresh fetches again.
def sent_files_drop_many(post_keys) -> None:
    keys = list(post_keys)
    if not keys:
        return
    with pooled() as conn:
        conn.execute("DELETE FROM sent_files WHERE post_key = ANY(%s)", (keys,))
        conn.commit()


# ---- /refresh, once a day per post ----
# A refresh row is only read within a day of being written; two days leaves room for clocks.
REFRESH_KEEP_DAYS = 2


# When this post was last refreshed, or None.
def refreshed_at(post_key):
    with pooled_read() as conn:
        row = conn.execute("SELECT refreshed_at FROM refreshed_posts WHERE post_key = %s",
                           (post_key,)).fetchone()
    return row[0] if row else None


def mark_refreshed(post_key) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO refreshed_posts (post_key, refreshed_at) VALUES (%s, now()) "
            "ON CONFLICT (post_key) DO UPDATE SET refreshed_at = now()",
            (post_key,),
        )
        conn.commit()


# Returns how many rows were removed.
def prune_old_data() -> int:
    with pooled() as conn:
        cur = conn.execute(
            "DELETE FROM activity_events WHERE occurred_at < now() - make_interval(days => %s)",
            (ACTIVITY_RETENTION_DAYS,),
        )
        removed = cur.rowcount
        # The quota only ever looks back a day; anything older is history nobody reads.
        cur = conn.execute(
            "DELETE FROM download_events WHERE occurred_at < now() - make_interval(days => %s)",
            (DOWNLOAD_RETENTION_DAYS,),
        )
        removed += cur.rowcount
        # File ids nobody has used for DBOT_FILEID_KEEP_DAYS.
        cur = conn.execute(
            "DELETE FROM sent_files WHERE last_used < (now() AT TIME ZONE 'UTC')::date - make_interval(days => %s)",
            (SENT_FILES_KEEP_DAYS,),
        )
        removed += cur.rowcount
        cur = conn.execute(
            "DELETE FROM refreshed_posts WHERE refreshed_at < now() - make_interval(days => %s)",
            (REFRESH_KEEP_DAYS,),
        )
        removed += cur.rowcount
        # As long as the file ids themselves.
        cur = conn.execute("DELETE FROM large_had WHERE had_on < (now() AT TIME ZONE 'UTC')::date - make_interval(days => %s)",
                           (SENT_FILES_KEEP_DAYS,))
        removed += cur.rowcount
        cur = conn.execute("DELETE FROM large_free_days WHERE day < (now() AT TIME ZONE 'UTC')::date - 31")
        removed += cur.rowcount
        conn.commit()
    return removed


# ---- erasing one person, on request ----
# What /deletemydata reaches -- see shared_features.py, which owns the command and the confirmation. Blocking; call
# through asyncio.to_thread.
def erase_user(user_id: int) -> int:
    removed = 0
    with pooled() as conn:
        for table in ("settings", "donation_prompts", "activity_events", "download_events", "large_had"):
            cur = conn.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))
            removed += cur.rowcount or 0
        cur = conn.execute("DELETE FROM copyright_note_off WHERE chat_id = %s OR turned_off_by = %s",
                           (user_id, user_id))
        removed += cur.rowcount or 0
        # Whoever added the bot to a group or channel is forgotten there; its settings stay.
        cur = conn.execute("UPDATE group_settings SET settings = settings - 'added_by' "
                           "WHERE settings->'added_by' = to_jsonb(%s::bigint)", (user_id,))
        removed += cur.rowcount or 0
        conn.execute(
            "UPDATE star_transactions SET username = NULL "
            "WHERE user_id = %s AND username IS NOT NULL",
            (user_id,),
        )
        conn.commit()
    return removed


# ---- admin: full database export ----
# Exports every table in this bot's own schema to one CSV per table, zipped together.
def dump_database_csv_zip() -> bytes:
    import csv
    import io
    import zipfile

    buf = io.BytesIO()
    with pooled() as conn, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        cur = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name",
            (DB_SCHEMA,),
        )
        tables = [row[0] for row in cur.fetchall()]
        for table in tables:
            cur = conn.execute(f'SELECT * FROM "{table}"')
            columns = [desc.name for desc in cur.description]
            rows = cur.fetchall()
            csv_buf = io.StringIO()
            writer = csv.writer(csv_buf)
            writer.writerow(columns)
            writer.writerows(rows)
            zf.writestr(f"{table}.csv", csv_buf.getvalue())
    return buf.getvalue()
