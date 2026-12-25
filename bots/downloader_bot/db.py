# Postgres layer for DownloaderBot -- these tables are this bot's
# alone. The family shares one Postgres database now, but each bot gets its
# own schema in it (DB_SCHEMA below), and no bot reads or writes another's
# tables; the only shared tables are `family.*`, which family_link.py owns.
#
# Owns:
# - per-user setting: whether downloaded videos get a credit caption
# - per-group settings, for the groups the bot is in (groups.py): one row per
#   group chat, holding only the switches, deleted when the bot leaves it
# - a Telegram Stars ledger + donation-reminder cooldown, for this bot's own
#   /donate flow (see shared_features.py)
#
# Postgres was chosen (over SQLite) so this survives an ephemeral cloud
# container redeploy -- see DEPLOY.md.
import logging
import os
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from urllib.parse import urlsplit

import psycopg
from psycopg_pool import ConnectionPool

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/downloaderbot"
)


# --- one shared database, one schema per bot ---------------------------------
# The whole family now lives in ONE Postgres database, with a schema per bot
# (family_link.py has the full layout). DB_SCHEMA is the one this bot owns.
# Nothing else in this file had to change: every statement below is still
# written against bare table names, and search_path resolves them into this
# bot's own schema, so the four bots' identically-named tables
# (user_settings, star_transactions, activity_events, ...) never collide.
# Leaving DB_SCHEMA unset keeps the old behaviour -- "public" in a database
# this bot has entirely to itself.
DB_SCHEMA = os.environ.get("DB_SCHEMA", "public")

TRANSACTION_POOLER_PORTS = {6543}


# ---- Connection-string sanity check ----
# Two ways of pointing a bot at a cloud Postgres fail *quietly* rather than
# loudly, so both are worth catching at startup instead of in the data:
#
# Transaction pooling -- Supabase/Supavisor on port 6543, or PgBouncer in
# transaction mode -- multiplexes many clients over a few server
# connections, so per-connection startup options do not survive from one
# transaction to the next. The pool below passes search_path as exactly
# such an option, which means the bot would read and write "public"
# instead of its own schema, while still heartbeating perfectly. That
# surfaces as wrong data rather than as a broken bot, which is the worst
# way to find out. The session pooler (port 5432) keeps one server
# connection per client and is the right one here.
#
# An unencoded "@" or ":" in the password splits the URL in the wrong
# place, so libpq ends up resolving a hostname that is really the tail of
# the password -- a DNS error that says nothing about the real cause.
#
# These warn rather than refuse: an unusual setup is the operator's business,
# and a bot that will not start is worse than one that says why it might
# misbehave.
#
# Human-readable warnings about `dsn`; empty when it looks sane.
def check_database_url(dsn: str = DATABASE_URL) -> list[str]:
    problems: list[str] = []
    try:
        parts = urlsplit(dsn)
    except ValueError as exc:
        return [f"DATABASE_URL could not be parsed ({exc})."]

    if parts.netloc.count("@") > 1:
        problems.append(
            "DATABASE_URL contains more than one '@'. If that is a literal "
            "'@' in the password, percent-encode it (@ -> %40, : -> %3A, "
            "/ -> %2F, # -> %23); otherwise the host is read from the wrong "
            "part of the string."
        )

    try:
        port = parts.port
    except ValueError:
        problems.append(
            "DATABASE_URL's port is not a number -- an unencoded ':' or '@' "
            "in the password is the usual reason."
        )
        port = None

    if port in TRANSACTION_POOLER_PORTS:
        problems.append(
            f"DATABASE_URL points at port {port}, which is a TRANSACTION "
            f"pooler. search_path is passed as a connection option and "
            f"transaction pooling discards it, so this bot would silently "
            f"use the 'public' schema instead of {DB_SCHEMA!r}. Use the "
            f"session pooler (port 5432)."
        )

    return problems


POOL_MIN = int(os.environ.get("DB_POOL_MIN", "1"))
POOL_MAX = int(os.environ.get("DB_POOL_MAX", "3"))
POOL_MAX_IDLE = float(os.environ.get("DB_POOL_MAX_IDLE", "120"))
POOL_TIMEOUT = float(os.environ.get("DB_POOL_TIMEOUT", "15"))

