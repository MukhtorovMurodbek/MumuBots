# Postgres layer for ManagerBot. Read-only across other bots' schemas, deliberately -- ManagerBot never writes into a
# bot's own tables.
import logging
import os
from contextlib import closing
from datetime import datetime, timedelta, timezone


import redact
from database import (
    check_database_url, connect, DATABASE_URL, DB_SCHEMA, ensure_schema, pooled, pooled_read,
)


FAMILY_SCHEMA = "family"


# Only ManagerBot's own tables.
def init_db(dsn: str = DATABASE_URL) -> None:
    for _problem in check_database_url(dsn):
        logging.getLogger(__name__).warning("%s", _problem)
    # A plain connection, so another database can be given.
    ensure_schema(dsn)
    with closing(connect(dsn)) as conn:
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
        conn.commit()


# ---- this bot's own activity (mirrors every other bot's db.py) ----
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
            "SELECT COUNT(DISTINCT user_id) FROM activity_events WHERE occurred_at >= %s", (since,)
        )
        return cur.fetchone()[0]


# ---- family.heartbeats ----
# Everyone with activity since `since`.
def active_user_ids_since(since) -> list[int]:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT DISTINCT user_id FROM activity_events WHERE occurred_at >= %s",
            (since,),
        )
        return [row[0] for row in cur.fetchall()]


