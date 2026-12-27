# Postgres layer for ConvertBot -- these tables are this bot's alone.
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
        # NULL: no language picked yet.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id BIGINT PRIMARY KEY,
                language TEXT
            )
            """
        )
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
        # A paid conversion that is running.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversions_in_flight (
                job_id TEXT PRIMARY KEY,
                user_id BIGINT NOT NULL,
                chat_id BIGINT NOT NULL,
                price INTEGER NOT NULL,
                lang TEXT,
                pair TEXT,
                owner TEXT NOT NULL,
                touched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                recovered BOOLEAN NOT NULL DEFAULT false
            )
            """
        )
        conn.commit()


# ---- paid conversions in flight ----
# One row per paid conversion while it runs.
def hold_conversion(job_id: str, user_id: int, chat_id: int, price: int, lang: str | None,
                    pair: str, owner: str) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO conversions_in_flight (job_id, user_id, chat_id, price, lang, pair, owner) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (job_id) DO NOTHING",
            (job_id, user_id, chat_id, price, lang, pair, owner),
        )
        conn.commit()


def touch_conversions(owner: str) -> int:
    with pooled() as conn:
        cur = conn.execute(
            "UPDATE conversions_in_flight SET touched_at = now() WHERE owner = %s AND NOT recovered",
            (owner,),
        )
        conn.commit()
    return cur.rowcount or 0


# The conversion ended here.
def release_conversion(job_id: str) -> str:
    with pooled() as conn:
        row = conn.execute(
            "DELETE FROM conversions_in_flight WHERE job_id = %s RETURNING recovered", (job_id,),
        ).fetchone()
        conn.commit()
    if row is None:
        return "absent"
    return "recovered" if row[0] else "held"


# Rows of processes that stopped stamping them, claimed for refunding.
def claim_orphaned_conversions(owner: str, stale_seconds: int) -> list[dict]:
    with pooled() as conn:
        rows = conn.execute(
            "UPDATE conversions_in_flight SET recovered = true, touched_at = now() "
            "WHERE NOT recovered AND owner <> %s "
            "AND touched_at < now() - make_interval(secs => %s) "
            "RETURNING job_id, user_id, chat_id, price, lang, pair",
            (owner, stale_seconds),
        ).fetchall()
        conn.commit()
    return [dict(zip(("job_id", "user_id", "chat_id", "price", "lang", "pair"), row)) for row in rows]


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
            "SELECT user_id FROM user_settings "
            "UNION "
            "SELECT DISTINCT user_id FROM activity_events"
        )
        return [int(r[0]) for r in cur.fetchall()]


# None means the user hasn't picked a language yet (no row).
def get_user_language(user_id: int) -> str | None:
    with pooled_read() as conn:
        cur = conn.execute("SELECT language FROM user_settings WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        return row[0] if row else None


def set_user_language(user_id: int, language: str) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO user_settings (user_id, language) VALUES (%s, %s)
            ON CONFLICT (user_id) DO UPDATE SET language = excluded.language
            """,
            (user_id, language),
        )
        conn.commit()


# ---- Telegram Stars ledger (file converter + /donate payments) ----
# Every conversion that isn't free gets a row the moment the invoice is sent (status "invoiced").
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


def get_star_transaction(payload: str) -> dict | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT user_id, username, amount_stars, item, status, payload, charge_id, created_at"
            " FROM star_transactions WHERE payload = %s",
            (payload,),
        )
        row = cur.fetchone()
        if not row:
            return None
        keys = ["user_id", "username", "amount_stars", "item", "status", "payload", "charge_id", "created_at"]
        return dict(zip(keys, row))


# (total Stars actually paid, most recent transactions) for /mystars.
def get_user_star_summary(user_id: int, limit: int = 20) -> tuple[int, list[dict]]:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT COALESCE(SUM(amount_stars), 0) FROM star_transactions "
            "WHERE user_id = %s AND status = 'paid' AND currency = 'XTR'",
            (user_id,),
        )
        total = cur.fetchone()[0]
        cur = conn.execute(
            """
            SELECT amount_stars, item, status, currency, created_at FROM star_transactions
            WHERE user_id = %s ORDER BY created_at DESC LIMIT %s
            """,
            (user_id, limit),
        )
        history = [
            {"amount_stars": r[0], "item": r[1], "status": r[2], "currency": r[3], "created_at": r[4]}
            for r in cur.fetchall()
        ]
        return total, history


# Everything the operator-only /stars command prints: global totals plus the most recent transactions.
def get_star_ledger(limit: int = 20) -> tuple[dict, list[dict]]:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT
                COALESCE(SUM(amount_stars) FILTER (WHERE status = 'paid'), 0),
                COUNT(*) FILTER (WHERE status = 'paid'),
                COALESCE(SUM(amount_stars) FILTER (WHERE status = 'refunded'), 0),
                COUNT(*) FILTER (WHERE status = 'refunded'),
                COUNT(*) FILTER (WHERE status = 'free'),
                COUNT(DISTINCT user_id) FILTER (WHERE status = 'paid')
            FROM star_transactions WHERE currency = 'XTR'
            """
        )
        paid_total, paid_count, refunded_total, refunded_count, free_count, paying_users = cur.fetchone()
        summary = {
            "paid_total": paid_total,
            "paid_count": paid_count,
            "refunded_total": refunded_total,
            "refunded_count": refunded_count,
            "free_count": free_count,
            "paying_users": paying_users,
        }
        cur = conn.execute(
            """
            SELECT user_id, username, amount_stars, item, status, currency, created_at
            FROM star_transactions ORDER BY created_at DESC LIMIT %s
            """,
            (limit,),
        )
        recent = [
            {
                "user_id": r[0], "username": r[1], "amount_stars": r[2],
                "item": r[3], "status": r[4], "currency": r[5], "created_at": r[6],
            }
            for r in cur.fetchall()
        ]
        return summary, recent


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
        cur = conn.execute(
            "DELETE FROM conversions_in_flight WHERE (recovered AND touched_at < now() - interval '1 day') "
            "OR touched_at < now() - interval '2 days'"
        )
        removed += cur.rowcount or 0
        conn.commit()
    return removed


# ---- erasing one person, on request ----
# What /deletemydata reaches -- see shared_features.py, which owns the command and the confirmation. Blocking; call
# through asyncio.to_thread.
def erase_user(user_id: int) -> int:
    removed = 0
    with pooled() as conn:
        for table in ("user_settings", "donation_prompts", "activity_events", "conversions_in_flight"):
            cur = conn.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))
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