# ---- One pooled connection per process ----
# Every function below used to open -- and immediately throw away -- its own
# Postgres connection. On a small shared cloud database that is by far the
# most expensive thing this bot does: a TCP round trip, a TLS handshake and a
# freshly forked backend process on the server, all to run one INSERT that
# takes microseconds. At one connection per Telegram update (plus one per
# heartbeat, per command poll, per donation check) it is also what decides
# how big the database instance has to be.
#
# A pool keeps a warm connection open instead and hands it out. Sized for
# cheap: one connection held, a couple more only while several things happen
# at once, and any extra handed back to the server after DB_POOL_MAX_IDLE
# seconds -- so an idle bot costs the database exactly one backend.
#
# How long a pooled connection may sit unused before it is worth spending a
# round trip proving it is still alive. See _check_if_idle: the check was
# unconditional, and against a database on the other side of the world an
# unconditional check is the single most expensive thing about a small query.
POOL_CHECK_AFTER_IDLE = float(os.environ.get("DB_POOL_CHECK_AFTER_IDLE", "45"))

_pool: "ConnectionPool | None" = None
# id(connection) -> when it was last known good. Bounded by max_size. An id
# can be reused after a connection is closed, and the worst that costs is a
# skipped check on a connection that was only just opened -- which is alive
# by construction.
_last_known_good: "dict[int, float]" = {}


# The pool's checkout check, but only for connections that have actually
# been sitting there.
#
# A connection idle across a cloud provider's own network timeout comes back
# dead, and `ConnectionPool.check_connection` is the guard against handing
# one out. It is also a full round trip, and it was being paid on every
# checkout -- including the checkout half a second after the last one, on a
# connection that could not possibly have gone stale in between.
#
# That is most of them. It cost a quarter of a second each back when this
# bot's database was in ap-northeast-2 and the container in EU West -- a
# third of the cost of every read. Since v1.2.0 the database is in
# eu-central-1, beside the containers, which cuts the absolute cost by an
# order of magnitude but leaves the ratio alone: the check is still a whole
# extra round trip per read. A connection used within the last
# POOL_CHECK_AFTER_IDLE seconds is taken as alive, and everything quieter
# than that is still proved before use.
def _check_if_idle(conn) -> None:
    key = id(conn)
    now = time.monotonic()
    seen = _last_known_good.get(key)
    if seen is None or now - seen > POOL_CHECK_AFTER_IDLE:
        ConnectionPool.check_connection(conn)
    _last_known_good[key] = now
    if len(_last_known_good) > 4 * max(POOL_MAX, 1):
        for stale in [k for k, t in _last_known_good.items() if now - t > 3600]:
            _last_known_good.pop(stale, None)


# Created on first use, never at import time -- init_db() has to be able
# to create the schema before anything connects into it.
def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            DATABASE_URL,
            min_size=POOL_MIN,
            max_size=POOL_MAX,
            max_idle=POOL_MAX_IDLE,
            timeout=POOL_TIMEOUT,
            kwargs={
                # Nothing here may wait on the network for ever. The five bots
                # share one process and eight threads, and a query whose
                # packets go unacknowledged (a dead network path) otherwise
                # waits out TCP retransmission -- minutes -- holding one of
                # them: measured in the incident of 2026-10-09 08:40 UTC. So a
                # connection attempt gives up after 10 s (connect_timeout),
                # data nobody acknowledges after 30 s (tcp_user_timeout, in
                # ms), a statement after 60 s (statement_timeout) and a
                # transaction left open and idle after 120 s
                # (idle_in_transaction_session_timeout).
                "options": f"-c search_path={DB_SCHEMA},public "
                           f"-c statement_timeout=60s -c idle_in_transaction_session_timeout=120s",
                "connect_timeout": 10, "tcp_user_timeout": 30000,
                # Keep an idle connection alive at the TCP level rather than
                # discovering it is dead on the next checkout. Cheaper than
                # the check it saves, and it happens while nobody is waiting.
                "keepalives": 1, "keepalives_idle": 30,
                "keepalives_interval": 10, "keepalives_count": 5,
            },
            check=_check_if_idle,
            name=f"{DB_SCHEMA}",
            open=True,
        )
    return _pool