def all_heartbeats() -> list[dict]:
    with pooled_read() as conn:
        cur = conn.execute(
            f"""
            SELECT bot_id, display_name, host, version, pid, db_schema,
                   started_at, last_seen, error_count,
                   to_jsonb(h) ->> 'commands' AS commands,
                   to_jsonb(h) ->> 'release' AS release,
                   EXTRACT(EPOCH FROM (now() - last_seen))::int AS seconds_ago
            FROM {FAMILY_SCHEMA}.heartbeats h ORDER BY bot_id
            """
        )
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# One bot's row, or None if it has never been seen.
def heartbeat_of(bot_id: str) -> dict | None:
    with pooled_read() as conn:
        cur = conn.execute(
            f"""
            SELECT bot_id, display_name, host, version, pid, db_schema,
                   started_at, last_seen, error_count,
                   to_jsonb(h) ->> 'commands' AS commands,
                   to_jsonb(h) ->> 'release' AS release,
                   EXTRACT(EPOCH FROM (now() - last_seen))::int AS seconds_ago
            FROM {FAMILY_SCHEMA}.heartbeats h WHERE bot_id = %s
            """,
            (bot_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return dict(zip([d.name for d in cur.description], row))


# ---- family.bot_state (edge-triggered up/down alerting) ----
def get_known_state() -> dict[str, bool]:
    with pooled_read() as conn:
        cur = conn.execute(f"SELECT bot_id, is_up FROM {FAMILY_SCHEMA}.bot_state")
        return {row[0]: row[1] for row in cur.fetchall()}


def set_known_state(bot_id: str, is_up: bool) -> None:
    with pooled() as conn:
        conn.execute(
            f"""
            INSERT INTO {FAMILY_SCHEMA}.bot_state (bot_id, is_up, changed_at)
            VALUES (%s, %s, now())
            ON CONFLICT (bot_id) DO UPDATE SET is_up = excluded.is_up, changed_at = now()
            """,
            (bot_id, is_up),
        )
        conn.commit()


# ---- family.events ----
# Claims and returns them in one statement, so a ManagerBot that gets restarted mid-DM doesn't re-send the whole
# backlog.
def take_unnotified_events(limit: int = 20) -> list[dict]:
    with pooled() as conn:
        cur = conn.execute(
            f"""
            UPDATE {FAMILY_SCHEMA}.events SET notified = TRUE
            WHERE id IN (
                SELECT id FROM {FAMILY_SCHEMA}.events WHERE notified = FALSE
                ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED
            )
            RETURNING id, bot_id, level, kind, message, details, occurred_at
            """,
            (limit,),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        conn.commit()
        return rows


def recent_events(limit: int = 15, bot_id: str | None = None) -> list[dict]:
    sql = (
        f"SELECT bot_id, level, kind, message, occurred_at FROM {FAMILY_SCHEMA}.events "
        + ("WHERE bot_id = %s " if bot_id else "")
        + "ORDER BY id DESC LIMIT %s"
    )
    params = (bot_id, limit) if bot_id else (limit,)
    with pooled_read() as conn:
        cur = conn.execute(sql, params)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# ManagerBot's own events go in already marked as notified.
def log_event(bot_id: str, level: str, kind: str, message: str) -> None:
    with pooled() as conn:
        conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.events (bot_id, level, kind, message, notified) "
            f"VALUES (%s, %s, %s, %s, TRUE)",
            (bot_id, level, kind, redact.redact(message)[:4000]),
        )
        conn.commit()


# ---- family.commands ----
# Queue one command for a bot to pick up.
def queue_command(target_bot: str, command: str, args: str, requested_by: int,
                  reply_chat_id: int) -> int:
    with pooled() as conn:
        cur = conn.execute(
            f"""
            INSERT INTO {FAMILY_SCHEMA}.commands (target_bot, command, args, requested_by, reply_chat_id)
            VALUES (%s, %s, %s, %s, %s) RETURNING id
            """,
            (target_bot, command, args, requested_by, reply_chat_id),
        )
        command_id = cur.fetchone()[0]
        conn.commit()
    # One choke point for every /ping, /run, /broadcast.
    try:
        import family_link
        family_link.mark_bus_active()
    except Exception:
        logging.getLogger(__name__).debug("Could not mark the family bus active", exc_info=True)
    return command_id


def take_finished_commands(limit: int = 5) -> list[dict]:
    with pooled() as conn:
        cur = conn.execute(
            f"""
            UPDATE {FAMILY_SCHEMA}.commands SET delivered = TRUE
            WHERE id IN (
                SELECT id FROM {FAMILY_SCHEMA}.commands
                WHERE delivered = FALSE AND status IN ('done', 'failed', 'timeout')
                ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED
            )
            RETURNING id, target_bot, command, args, reply_chat_id, status, ok, output,
                      file_name, file_bytes, created_at, claimed_at, finished_at,
                      clock_timestamp() AS taken_at
            """,
            (limit,),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        conn.commit()
        return rows


# A command aimed at a bot that is down never gets claimed.
def expire_stale_commands(after_seconds: int) -> list[dict]:
    with pooled() as conn:
        cur = conn.execute(
            f"""
            UPDATE {FAMILY_SCHEMA}.commands
            SET status = 'timeout', ok = FALSE, finished_at = now(),
                output = 'No answer -- that bot did not pick the command up. It is probably down.'
            WHERE status IN ('pending', 'running')
              AND created_at < now() - make_interval(secs => %s)
            RETURNING id, target_bot, command
            """,
            (after_seconds,),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        conn.commit()
        return rows


# ---- family.settings (ManagerBot's own toggles) ----
def get_setting(key: str, default: str | None = None) -> str | None:
    with pooled_read() as conn:
        cur = conn.execute(f"SELECT value FROM {FAMILY_SCHEMA}.settings WHERE key = %s", (key,))
        row = cur.fetchone()
        return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    with pooled() as conn:
        conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.settings (key, value) VALUES (%s, %s) "
            f"ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()


# ---- cross-schema reads (the whole point of one shared database) ----
# Which of these schemas actually have this table yet.
def _existing_tables(conn, schemas: list[str], table: str) -> set[str]:
    cur = conn.execute(
        "SELECT table_schema FROM information_schema.tables "
        "WHERE table_schema = ANY(%s) AND table_name = %s",
        (schemas, table),
    )
    return {row[0] for row in cur.fetchall()}


# {schema: (active since `since`, all-time known)} for every schema that has an activity_events table. A schema missing
# from the result has never been created -- worth showing differently from a real zero.
def active_users_by_schema(schemas: list[str], since, include_known: bool = False) -> dict[str, tuple]:
    if not schemas:
        return {}
    with pooled_read() as conn:
        present = sorted(_existing_tables(conn, schemas, "activity_events"))
        if not present:
            return {}
        known_expr = "COUNT(DISTINCT user_id)" if include_known else "0"
        union = " UNION ALL ".join(
            f'''SELECT %s AS schema_name,
                       COUNT(DISTINCT user_id) FILTER (WHERE occurred_at >= %s) AS active,
                       {known_expr} AS known
                FROM "{schema}".activity_events'''
            for schema in present
        )
        params: list = []
        for schema in present:
            params += [schema, since]
        cur = conn.execute(union, params)
        return {row[0]: (row[1], row[2]) for row in cur.fetchall()}


# {schema: [(currency, paid transactions, total amount), ...]}.
def donations_by_schema(schemas: list[str]) -> dict[str, list[tuple[str, int, int]]]:
    if not schemas:
        return {}
    with pooled_read() as conn:
        present = sorted(_existing_tables(conn, schemas, "star_transactions"))
        if not present:
            return {}
        union = " UNION ALL ".join(
            f'''SELECT %s AS schema_name, currency, COUNT(*), COALESCE(SUM(amount_stars), 0)
                FROM "{schema}".star_transactions WHERE status = 'paid'
                GROUP BY currency'''
            for schema in present
        )
        cur = conn.execute(union, list(present))
        out: dict[str, list[tuple[str, int, int]]] = {}
        for schema_name, currency, count, total in cur.fetchall():
            out.setdefault(schema_name, []).append((currency, count, total))
        for rows in out.values():
            rows.sort()
        return out


# Where each bot keeps a row per person, besides activity_events.
PEOPLE_TABLES = ("activity_events", "user_settings", "settings")


# How many different people have used any of these bots.
def unique_people(schemas: list[str]) -> int:
    if not schemas:
        return 0
    # here, not above: a circular import
    import family_link
    not_people = set(family_link._GIFT_NOT_PEOPLE)
    with pooled_read() as conn:
        found = []
        for table in PEOPLE_TABLES:
            found += [(schema, table) for schema in sorted(_existing_tables(conn, schemas, table))]
        if not found:
            return 0
        # A table that goes by one of these names is only a list of people if it has a user_id column (a bot's settings
        # could be a key/value table).
        with_user_id = {tuple(row) for row in conn.execute(
            "SELECT table_schema, table_name FROM information_schema.columns "
            "WHERE table_schema = ANY(%s) AND table_name = ANY(%s) AND column_name = 'user_id'",
            (schemas, list(PEOPLE_TABLES)),
        ).fetchall()}
        parts = [f'SELECT user_id FROM "{schema}".{table}'
                 for schema, table in found if (schema, table) in with_user_id]
        people: set = set()
        if parts:
            # UNION, not UNION ALL: a person in two bots comes back once (and the set below would hold them once
            # anyway).
            people = {row[0] for row in conn.execute(
                "SELECT user_id FROM (" + " UNION ".join(parts) + ") AS everyone "
                "WHERE user_id > 0 AND user_id <> ALL(%s)",
                (sorted(not_people),),
            ).fetchall()}
        return len(people)


# Unique people per bot. activity_events keeps who used a bot for ACTIVITY_RETENTION_DAYS.
PEOPLE_COUNTS = f"{FAMILY_SCHEMA}.people_counts"
EVERYONE = "*"
# A day (or month) is counted this long after it ends, when every bot has flushed its activity.
FINAL_AFTER = timedelta(hours=1)
DAY, MONTH = "day", "month"


def _ensure_people_counts(conn) -> None:
    conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{FAMILY_SCHEMA}"')
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {PEOPLE_COUNTS} (
            period TEXT NOT NULL CHECK (period IN ('day', 'month')),
            start DATE NOT NULL,
            bot TEXT NOT NULL,
            people INTEGER NOT NULL,
            PRIMARY KEY (period, start, bot)
        )
        """
    )
    conn.execute(f"DROP TABLE IF EXISTS {FAMILY_SCHEMA}.people_by_day")


# The oldest UTC day activity_events still holds whole.
def first_exact_day(now=None):
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=ACTIVITY_RETENTION_DAYS)).date() + timedelta(days=1)


def _midnight(day) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)


def _next_month(day):
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


# {day: {bot id or "*": set of people}} from first_day to last_day, both included, in memory only.
def _active_by_day(conn, bots: "list[tuple[str, str]]", everyone: "list[str]", first_day, last_day) -> dict:
    import family_link
    schemas = sorted({schema for _, schema in bots} | set(everyone))
    present = _existing_tables(conn, schemas, "activity_events")
    not_people = set(family_link._GIFT_NOT_PEOPLE)
    found: dict = {}
    for schema in sorted(present):
        seen = conn.execute(
            "SELECT DISTINCT (occurred_at AT TIME ZONE 'UTC')::date, user_id "
            f'FROM "{schema}".activity_events WHERE occurred_at >= %s AND occurred_at < %s',
            (_midnight(first_day), _midnight(last_day + timedelta(days=1))),
        ).fetchall()
        owners = [bot_id for bot_id, bot_schema in bots if bot_schema == schema]
        for day, user_id in seen:
            on_day = found.setdefault(day, {})
            for bot_id in owners:
                on_day.setdefault(bot_id, set()).add(user_id)
            if schema in everyone and user_id > 0 and user_id not in not_people:
                on_day.setdefault(EVERYONE, set()).add(user_id)
    return found


# (unique people across `schemas` with activity since `since`, whether that is complete).
def people_since(schemas: "list[str]", since) -> "tuple[int, bool]":
    import family_link
    if not schemas:
        return 0, True
    not_people = set(family_link._GIFT_NOT_PEOPLE)
    people: set = set()
    with pooled_read() as conn:
        for schema in sorted(_existing_tables(conn, schemas, "activity_events")):
            seen = {row[0] for row in conn.execute(
                f'SELECT DISTINCT user_id FROM "{schema}".activity_events WHERE occurred_at >= %s',
                (since,),
            ).fetchall()}
            people |= {u for u in seen if u > 0 and u not in not_people}
    return len(people), True


def _counts(by_day: dict, days) -> dict:
    union: dict = {}
    for day in days:
        for bot_id, people in by_day.get(day, {}).items():
            union.setdefault(bot_id, set()).update(people)
    return {bot_id: len(people) for bot_id, people in union.items()}


# Exact unique people per bot (and "*") from first_day to last_day, both included.
def people_live(bots: "list[tuple[str, str]]", everyone: "list[str]", first_day, last_day) -> dict:
    with pooled_read() as conn:
        by_day = _active_by_day(conn, bots, everyone, first_day, last_day)
    return _counts(by_day, [first_day + timedelta(days=n) for n in range((last_day - first_day).days + 1)])


# Write the count of every day and month that is over and still wholly inside the activity window but not written yet.
def record_people_counts(bots: "list[tuple[str, str]]", everyone: "list[str]", now=None) -> int:
    now = now or datetime.now(timezone.utc)
    first = first_exact_day(now)
    wanted = []
    day = first
    while _midnight(day + timedelta(days=1)) + FINAL_AFTER <= now:
        wanted.append((DAY, day, day))
        day += timedelta(days=1)
    month = first if first.day == 1 else _next_month(first)
    while _midnight(_next_month(month)) + FINAL_AFTER <= now:
        wanted.append((MONTH, month, _next_month(month) - timedelta(days=1)))
        month = _next_month(month)
    if not wanted:
        return 0
    with pooled() as conn:
        _ensure_people_counts(conn)
        conn.commit()
        done = {(period, start) for period, start in conn.execute(
            f"SELECT DISTINCT period, start FROM {PEOPLE_COUNTS} WHERE start >= %s", (first,)).fetchall()}
        wanted = [w for w in wanted if (w[0], w[1]) not in done]
        if not wanted:
            return 0
        by_day = _active_by_day(conn, bots, everyone, min(w[1] for w in wanted), max(w[2] for w in wanted))
        rows = []
        for period, start, last in wanted:
            counts = _counts(by_day, [start + timedelta(days=n) for n in range((last - start).days + 1)])
            for bot_id in [bot_id for bot_id, _ in bots] + [EVERYONE]:
                rows.append((period, start, bot_id, counts.get(bot_id, 0)))
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO {PEOPLE_COUNTS} (period, start, bot, people) VALUES (%s, %s, %s, %s) "
                f"ON CONFLICT (period, start, bot) DO NOTHING",
                rows,
            )
        conn.commit()
        return len(wanted)


# {start: {bot id or "*": people}} of the stored counts of `period` starting from first_day to last_day.
def people_stored(period: str, first_day, last_day) -> "dict":
    found: dict = {}
    with pooled_read() as conn:
        if conn.execute("SELECT to_regclass(%s)", (PEOPLE_COUNTS,)).fetchone()[0] is None:
            return found
        for start, bot_id, people in conn.execute(
            f"SELECT start, bot, people FROM {PEOPLE_COUNTS} WHERE period = %s AND start BETWEEN %s AND %s",
            (period, first_day, last_day),
        ):
            found.setdefault(start, {})[bot_id] = people
    return found


# What /sql allows itself, named so ManagerBot's sql help page reads the same numbers.
SQL_TIMEOUT_SECONDS = 10
SQL_MAX_ROWS = 50


# Backs ManagerBot's /sql.
def run_readonly_query(sql: str, limit: int = SQL_MAX_ROWS):
    with pooled() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute(f"SET LOCAL statement_timeout = '{SQL_TIMEOUT_SECONDS}s'")
        cur = conn.execute(sql, prepare=True)
        cols = [d.name for d in cur.description] if cur.description else []
        rows = cur.fetchmany(limit) if cur.description else []
        conn.rollback()
        return cols, rows


# ---- housekeeping ----
# activity_events is append-only and powers nothing older than the retention window below (/status counts the last hour
# and since-start, ManagerBot's /users the last N hours).
ACTIVITY_RETENTION_DAYS = int(os.environ.get("ACTIVITY_RETENTION_DAYS", "90"))


# Returns how many rows were removed.
def prune_old_data() -> int:
    with pooled() as conn:
        cur = conn.execute(
            "DELETE FROM activity_events WHERE occurred_at < now() - make_interval(days => %s)",
            (ACTIVITY_RETENTION_DAYS,),
        )
        removed = cur.rowcount
        conn.commit()
    return removed


# ---- exports ----
# ManagerBot's own schema only.
def dump_database_csv_zip() -> bytes:
    return _dump_schemas([DB_SCHEMA])


# Every schema in the shared database, one folder per schema, one CSV per table.
def dump_family_csv_zip(schemas: list[str]) -> bytes:
    return _dump_schemas(schemas)


# family.commands carries a BYTEA column (a finished /dbdump waiting to be delivered).
def _csv_safe(row: tuple) -> list:
    return [f"<{len(v)} bytes>" if isinstance(v, (bytes, bytearray, memoryview)) else v for v in row]


def _dump_schemas(schemas: list[str]) -> bytes:
    import csv
    import io
    import zipfile

    buf = io.BytesIO()
    with pooled() as conn, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        stamp = datetime.now(timezone.utc).isoformat()
        manifest = [f"# botfamily database export, {stamp}", ""]
        for schema in schemas:
            cur = conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name",
                (schema,),
            )
            tables = [row[0] for row in cur.fetchall()]
            if not tables:
                manifest.append(f"{schema}/ -- no tables")
                continue
            for table in tables:
                cur = conn.execute(f'SELECT * FROM "{schema}"."{table}"')
                columns = [d.name for d in cur.description]
                rows = cur.fetchall()
                out = io.StringIO()
                writer = csv.writer(out)
                writer.writerow(columns)
                writer.writerows(_csv_safe(row) for row in rows)
                zf.writestr(f"{schema}/{table}.csv", out.getvalue())
                manifest.append(f"{schema}/{table}.csv -- {len(rows)} row(s)")
        zf.writestr("MANIFEST.txt", "\n".join(manifest) + "\n")
    return buf.getvalue()


# Everything ManagerBot's /status prints, on one connection.
def status_snapshot(schemas: list[str], since) -> dict:
    with pooled_read() as conn:
        cur = conn.execute(
            f"""
            SELECT bot_id, display_name, host, version, pid, db_schema,
                   started_at, last_seen, error_count, commands,
                   to_jsonb(h) ->> 'release' AS release,
                   EXTRACT(EPOCH FROM (now() - last_seen))::int AS seconds_ago
            FROM {FAMILY_SCHEMA}.heartbeats h ORDER BY bot_id
            """
        )
        cols = [d.name for d in cur.description]
        beats = [dict(zip(cols, row)) for row in cur.fetchall()]

        cur = conn.execute(f"SELECT value FROM {FAMILY_SCHEMA}.settings WHERE key = 'alerts'")
        row = cur.fetchone()
        alerts = row[0] if row else "on"

        cur = conn.execute(
            "SELECT current_database(), pg_size_pretty(pg_database_size(current_database())), "
            "split_part(version(), ' ', 2)"
        )
        name, size, version = cur.fetchone()

        present = sorted(_existing_tables(conn, schemas, "activity_events"))
        active: dict[str, int] = {}
        if present:
            union = " UNION ALL ".join(
                f'''SELECT %s, COUNT(DISTINCT user_id)
                    FROM "{schema}".activity_events WHERE occurred_at >= %s'''
                for schema in present
            )
            params: list = []
            for schema in present:
                params += [schema, since]
            cur = conn.execute(union, params)
            active = {r[0]: r[1] for r in cur.fetchall()}

    return {
        "beats": beats,
        "alerts": alerts,
        "active": active,
        "database": {"name": name, "size": size, "version": version},
    }