# A connection from the pool, as a context manager. The transaction is
# committed on a clean exit and rolled back on an exception; the connection
# itself goes back to the pool either way rather than being closed.
#
# For anything that writes. Reads should use pooled_read(), which is the
# same connection without the transaction around it.
def pooled():
    return _get_pool().connection()


# A pooled connection in autocommit, for statements that only read.
#
# A read through pooled() costs three round trips to the database: the
# implicit BEGIN that psycopg opens with the first statement, the statement
# itself, and the COMMIT the context manager sends on the way out. Two of
# those exist to make a transaction nobody needed -- a single SELECT is
# atomic on its own.
#
# Measured against the family's actual database, one read: 28 ms through
# pooled(), 9 ms through this. The same shape holds wherever the database
# is; it is round trips, so it scales with the distance rather than washing
# out. Everything that writes -- and anything reading several statements
# that have to agree with each other -- still goes through pooled().
@contextmanager
def pooled_read():
    with _get_pool().connection() as conn:
        conn.set_autocommit(True)
        try:
            yield conn
        finally:
            # Back to the pool as it was found, so pooled() still gets a
            # connection that opens a transaction.
            try:
                conn.set_autocommit(False)
            except Exception:
                logging.getLogger(__name__).debug("Could not restore transaction mode", exc_info=True)


# Shutdown hook -- lets the process exit without waiting on the pool's
# own worker threads.
def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


# A brand-new, unpooled connection to an arbitrary database. Only the
# offline tools (db_merge.py) need this, because they hold two databases
# open at once and drive the transaction by hand. Everything in this module
# goes through pooled() instead.
def connect(dsn: str = DATABASE_URL):
    return psycopg.connect(dsn, options=f"-c search_path={DB_SCHEMA},public")


# Deliberately connects *without* the search_path option -- the schema
# it is about to create may not exist yet, and libpq would not complain
# but every later CREATE TABLE would land in public instead.
def ensure_schema(dsn: str = DATABASE_URL) -> None:
    with closing(psycopg.connect(dsn)) as conn:
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{DB_SCHEMA}"')
        conn.commit()


# (data_type, column_default) of `column` in this bot's schema, or None
# when the table has no such column.
#
# init_db() asks this before every ALTER TABLE and issues the ALTER only when
# the answer says something is missing or different. Every ALTER TABLE takes
# an ACCESS EXCLUSIVE lock on its table and keeps it until the transaction
# ends -- even one that turns out to change nothing, IF NOT EXISTS or not
# (measured on Postgres 17, 2026-10-09) -- and init_db() is one transaction
# that commits at the very end. So a start that only wanted to check used to
# queue every other reader and writer of those tables behind it for as long
# as init_db() took, and during a deploy overlap those are the old
# instance's, still serving. This is a read of the catalog, which takes no
# lock that blocks anybody; a normal start now takes none of the table locks.
# IF NOT EXISTS stays on the statements, because two instances starting
# together can both see the column missing; the second then waits for the
# first and finds nothing left to do. The statements are literals, one per
# column, on purpose: tests/test_sql_safety.py allows no SQL built from
# names.
def _column(conn, table: str, column: str):
    return conn.execute(
        "SELECT data_type, column_default FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s AND column_name = %s",
        (table, column),
    ).fetchone()


def init_db(dsn: str = DATABASE_URL) -> None:
    for _problem in check_database_url(dsn):
        logging.getLogger(__name__).warning("%s", _problem)

    # Deliberately on a plain connection rather than the pool: the offline
    # tools (db_merge.py, migrate_to_shared_db.py) call this against a
    # *different* database than the one this process serves, and the pool
    # is bound to DATABASE_URL. It runs once, so there is nothing to save.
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
        # Nullable, no default -- NULL means "hasn't picked a language yet",
        # which is what gates the first-run picker in bot.py's /start.
        if _column(conn, "settings", "language") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS language TEXT")
        # Default 0: compressed is what Telegram does to everyone by default
        # and what almost everyone wants, since it is the form that plays
        # inline. Lossless is opt-in, per user, and remembered.
        if _column(conn, "settings", "lossless_enabled") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS lossless_enabled INTEGER NOT NULL DEFAULT 0")
        # Default 0: a download over the free ceiling costs credit, and
        # nobody spends credit without having said yes (large_files.py).
        if _column(conn, "settings", "large_files_enabled") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS large_files_enabled INTEGER NOT NULL DEFAULT 0")
        # How many free large downloads this person had left when the row was last written, and which week that
        # was (its Monday): one more is added for every Monday since (_FREE_NOW, 3.1.0). Below zero: next
        # week's is used already.
        if _column(conn, "settings", "large_free_left") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS large_free_left INTEGER")
        if _column(conn, "settings", "large_free_week") is None:
            conn.execute("ALTER TABLE settings ADD COLUMN IF NOT EXISTS large_free_week DATE")
        # Which large files a person has had (3.1.0), so that the same link sent again takes nothing: the post as a
        # keyed hash (sent_files.refresh_key), as in sent_files, and the day it was last sent to them.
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
        # (large_files.FREE_WEEK_MB). Nothing about who.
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
        # Each safe to re-run on an existing table, and each runs only when it is
        # needed (see _column): username for tables made from 2.2.0 to 3.0.0, which
        # sealed it in username_sealed (unseal.py opens those); amount_stars widened, since some fiat currencies' minor-unit
        # amounts can exceed a plain INTEGER's range; currency for bots migrating
        # from Stars-only donations (see shared_features.py's FIAT_CURRENCIES).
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
        # How many times this person has ever been shown the nudge. The
        # cadence is a schedule that runs out rather than a loop (see
        # DONATION_STEPS in shared_features.py), and this is the step counter
        # it reads. Safe to re-run on an existing table.
        if _column(conn, "donation_prompts", "times_shown") is None:
            conn.execute("ALTER TABLE donation_prompts ADD COLUMN IF NOT EXISTS times_shown INTEGER NOT NULL DEFAULT 0")
        # Set only when DONATION_PIN is on: the message this bot pinned, so
        # it can be unpinned again when they donate or when a newer nudge
        # replaces it.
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
        #
        # In the database rather than in memory, which is the opposite choice
        # to the per-minute update ceiling in shared_features.py, and for the
        # opposite reason: that one is defending the process against a burst,
        # so forgetting it on a redeploy costs nothing. This one is a share
        # of a day, and a limit that resets with every release is not a limit -- it would hand the heaviest user a fresh allowance on
        # every deploy, which is several a day when anything is being worked
        # on.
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
        #
        # Kept in the database rather than in memory alone so a redeploy does
        # not go back to hammering a service that has been dead for a week --
        # a container that restarts with every release would otherwise
        # re-learn the same lesson from scratch, at a user's expense, several
        # times a day. See resolvers.py.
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
        # Telegram's file ids for what this bot has sent, so the same post can be
        # sent again without being downloaded again (sent_files.py has the whole
        # argument). The row holds nothing about people: the key is a keyed hash of
        # the post, not the post and not the person; the day is a day, not a moment.
        #
        # 2.2.0 keeps it compact (sent_files.py says how and why): a 16-byte key,
        # the ids as bytes, room on each page for the daily "used" mark. A table
        # from 2.1.x has a hex text key and JSON ids, and other keys (2.2.0 names a
        # post by its identity, STORE_VERSION 2), so none of its rows could be
        # found again: it is a cache, and it is dropped and made anew -- what it
        # held costs one more download of each post, once.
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
        # A large file's size in bytes (3.1.0): what its price is counted from when it is sent again.
        # NULL: an ordinary delivery, free.
        if _column(conn, "sent_files", "large_bytes") is None:
            conn.execute("ALTER TABLE sent_files ADD COLUMN IF NOT EXISTS large_bytes BIGINT")
        # When a post was last fetched again with /refresh (since 3.1.0,
        # 2026-12-18), so that it is refetched at most once a day, whoever asks.
        # The key is a keyed hash of the post (sent_files.refresh_key), as in
        # sent_files: no link, no person. Rows go after REFRESH_KEEP_DAYS.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS refreshed_posts (
                post_key     UUID PRIMARY KEY,
                refreshed_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        # A group chat's settings (groups.py), as JSON so a setting added later
        # needs no new column. Keyed by the group's chat id; about people it
        # holds only the id of whoever added the bot (`added_by`).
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


# ---------- group chats (groups.py) ----------
#
# The stored settings of a group, as stored (groups.normalize makes them whole),
# or None for a group that never changed any.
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


# When this chat turned the copyright note off (2.2.1), or None while it is on. The table is kept apart
# from `settings`, whose ids are people the bot may message unprompted (list_all_users): a group id
# there would put the group into a broadcast. MumuCombined 2.2.1 made the same table, so a choice made
# there carries over.
def get_copyright_note_off(chat_id: int) -> "str | None":
    with pooled_read() as conn:
        row = conn.execute("SELECT turned_off_at FROM copyright_note_off WHERE chat_id = %s",
                           (chat_id,)).fetchone()
        return row[0] if row else None


# Turn the note off for a chat, recording who confirmed it and when; or back on, which deletes the row.
# erase_user deletes a person's own chat's row and every group row they confirmed, so the note comes back
# there; move_group_settings moves a group's row with its settings, and forget_group deletes it.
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


# The channels the bot is in (channels.py: their rows here are marked kind "channel"), the
# most recently changed first.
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


# ---------- /status active-user tracking ----------
#
# One row per user per flush window -- see shared_features.py's
# track_activity, which buffers them. Sent as a single statement whatever
# the batch size: both readers of this table are COUNT(DISTINCT user_id)
# over a time window, so nothing depends on a row per update.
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


# Everyone with activity since `since`. Used by the family bus for an
# aimed broadcast -- see BROADCAST_ACTIVE_DAYS in family_link.py.
def active_user_ids_since(since) -> list[int]:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT DISTINCT user_id FROM activity_events WHERE occurred_at >= %s",
            (since,),
        )
        return [row[0] for row in cur.fetchall()]


# Everyone this bot could send an unprompted message to.
#
# The union of two tables because neither is the whole answer on its own:
# settings has a row per person who has ever picked a setting and is never
# pruned, while activity_events reaches people who only ever used the bot
# without changing anything -- but is pruned at ACTIVITY_RETENTION_DAYS.
# Together they are "everyone the bot still knows about", which is the honest
# scope of a broadcast.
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
        # default: caption ON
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
#
# Defaults to False for everyone who has never said otherwise: a
# compressed video plays in the chat, and a file has to be downloaded
# first, so the quality is only worth having when it was asked for.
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


# Whether this person has switched on downloads over the free ceiling,
# which cost credit. Off for everyone who has never said otherwise.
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


# ---- Free large downloads (3.1.0) ----
# The Monday this week began on, in UTC: `weekly` more are given then.
_THIS_WEEK = "date_trunc('week', now() AT TIME ZONE 'UTC')::date"
# How many this person has now: what was left when the row was last written, and `weekly` more for every Monday
# since, never more than `most` at a time (the operator, 2026-12-25: one that is not used moves on to the next
# week, twice at most, so three at a time). Nobody's row yet: this week's.
_FREE_NOW = (f"CASE WHEN settings.large_free_left IS NULL THEN %(weekly)s ELSE least(%(most)s, settings.large_free_left"
             f" + %(weekly)s * (({_THIS_WEEK} - settings.large_free_week) / 7)) END")


# Take one of this person's free large downloads: how many are left after it, or None when there is none.
# Taken before the fetch, so two at once cannot both be the last one, and given back (give_back_free_large)
# when nothing was delivered.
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


# One free download so large that it takes a second one with it; without one left, next week's. How many are
# left after it: below zero when it was next week's.
def take_another_free_large(user_id: int, weekly: int, most: int) -> int:
    return _add_free_large(user_id, weekly, most, -1)


def give_back_free_large(user_id: int, weekly: int, most: int, count: int = 1) -> None:
    _add_free_large(user_id, weekly, most, count)


def free_large_left(user_id: int, weekly: int, most: int) -> int:
    with pooled_read() as conn:
        row = conn.execute(f"SELECT {_FREE_NOW} FROM settings WHERE user_id = %(user)s",
                           {"user": user_id, "weekly": weekly, "most": most}).fetchone()
    return max(0, row[0] if row else weekly)


# ---- The same link sent again takes nothing (3.1.0) ----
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


# None means the user hasn't picked a language yet (no row, or a row
# with caption prefs but no language set).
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


# ---------- Telegram Stars ledger (this bot's /donate only) ----------
#
# amount_stars is in the currency's smallest unit for fiat currencies
# (see shared_features.py's FIAT_CURRENCIES), or a plain Stars count for
# the default currency="XTR".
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


# ---------- donation-reminder cooldown ----------
#
# Increments this user's action counter and returns everything the nudge
# decision needs: (actions since the last nudge, when it was last shown,
# how many times it has ever been shown, has this person ever donated).
#
# One statement. This runs on the success path of every completed action --
# every finished pack, every conversion, every download -- so it is one of
# the hottest writes in the family, and the database is on another
# continent. The donation check used to be two round trips and the "have
# they already given" question would have made it three.
#
# `times_shown` is what turns the cadence from "every N actions forever"
# into a schedule that runs out: see DONATION_STEPS in shared_features.py.
# The paid check is what stops the bot thanking somebody by asking them
# again.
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


# Zeroes the action counter, stamps 'last_shown_at' and counts the
# showing -- call right after actually showing the nudge, not on every
# check.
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


# ---------- how much of the day one person may have ----------
# This is the one bot in the family whose work costs real money and real
# time: a fetch out to a site that would rather not be fetched from, an
# ffmpeg mux, and an upload back through Telegram. MAX_CONCURRENT_DOWNLOADS
# caps how many run at once, which protects the container -- but two slots
# shared by everybody is not the same thing as a fair share of them, and one
# person pasting a playlist of links holds both for as long as they keep
# pasting. Everyone else waits behind them, and the bot looks broken to
# people who did nothing wrong.
#
# So: a rolling hour and a rolling day, per person, counted in the database.
# The numbers are set where somebody using the bot the way it is meant to be
# used never meets them -- the ceiling is for the loop, not for the
# enthusiast -- and they are rolling windows rather than a reset at midnight,
# because a reset at midnight is an invitation to queue up against it.
#
# Donors get a larger share. Not a different bot and not a queue-jump: the
# same bot with the ceiling moved, which is the honest version of paying for
# something whose cost is a fetch and an encode. A single donation of any
# size counts, forever -- billing anybody monthly for this would cost more to
# run than it collects.
DOWNLOADS_PER_HOUR = int(os.environ.get("DBOT_DOWNLOADS_PER_HOUR", "12"))
DOWNLOADS_PER_DAY = int(os.environ.get("DBOT_DOWNLOADS_PER_DAY", "40"))
DONOR_MULTIPLIER = float(os.environ.get("DBOT_DONOR_MULTIPLIER", "4"))
DOWNLOAD_RETENTION_DAYS = int(os.environ.get("DBOT_DOWNLOAD_RETENTION_DAYS", "2"))


# What this person has left, and when the next one frees up.
#
# One query for all of it: how many downloads in the last hour, how many in
# the last day, when the oldest of each window falls out, and whether this
# person has ever donated. Called once per link, on a database that is a
# long way from the container, so it is one round trip rather than four.
#
# Returns a dict with:
#   allowed    -- may they start one now
#   scope      -- "hour" or "day", which ceiling stopped them
#   wait_min   -- whole minutes until the next one frees up
#   hour/day   -- how many they have used
#   hour_max/day_max -- their ceilings, donor multiplier already applied
#   donor      -- whether the larger ceiling is in force (`premium`: they have donated in another of the bots)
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

    # The day is checked first: being told "about 40 minutes" when the real
    # answer is nine hours is worse than not being told at all.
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


# Counted when a download is STARTED, not when it succeeds. A fetch that
# fails still cost the fetch, and counting only successes would make a
# string of failures free -- which is the cheapest way to keep the bot
# busy.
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


# ---------- housekeeping ----------
# activity_events is append-only and powers nothing older than the retention
# window below (/status counts the last hour and since-start, ManagerBot's
# /users the last N hours). Left alone it is the one table in this schema that
# grows without limit, which on a metered database is a bill that only ever
# goes up. family_link.py's housekeeping job calls this.
ACTIVITY_RETENTION_DAYS = int(os.environ.get("ACTIVITY_RETENTION_DAYS", "90"))


# ---------- download provider health (resolvers.py) ----------
#
# Everything known at startup. Returns plain dicts so resolvers.py does
# not have to know what a psycopg row looks like.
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
#
# One statement for the whole batch, on a timer, rather than a write per
# download -- the same bargain activity_events makes, and for the same
# reason: this is advice about which provider to try first, not user data,
# and it is not worth a round trip each time somebody pastes a link.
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


# ---------- Telegram file ids of what was sent (sent_files.py) ----------
#
# A whole number of days, `default` when it is unset, unreadable or under 1:
# a typo here must not stop the bot starting, and 0 must not delete every row.
def _days_from_env(name: str, default: int) -> int:
    try:
        days = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return days if days >= 1 else default


# Rows nobody has used for this long are deleted by prune_old_data.
SENT_FILES_KEEP_DAYS = _days_from_env("DBOT_FILEID_KEEP_DAYS", 90)


# (items bytes, confirmed_at, last_used, large_bytes) of this post's row, or None. `post_key`
# is the UUID sent_files.post_key gives. A read: any error is the caller's to treat
# as "no row".
def sent_files_get(post_key):
    with pooled_read() as conn:
        row = conn.execute(
            "SELECT items, confirmed_at, last_used, large_bytes FROM sent_files WHERE post_key = %s",
            (post_key,),
        ).fetchone()
    return (bytes(row[0]), row[1], row[2], row[3]) if row else None


# "Today" for the file-id store is the UTC date on both sides: sent_files.py compares what it reads
# with its own UTC clock, while the database's own date follows the session's time zone (UTC on
# Supabase, the laptop's zone on a local Postgres), so around midnight a row stored today could
# read as yesterday's, or the other way round.
#
# Store a delivery: the ids, seen public now, used today. Replaces what was there.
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


# The row was used today. confirmed_at stays: only a fetch or a lookup proves
# that the post is still public. A row already marked today is left alone: in
# Postgres an UPDATE that changes nothing still writes a new version of the row,
# which for a post sent to many people a day was one dead row per delivery.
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


# ---------- /refresh, once a day per post ----------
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


# Returns how many rows were removed. Safe to run at any time.
def prune_old_data() -> int:
    with pooled() as conn:
        cur = conn.execute(
            "DELETE FROM activity_events WHERE occurred_at < now() - make_interval(days => %s)",
            (ACTIVITY_RETENTION_DAYS,),
        )
        removed = cur.rowcount
        # The quota only ever looks back a day; anything older is history
        # nobody reads. Kept DOWNLOAD_RETENTION_DAYS (2 by default), which is
        # what /privacy and LEGAL.md promise.
        cur = conn.execute(
            "DELETE FROM download_events WHERE occurred_at < now() - make_interval(days => %s)",
            (DOWNLOAD_RETENTION_DAYS,),
        )
        removed += cur.rowcount
        # File ids nobody has used for DBOT_FILEID_KEEP_DAYS. A row that is used is
        # touched at most once a day (a date, not a moment), so "unused for N days"
        # is exact to the day.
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


# ---------- erasing one person, on request ----------
# What /deletemydata reaches -- see shared_features.py, which owns the
# command and the confirmation. Everything in this schema that is about one
# person goes, in a single transaction, with one deliberate exception.
#
# The Stars ledger keeps its rows. A donation is a payment, and a payment
# record has to outlive the payer asking to be forgotten: it is what a refund
# is issued against and what the totals are counted from. The username is
# cleared, since it is the one free-text identifier on the row; the numeric
# id stays, because without it a refund cannot be sent to anybody. The
# privacy notice says so rather than implying the erase is total.
#
# Returns how many rows were removed. Blocking; call through
# asyncio.to_thread.
#
# download_events goes with the rest. It is the daily allowance's memory,
# so erasing it hands this person a fresh allowance -- which is the right
# trade: a per-user counter that survives the user asking to be forgotten
# is a record of their behaviour, and the allowance exists to stop one
# person costing the bot a fortune in a day, not to punish anybody across
# weeks.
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


# ---------- admin: full database export ----------
#
# Exports every table in this bot's own schema to one CSV per table,
# zipped together -- this bot's data only, never a sibling's. Deliberately not pg_dump-based -- that binary
# isn't guaranteed to exist wherever this bot ends up hosted, while this
# only needs the psycopg connection already used everywhere else here.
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
