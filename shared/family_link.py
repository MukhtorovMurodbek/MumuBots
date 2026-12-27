# The family bus: how one bot talks to ManagerBot, and how ManagerBot talks back. A monitoring layer must never be able
# to take down the thing it monitors.
from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import re
import socket
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg import sql as pgsql

import db
import lifecycle
import names
import redact

logger = logging.getLogger(__name__)

FAMILY_SCHEMA = "family"

# Bumped with every deployed version.
VERSION = os.environ.get("FAMILY_VERSION", "3.2.0R")

RELEASE = os.environ.get("FAMILY_RELEASE", "3.2.0R")
BUILD = (os.environ.get("FAMILY_BUILD") or os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "")[:7]
LABEL = f"{RELEASE} ({BUILD})" if BUILD else RELEASE

# Rows after this are automatic and carry nothing personal.
_REPORTS_BECAME_AUTOMATIC = datetime(2026, 9, 13, tzinfo=timezone.utc)

HEARTBEAT_SECONDS = int(os.environ.get("FAMILY_HEARTBEAT_SECONDS", "30"))

BUS_POLL_ACTIVE_SECONDS = float(os.environ.get("FAMILY_BUS_POLL_ACTIVE_SECONDS", "1"))
BUS_POLL_IDLE_SECONDS = float(os.environ.get("FAMILY_BUS_POLL_IDLE_SECONDS", "10"))
# ---- How a bot finds out there is a command waiting for it ----
# How often a bot looks for commands from ManagerBot.
BUS_ACTIVE_WINDOW_SECONDS = float(os.environ.get("FAMILY_BUS_ACTIVE_WINDOW_SECONDS", "20"))

# For every job_queue.run_once(..., when=0): APScheduler drops it as late otherwise.
RUN_LATE = {"misfire_grace_time": None}

_bot_id: str | None = None
_display_name: str | None = None
_start_time: datetime | None = None
_enabled = False


# The host name never changes while the process runs, and gethostname() is a syscall.
HOSTNAME = socket.gethostname()

# How long finished command rows and delivered events are kept before this bot tidies up after itself.
COMMAND_RETENTION_HOURS = int(os.environ.get("FAMILY_COMMAND_RETENTION_HOURS", "24"))
EVENT_RETENTION_DAYS = int(os.environ.get("FAMILY_EVENT_RETENTION_DAYS", "30"))
HOUSEKEEPING_SECONDS = int(os.environ.get("FAMILY_HOUSEKEEPING_SECONDS", "21600"))


# Connection helper -- the family schema is shared.
def _connect():
    return db.pooled()


# True when family.<table> has no `column` yet.
def _column_missing(conn, table: str, column: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s AND column_name = %s",
        (FAMILY_SCHEMA, table, column),
    ).fetchone() is None


# Idempotent; every bot calls it at startup, whoever gets there first wins.
def init_family_schema() -> None:
    with _connect() as conn:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {FAMILY_SCHEMA}")
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.heartbeats (
                bot_id TEXT PRIMARY KEY,
                display_name TEXT,
                host TEXT,
                version TEXT,
                pid INTEGER,
                db_schema TEXT,
                started_at TIMESTAMPTZ NOT NULL,
                last_seen TIMESTAMPTZ NOT NULL,
                error_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        if _column_missing(conn, "heartbeats", "commands"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.heartbeats "
                         f"ADD COLUMN IF NOT EXISTS commands TEXT")
        if _column_missing(conn, "heartbeats", "release"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.heartbeats "
                         f"ADD COLUMN IF NOT EXISTS release TEXT")
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.events (
                id BIGSERIAL PRIMARY KEY,
                bot_id TEXT NOT NULL,
                level TEXT NOT NULL,
                kind TEXT NOT NULL,
                message TEXT NOT NULL,
                details TEXT,
                occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                notified BOOLEAN NOT NULL DEFAULT FALSE
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_family_events_pending "
            f"ON {FAMILY_SCHEMA}.events (notified, id)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.commands (
                id BIGSERIAL PRIMARY KEY,
                target_bot TEXT NOT NULL,
                command TEXT NOT NULL,
                args TEXT NOT NULL DEFAULT '',
                requested_by BIGINT,
                reply_chat_id BIGINT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                claimed_at TIMESTAMPTZ,
                finished_at TIMESTAMPTZ,
                ok BOOLEAN,
                output TEXT,
                file_name TEXT,
                file_bytes BYTEA,
                delivered BOOLEAN NOT NULL DEFAULT FALSE
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_family_commands_queue "
            f"ON {FAMILY_SCHEMA}.commands (target_bot, status, id)"
        )
        # What each bot has been costing, one row per sampling window.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.usage_samples (
                id BIGSERIAL PRIMARY KEY,
                bot_id TEXT NOT NULL,
                sampled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                window_minutes INTEGER NOT NULL,
                rss_mb INTEGER,
                peak_rss_mb INTEGER,
                ceiling_mb INTEGER,
                cpu_seconds INTEGER,
                updates INTEGER NOT NULL DEFAULT 0,
                users INTEGER NOT NULL DEFAULT 0,
                sleepable_seconds INTEGER NOT NULL DEFAULT 0,
                max_gap_seconds INTEGER NOT NULL DEFAULT 0,
                jobs_ok INTEGER NOT NULL DEFAULT 0,
                jobs_failed INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # Added after the table existed on a running family, so they arrive as ALTERs rather than as part of the CREATE.
        for column in ("sleepable_seconds", "max_gap_seconds", "jobs_ok", "jobs_failed"):
            if _column_missing(conn, "usage_samples", column):
                conn.execute(
                    f"ALTER TABLE {FAMILY_SCHEMA}.usage_samples "
                    f"ADD COLUMN IF NOT EXISTS {column} INTEGER NOT NULL DEFAULT 0"
                )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_family_usage_recent "
            f"ON {FAMILY_SCHEMA}.usage_samples (bot_id, sampled_at DESC)"
        )
        # How often each button is tapped: a count per bot, per day (UTC), per button, written with the usage sample.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.button_taps (
                bot_id TEXT NOT NULL,
                day DATE NOT NULL,
                button TEXT NOT NULL,
                taps INTEGER NOT NULL,
                PRIMARY KEY (bot_id, day, button)
            )
            """
        )
        # Anonymous counts for infographics: what was done, per UTC day.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.daily_stats (
                bot_id TEXT NOT NULL,
                day DATE NOT NULL,
                metric TEXT NOT NULL,
                key TEXT NOT NULL,
                n INTEGER NOT NULL,
                PRIMARY KEY (bot_id, day, metric, key)
            )
            """
        )
        # ManagerBot's memory of who was up last time it looked.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.bot_state (
                bot_id TEXT PRIMARY KEY,
                is_up BOOLEAN NOT NULL,
                changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
            """
        )
        # One Stars balance per person, for the whole family. A per-bot balance would be five wallets somebody has to
        # top up separately, which is worse than the per-job invoice it replaces.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.star_balances (
                user_id BIGINT PRIMARY KEY,
                balance BIGINT NOT NULL DEFAULT 0,
                lifetime_topped_up BIGINT NOT NULL DEFAULT 0,
                lifetime_spent BIGINT NOT NULL DEFAULT 0,
                lifetime_stars_paid BIGINT NOT NULL DEFAULT 0,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        # Every movement, and why.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.star_ledger (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                bot_id TEXT NOT NULL,
                delta BIGINT NOT NULL,
                reason TEXT NOT NULL,
                detail TEXT,
                stars_paid BIGINT NOT NULL DEFAULT 0,
                balance_after BIGINT NOT NULL,
                occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_family_star_ledger_user "
            f"ON {FAMILY_SCHEMA}.star_ledger (user_id, id DESC)"
        )
        # Bonus credit that runs out, one row per gift.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.star_bonus_lots (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                amount BIGINT NOT NULL,
                remaining BIGINT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                expires_at TIMESTAMPTZ NOT NULL
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_family_bonus_lots_user "
            f"ON {FAMILY_SCHEMA}.star_bonus_lots (user_id, expires_at)"
        )
        # Every problem any bot shows anybody (see problems.py). A row with `shared_at` NULL has never carried anything
        # about a person.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.problem_reports (
                id BIGSERIAL PRIMARY KEY,
                bot_id TEXT NOT NULL,
                code TEXT NOT NULL,
                incident TEXT NOT NULL,
                occurred_at TIMESTAMPTZ,
                reported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                version TEXT,
                UNIQUE (bot_id, incident)
            )
            """
        )
        if _column_missing(conn, "problem_reports", "shared_at"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.problem_reports "
                         f"ADD COLUMN IF NOT EXISTS shared_at TIMESTAMPTZ")
        if _column_missing(conn, "problem_reports", "user_id"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.problem_reports "
                         f"ADD COLUMN IF NOT EXISTS user_id BIGINT")
        if _column_missing(conn, "problem_reports", "username"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.problem_reports "
                         f"ADD COLUMN IF NOT EXISTS username TEXT")
        if _column_missing(conn, "problem_reports", "user_lang"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.problem_reports "
                         f"ADD COLUMN IF NOT EXISTS user_lang TEXT")
        if _column_missing(conn, "problem_reports", "chat_kind"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.problem_reports "
                         f"ADD COLUMN IF NOT EXISTS chat_kind TEXT")
        # How many times this exact problem was shown.
        if _column_missing(conn, "problem_reports", "seen"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.problem_reports "
                         f"ADD COLUMN IF NOT EXISTS seen INTEGER NOT NULL DEFAULT 1")
        # 1 urgent, 2 fault, 3 refused -- see problems.level().
        if _column_missing(conn, "problem_reports", "level"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.problem_reports "
                         f"ADD COLUMN IF NOT EXISTS level INTEGER NOT NULL DEFAULT 2")
        conn.execute(f"UPDATE {FAMILY_SCHEMA}.problem_reports "
                     f"SET shared_at = reported_at "
                     f"WHERE shared_at IS NULL AND reported_at < %s",
                     (_REPORTS_BECAME_AUTOMATIC,))
        # /reports reads newest first over a table that now grows with every problem rather than with every report.
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_family_problem_reports_recent "
            f"ON {FAMILY_SCHEMA}.problem_reports (reported_at DESC)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.feedback (
                id BIGSERIAL PRIMARY KEY,
                bot_id TEXT NOT NULL,
                lang TEXT,
                body TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                delivered_at TIMESTAMPTZ
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_family_feedback_pending "
            f"ON {FAMILY_SCHEMA}.feedback (delivered_at, id)"
        )
        # Who used /deletemydata, so that restoring a reserve copy taken before it erases them again.
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {FAMILY_SCHEMA}.erasures (
                id BIGSERIAL PRIMARY KEY,
                bot TEXT NOT NULL,
                db_schema TEXT NOT NULL,
                sealed_user BYTEA,
                user_id BIGINT,
                erased_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        if _column_missing(conn, "erasures", "user_id"):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.erasures ADD COLUMN IF NOT EXISTS user_id BIGINT")
        if conn.execute(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = 'erasures' AND column_name = 'sealed_user'",
            (FAMILY_SCHEMA,),
        ).fetchone() == ("NO",):
            conn.execute(f"ALTER TABLE {FAMILY_SCHEMA}.erasures ALTER COLUMN sealed_user DROP NOT NULL")
        conn.commit()


# The bots with a heartbeat younger than `within_seconds`.
def fresh_heartbeats(conn, within_seconds: int = 180, family_schema: "str | None" = None) -> "list[str]":
    family_schema = family_schema or FAMILY_SCHEMA
    if conn.execute("SELECT to_regclass(%s)", (f"{family_schema}.heartbeats",)).fetchone()[0] is None:
        return []
    rows = conn.execute(
        pgsql.SQL("SELECT bot_id FROM {}.heartbeats "
                  "WHERE last_seen > now() - make_interval(secs => %s) ORDER BY bot_id")
        .format(pgsql.Identifier(family_schema)), (within_seconds,)).fetchall()
    return [row[0] for row in rows]


TOPUP_MULTIPLIER = float(os.environ.get("FAMILY_TOPUP_MULTIPLIER", "2"))


def _parse_ladder(spec: str) -> list:
    steps = []
    for part in (spec or "").split(","):
        stars, _, multiplier = part.strip().partition(":")
        try:
            steps.append((int(stars), float(multiplier)))
        except ValueError:
            continue
    return [(stars, multiplier) for stars, multiplier in steps if stars > 0 and multiplier >= 1]


# "stars:multiplier" segments of a person's lifetime Stars, in order; after the last one the multiplier is 1.
TOPUP_LADDER = _parse_ladder(os.environ.get("FAMILY_TOPUP_LADDER", "50:3"))

# Every reason a balance can move, so that a typo becomes a failure here rather than a row nobody can group by later.
LEDGER_REASONS = ("topup", "bonus", "grant", "spend", "refund", "adjustment", "expired")


# The ordinary credit `stars` buy, with no bonus.
def credit_for_stars(stars: int) -> int:
    return int(round(stars * TOPUP_MULTIPLIER, 6))


def _ladder_ranges():
    start = 0
    for size, multiplier in TOPUP_LADDER:
        yield start, start + size, multiplier
        start += size
    yield start, None, 1.0


# What paying `stars` earns for somebody who has already paid `lifetime_paid` Stars.
def quote_credit(lifetime_paid: int, stars: int) -> dict:
    low, high = max(0, lifetime_paid), max(0, lifetime_paid) + max(0, stars)
    total = 0.0
    for start, end, multiplier in _ladder_ranges():
        overlap_low = max(start, low)
        overlap_high = high if end is None else min(end, high)
        if overlap_high > overlap_low:
            total += (overlap_high - overlap_low) * TOPUP_MULTIPLIER * multiplier
    base = credit_for_stars(stars)
    total_credit = max(int(round(total, 6)), base)
    return {"stars": stars, "base": base, "bonus": total_credit - base, "total": total_credit}


# (multiplier the next Star earns, Stars left at that multiplier).
def ladder_position(lifetime_paid: int) -> tuple:
    for start, end, multiplier in _ladder_ranges():
        if end is None or lifetime_paid < end:
            return multiplier, (None if end is None else end - max(lifetime_paid, start))
    return 1.0, None


# Which bot a movement is recorded against.
def _ledger_bot() -> str:
    return _bot_id or "unattached"


def _ledger_in(conn, user_id, delta, reason, detail, stars_paid, balance_after) -> None:
    conn.execute(
        f"INSERT INTO {FAMILY_SCHEMA}.star_ledger "
        f"(user_id, bot_id, delta, reason, detail, stars_paid, balance_after) "
        f"VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (user_id, _ledger_bot(), delta, reason, detail, stars_paid, balance_after),
    )


# Make sure the wallet exists and hold it for this transaction.
def _lock_wallet_in(conn, user_id) -> int:
    conn.execute(
        f"INSERT INTO {FAMILY_SCHEMA}.star_balances (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
        (user_id,),
    )
    return int(conn.execute(
        f"SELECT balance FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s FOR UPDATE",
        (user_id,),
    ).fetchone()[0])


# Take away this person's bonus credit that has run out.
def _expire_in(conn, user_id) -> int:
    due = conn.execute(
        f"SELECT id, remaining FROM {FAMILY_SCHEMA}.star_bonus_lots "
        f"WHERE user_id = %s AND remaining > 0 AND expires_at <= now() FOR UPDATE",
        (user_id,),
    ).fetchall()
    total = sum(int(row[1]) for row in due)
    if not total:
        return 0
    conn.execute(
        f"UPDATE {FAMILY_SCHEMA}.star_bonus_lots SET remaining = 0 WHERE id = ANY(%s)",
        ([row[0] for row in due],),
    )
    after = conn.execute(
        f"UPDATE {FAMILY_SCHEMA}.star_balances SET balance = balance - %s, updated_at = now() "
        f"WHERE user_id = %s RETURNING balance",
        (total, user_id),
    ).fetchone()[0]
    _ledger_in(conn, user_id, -total, "expired", "bonus credit expired", 0, int(after))
    return total


# Reduce this person's unexpired bonus by `amount`, soonest to expire first.
def _take_bonus_in(conn, user_id, amount) -> None:
    if amount <= 0:
        return
    lots = conn.execute(
        f"SELECT id, remaining FROM {FAMILY_SCHEMA}.star_bonus_lots "
        f"WHERE user_id = %s AND remaining > 0 AND expires_at > now() "
        f"ORDER BY expires_at, id FOR UPDATE",
        (user_id,),
    ).fetchall()
    for lot_id, remaining in lots:
        if amount <= 0:
            break
        taken = min(int(remaining), amount)
        conn.execute(
            f"UPDATE {FAMILY_SCHEMA}.star_bonus_lots SET remaining = remaining - %s WHERE id = %s",
            (taken, lot_id),
        )
        amount -= taken


def _bonus_in(conn, user_id) -> int:
    return int(conn.execute(
        f"SELECT coalesce(sum(remaining), 0) FROM {FAMILY_SCHEMA}.star_bonus_lots "
        f"WHERE user_id = %s AND remaining > 0 AND expires_at > now()",
        (user_id,),
    ).fetchone()[0])


# After a balance goes down for any reason but a spend, bonus cannot be more than what is left -- or its expiry would
# later take away credit that is not there.
def _cap_bonus_in(conn, user_id, balance) -> None:
    excess = _bonus_in(conn, user_id) - max(balance, 0)
    _take_bonus_in(conn, user_id, excess)


def _move_in(conn, user_id, delta, reason, detail, stars_paid=0) -> int:
    earned = delta if reason in ("topup", "bonus", "grant") and delta > 0 else 0
    after = int(conn.execute(
        f"UPDATE {FAMILY_SCHEMA}.star_balances "
        f"SET balance = balance + %s, lifetime_topped_up = lifetime_topped_up + %s, "
        f"lifetime_stars_paid = lifetime_stars_paid + %s, updated_at = now() "
        f"WHERE user_id = %s RETURNING balance",
        (delta, earned, stars_paid, user_id),
    ).fetchone()[0])
    _ledger_in(conn, user_id, delta, reason, detail, stars_paid, after)
    return after


# What this person has, in credits, after any expired bonus is gone.
def star_balance(user_id: int) -> int:
    with _connect() as conn:
        exists = conn.execute(
            f"SELECT 1 FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s", (user_id,)).fetchone()
        if not exists:
            return 0
        _lock_wallet_in(conn, user_id)
        _expire_in(conn, user_id)
        balance = int(conn.execute(
            f"SELECT balance FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s", (user_id,)
        ).fetchone()[0])
        conn.commit()
    return balance


# Balance, lifetime figures, and how much of the balance is bonus with when the next of it expires.
def star_totals(user_id: int) -> dict:
    empty = {"balance": 0, "topped_up": 0, "spent": 0, "stars_paid": 0,
             "bonus": 0, "bonus_next_amount": 0, "bonus_next_expiry": None}
    with _connect() as conn:
        exists = conn.execute(
            f"SELECT 1 FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s", (user_id,)).fetchone()
        if not exists:
            return empty
        _lock_wallet_in(conn, user_id)
        _expire_in(conn, user_id)
        row = conn.execute(
            f"SELECT balance, lifetime_topped_up, lifetime_spent, lifetime_stars_paid "
            f"FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s", (user_id,)
        ).fetchone()
        nxt = conn.execute(
            f"SELECT expires_at, sum(remaining) FROM {FAMILY_SCHEMA}.star_bonus_lots "
            f"WHERE user_id = %s AND remaining > 0 AND expires_at > now() "
            f"GROUP BY expires_at ORDER BY expires_at LIMIT 1", (user_id,)
        ).fetchone()
        bonus = _bonus_in(conn, user_id)
        conn.commit()
    return {"balance": int(row[0]), "topped_up": int(row[1]), "spent": int(row[2]),
            "stars_paid": int(row[3]), "bonus": bonus,
            "bonus_next_amount": int(nxt[1]) if nxt else 0,
            "bonus_next_expiry": nxt[0] if nxt else None}


# quote_credit for this person, from what they have paid so far.
def quote_topup(user_id: int, stars: int) -> dict:
    with _connect() as conn:
        row = conn.execute(
            f"SELECT lifetime_stars_paid FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    return quote_credit(int(row[0]) if row else 0, stars)


# Whether this person has ever paid Stars through /donate, in any of the bots.
def has_paid(user_id: int) -> bool:
    with _connect() as conn:
        row = conn.execute(
            f"SELECT lifetime_stars_paid FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    return bool(row and row[0] and row[0] > 0)


# Add `delta` credits to a balance and record why. What arrives this way is ordinary credit and never expires; only a
# gift does (grant_bonus_once).
def move_stars(user_id: int, delta: int, reason: str, detail: str | None = None,
               stars_paid: int = 0) -> int:
    if reason not in LEDGER_REASONS:
        raise ValueError(f"unknown ledger reason {reason!r}; add it to LEDGER_REASONS")
    if delta == 0 and not stars_paid:
        return star_balance(user_id)
    with _connect() as conn:
        _lock_wallet_in(conn, user_id)
        _expire_in(conn, user_id)
        after = _move_in(conn, user_id, delta, reason, detail, stars_paid)
        if delta < 0:
            _cap_bonus_in(conn, user_id, after)
        conn.commit()
    return after


# Take `amount` credits off a balance if it covers it.
def spend_stars(user_id: int, amount: int, reason: str = "spend",
                detail: str | None = None) -> "int | None":
    if amount <= 0:
        return star_balance(user_id)
    with _connect() as conn:
        balance = _lock_wallet_in(conn, user_id)
        balance -= _expire_in(conn, user_id)
        if balance < amount:
            conn.commit()
            return None
        after = int(conn.execute(
            f"UPDATE {FAMILY_SCHEMA}.star_balances SET balance = balance - %s, "
            f"lifetime_spent = lifetime_spent + %s, updated_at = now() "
            f"WHERE user_id = %s RETURNING balance",
            (amount, amount, user_id),
        ).fetchone()[0])
        _ledger_in(conn, user_id, -amount, reason, detail, 0, after)
        _take_bonus_in(conn, user_id, amount)
        conn.commit()
    return after


def _credited_claim(text: "str | None") -> "dict | None":
    if not text or not text.startswith("{"):
        return None
    try:
        found = json.loads(text)
    except ValueError:
        return None
    return found if isinstance(found, dict) and found.get("attempt") else None


def _recovered_topup(user_id: int, stars_paid: int, claim: dict) -> dict:
    try:
        balance = star_balance(user_id)
    except psycopg.OperationalError:
        logger.warning("topup: the balance after a recovered credit could not be read")
        balance = "?"
    return {"stars": stars_paid, "credited": int(claim.get("credited") or 0),
            "bonus": int(claim.get("bonus") or 0), "balance": balance,
            "lifetime_before": int(claim.get("lifetime_before") or 0),
            "recovered": True}


def charge_claim(charge_id: str) -> "str | None":
    with _connect() as conn:
        row = conn.execute(f"SELECT value FROM {FAMILY_SCHEMA}.settings WHERE key = %s",
                           (f"stars:paid:{charge_id}",)).fetchone()
    return row[0] if row else None


def topup(user_id: int, stars_paid: int, detail: str | None = None,
          charge_id: "str | None" = None) -> "dict | None":
    attempt_id = os.urandom(8).hex()
    claim_key = f"stars:paid:{charge_id}"
    recovered = None
    for attempt in range(1, _TOPUP_ATTEMPTS + 1):
        try:
            with _connect() as conn:
                _lock_wallet_in(conn, user_id)
                if charge_id:
                    won = conn.execute(
                        f"INSERT INTO {FAMILY_SCHEMA}.settings (key, value) VALUES (%s, %s) "
                        f"ON CONFLICT (key) DO NOTHING RETURNING key",
                        (claim_key, datetime.now(timezone.utc).isoformat()),
                    ).fetchone()
                    if not won:
                        held = conn.execute(
                            f"SELECT value FROM {FAMILY_SCHEMA}.settings WHERE key = %s", (claim_key,),
                        ).fetchone()
                        conn.rollback()
                        claim = _credited_claim(held[0] if held else None)
                        if claim is None or claim.get("attempt") != attempt_id:
                            return None
                        recovered = claim
                        break
                _expire_in(conn, user_id)
                lifetime = int(conn.execute(
                    f"SELECT lifetime_stars_paid FROM {FAMILY_SCHEMA}.star_balances WHERE user_id = %s",
                    (user_id,),
                ).fetchone()[0])
                quote = quote_credit(lifetime, stars_paid)
                balance = _move_in(conn, user_id, quote["base"], "topup", detail, stars_paid)
                if quote["bonus"] > 0:
                    balance = _move_in(conn, user_id, quote["bonus"], "bonus",
                                       f"first-Stars bonus on {stars_paid} stars")
                if charge_id:
                    conn.execute(
                        f"UPDATE {FAMILY_SCHEMA}.settings SET value = %s WHERE key = %s",
                        (json.dumps({"at": datetime.now(timezone.utc).isoformat(), "attempt": attempt_id,
                                     "credited": quote["base"], "bonus": quote["bonus"],
                                     "lifetime_before": lifetime}, separators=(",", ":")),
                         claim_key),
                    )
                conn.commit()
            break
        except psycopg.OperationalError as exc:
            if attempt == _TOPUP_ATTEMPTS:
                raise
            logger.warning("topup: database error on attempt %d of %d (%s); trying again",
                           attempt, _TOPUP_ATTEMPTS, exc)
            time.sleep(_TOPUP_BACKOFF_SECONDS[attempt - 1])
    if recovered is not None:
        logger.warning("topup: charge %s was credited by an earlier attempt whose answer was lost; "
                       "carrying on with that credit", charge_id)
        return _recovered_topup(user_id, stars_paid, recovered)
    return {"stars": stars_paid, "credited": quote["base"], "bonus": quote["bonus"],
            "balance": balance, "lifetime_before": lifetime}


# A payment's credit is retried through a database blip (see topup). Callers run topup in a thread, so the sleep never
# holds the event loop.
_TOPUP_ATTEMPTS = 3
_TOPUP_BACKOFF_SECONDS = (1.0, 3.0)

# The claim claim_uncredited stakes for a payment topup could not credit starts with this.
UNCREDITED_CLAIM = "uncredited:"


# Stake the claim `stars:paid:<charge_id>` for a payment topup gave up on, before it is refunded. Raises when the
# database never answered, and then nothing is known.
def claim_uncredited(charge_id: str) -> "str | None":
    key = f"stars:paid:{charge_id}"
    mine = f"{UNCREDITED_CLAIM}{datetime.now(timezone.utc).isoformat()} {os.urandom(6).hex()}"
    for attempt in range(1, _TOPUP_ATTEMPTS + 1):
        try:
            with _connect() as conn:
                won = conn.execute(
                    f"INSERT INTO {FAMILY_SCHEMA}.settings (key, value) VALUES (%s, %s) "
                    f"ON CONFLICT (key) DO NOTHING RETURNING key",
                    (key, mine),
                ).fetchone()
                if won:
                    conn.commit()
                    return None
                held = conn.execute(
                    f"SELECT value FROM {FAMILY_SCHEMA}.settings WHERE key = %s", (key,),
                ).fetchone()
                conn.rollback()
            if held is None:
                raise RuntimeError(f"the claim for charge {charge_id} was there, and then was not")
            return None if held[0] == mine else held[0]
        except psycopg.OperationalError as exc:
            if attempt == _TOPUP_ATTEMPTS:
                raise
            logger.warning("claim_uncredited: database error on attempt %d of %d (%s); trying again",
                           attempt, _TOPUP_ATTEMPTS, exc)
            time.sleep(_TOPUP_BACKOFF_SECONDS[attempt - 1])


# Put a balance at exactly `target` credits, recording the movement.
def set_star_balance(user_id: int, target: int, reason: str = "adjustment",
                     detail: str | None = None) -> int:
    with _connect() as conn:
        before = _lock_wallet_in(conn, user_id)
        before -= _expire_in(conn, user_id)
        delta = target - before
        if delta:
            conn.execute(
                f"UPDATE {FAMILY_SCHEMA}.star_balances SET balance = %s, updated_at = now() WHERE user_id = %s",
                (target, user_id),
            )
            _ledger_in(conn, user_id, delta, reason, detail, 0, target)
            _cap_bonus_in(conn, user_id, target)
        conn.commit()
    return target


# Returns the new balance, or None if it had already been done.
def grant_stars_once(user_id: int, amount: int, key: str, detail: str | None = None,
                     reason: str = "grant") -> "int | None":
    claim = f"stars:granted:{key}:{user_id}"
    with _connect() as conn:
        won = conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.settings (key, value) VALUES (%s, %s) "
            f"ON CONFLICT (key) DO NOTHING RETURNING key",
            (claim, datetime.now(timezone.utc).isoformat()),
        ).fetchone()
        conn.commit()
    if not won:
        return None
    try:
        return move_stars(user_id, amount, reason, detail or key)
    except Exception:
        try:
            with _connect() as conn:
                conn.execute(f"DELETE FROM {FAMILY_SCHEMA}.settings WHERE key = %s", (claim,))
                conn.commit()
        except Exception:
            logger.exception("Could not release the grant claim %s", claim)
        raise


# The most one gift may give one person.
GIFT_MAX_CREDIT = 1000


# Returns the new balance, or None if it had already been given. The same claim as grant_stars_once
# (`stars:granted:<key>:<user>`), so one key can never pay twice through the two of them.
def grant_bonus_once(user_id: int, amount: int, key: str, expires_at: datetime,
                     detail: str | None = None) -> "int | None":
    if not 0 < amount <= GIFT_MAX_CREDIT:
        raise ValueError(f"a gift is 1..{GIFT_MAX_CREDIT} credits, not {amount}")
    if expires_at.tzinfo is None:
        raise ValueError("a gift's expiry must carry its time zone")
    if expires_at <= datetime.now(timezone.utc):
        raise ValueError("a gift that has already expired gives nothing")
    claim = f"stars:granted:{key}:{user_id}"
    with _connect() as conn:
        _lock_wallet_in(conn, user_id)
        won = conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.settings (key, value) VALUES (%s, %s) "
            f"ON CONFLICT (key) DO NOTHING RETURNING key",
            (claim, datetime.now(timezone.utc).isoformat()),
        ).fetchone()
        if not won:
            conn.rollback()
            return None
        _expire_in(conn, user_id)
        # The last day it can be spent, as it was typed: expires_at is the moment after it (midnight UTC that ends the
        # day).
        last_day = expires_at - timedelta(microseconds=1)
        balance = _move_in(conn, user_id, amount, "grant",
                           detail or f"gift {key}, bonus through {last_day:%Y-%m-%d}")
        conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.star_bonus_lots (user_id, amount, remaining, expires_at) "
            f"VALUES (%s, %s, %s, %s)",
            (user_id, amount, amount, expires_at),
        )
        conn.commit()
    return balance


# Housekeeping: expire every person's run-out bonus.
def expire_bonus_credit() -> int:
    with _connect() as conn:
        users = [row[0] for row in conn.execute(
            f"SELECT DISTINCT user_id FROM {FAMILY_SCHEMA}.star_bonus_lots "
            f"WHERE remaining > 0 AND expires_at <= now()"
        ).fetchall()]
    total = 0
    for user_id in users:
        with _connect() as conn:
            _lock_wallet_in(conn, user_id)
            total += _expire_in(conn, user_id)
            conn.commit()
    return total


# This person's movements, newest first.
def star_ledger_for(user_id: int, limit: int = 10) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT occurred_at, bot_id, delta, reason, detail, stars_paid, balance_after "
            f"FROM {FAMILY_SCHEMA}.star_ledger WHERE user_id = %s "
            f"ORDER BY id DESC LIMIT %s",
            (user_id, max(1, min(limit, 100))),
        ).fetchall()
    return [{"occurred_at": r[0], "bot_id": r[1], "delta": int(r[2]),
             "reason": r[3], "detail": r[4], "stars_paid": int(r[5] or 0),
             "balance_after": int(r[6])}
            for r in rows]


# Family-wide totals, and the largest balances.
def star_balance_overview(limit: int = 20) -> tuple[dict, list[dict]]:
    with _connect() as conn:
        totals = conn.execute(
            f"SELECT coalesce(sum(balance), 0), coalesce(sum(lifetime_topped_up), 0), "
            f"coalesce(sum(lifetime_spent), 0), coalesce(sum(lifetime_stars_paid), 0), "
            f"count(*) FROM {FAMILY_SCHEMA}.star_balances"
        ).fetchone()
        bonus = conn.execute(
            f"SELECT coalesce(sum(remaining), 0) FROM {FAMILY_SCHEMA}.star_bonus_lots "
            f"WHERE remaining > 0 AND expires_at > now()"
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT user_id, balance, lifetime_topped_up, lifetime_spent, lifetime_stars_paid "
            f"FROM {FAMILY_SCHEMA}.star_balances "
            f"WHERE balance <> 0 ORDER BY balance DESC LIMIT %s",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return (
        {"outstanding": int(totals[0]), "topped_up": int(totals[1]),
         "spent": int(totals[2]), "stars_paid": int(totals[3]),
         "wallets": int(totals[4]), "bonus": int(bonus)},
        [{"user_id": int(r[0]), "balance": int(r[1]), "topped_up": int(r[2]),
          "spent": int(r[3]), "stars_paid": int(r[4])} for r in rows],
    )


# Write down that this problem was shown.
def record_problem_occurrence(code: str, incident: str, occurred_at, level: int = 2) -> bool:
    with _connect() as conn:
        row = conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.problem_reports "
            f"(bot_id, code, incident, occurred_at, version, level) "
            f"VALUES (%s, %s, %s, %s, %s, %s) "
            f"ON CONFLICT (bot_id, incident) DO UPDATE "
            f"SET seen = {FAMILY_SCHEMA}.problem_reports.seen + 1 "
            f"RETURNING (xmax = 0)",
            (_ledger_bot(), code, incident, occurred_at, LABEL, int(level)),
        ).fetchone()
        conn.commit()
    return bool(row and row[0])


# Add the details somebody volunteered to their incident's row.
def attach_problem_reporter(code: str, incident: str, occurred_at,
                            user_id: int, username: "str | None",
                            user_lang: "str | None", chat_kind: "str | None",
                            level: int = 2) -> bool:
    with _connect() as conn:
        row = conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.problem_reports "
            f"(bot_id, code, incident, occurred_at, version, level, shared_at, "
            f" user_id, username, user_lang, chat_kind) "
            f"VALUES (%s, %s, %s, %s, %s, %s, now(), %s, %s, %s, %s) "
            f"ON CONFLICT (bot_id, incident) DO UPDATE "
            f"SET shared_at = now(), user_id = excluded.user_id, "
            f"    username = excluded.username, user_lang = excluded.user_lang, "
            f"    chat_kind = excluded.chat_kind "
            f"WHERE {FAMILY_SCHEMA}.problem_reports.shared_at IS NULL "
            f"RETURNING id",
            (_ledger_bot(), code, incident, occurred_at, LABEL, int(level),
             user_id, username, user_lang, chat_kind),
        ).fetchone()
        conn.commit()
    return row is not None


# The latest problems, newest first.
def recent_problem_reports(limit: int = 15, shared_only: bool = False) -> list[dict]:
    where = " WHERE shared_at IS NOT NULL" if shared_only else ""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT reported_at, bot_id, code, incident, occurred_at, version, "
            f"seen, shared_at, user_id, username, user_lang, chat_kind, level "
            f"FROM {FAMILY_SCHEMA}.problem_reports{where} ORDER BY id DESC LIMIT %s",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return [_problem_row(r) for r in rows]


# One incident, whichever bot it came from.
def problem_report_by_incident(incident: str) -> "dict | None":
    with _connect() as conn:
        row = conn.execute(
            f"SELECT reported_at, bot_id, code, incident, occurred_at, version, "
            f"seen, shared_at, user_id, username, user_lang, chat_kind, level "
            f"FROM {FAMILY_SCHEMA}.problem_reports WHERE incident = %s "
            f"ORDER BY id DESC LIMIT 1",
            (incident,),
        ).fetchone()
    return _problem_row(row) if row is not None else None


def _problem_row(r) -> dict:
    return {"reported_at": r[0], "bot_id": r[1], "code": r[2], "incident": r[3],
            "occurred_at": r[4], "version": r[5], "seen": r[6], "shared_at": r[7],
            "user_id": r[8], "username": r[9], "user_lang": r[10], "chat_kind": r[11],
            "level": r[12]}


# Everything recorded in the last `hours`, newest first.
def recent_problem_reports_since(hours: int = 24, limit: int = 400) -> list:
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT reported_at, bot_id, code, incident, occurred_at, version, "
            f"seen, shared_at, user_id, username, user_lang, chat_kind, level "
            f"FROM {FAMILY_SCHEMA}.problem_reports "
            f"WHERE reported_at > now() - make_interval(hours => %s) "
            f"ORDER BY id DESC LIMIT %s",
            (max(1, min(hours, 168)), max(1, min(limit, 1000))),
        ).fetchall()
    return [_problem_row(r) for r in rows]


# {bot_id: {level: count}} for the last `hours`.
def problem_counts_since(hours: int = 24) -> dict:
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT bot_id, level, count(*), coalesce(sum(seen), 0) "
            f"FROM {FAMILY_SCHEMA}.problem_reports "
            f"WHERE reported_at > now() - make_interval(hours => %s) "
            f"GROUP BY bot_id, level",
            (max(1, min(hours, 168)),),
        ).fetchall()
    out: dict = {}
    for bot_id, level, incidents, seen in rows:
        out.setdefault(bot_id, {})[int(level)] = {"incidents": int(incidents), "seen": int(seen)}
    return out


PROBLEM_DETAIL_RETENTION_DAYS = int(os.environ.get("PROBLEM_DETAIL_RETENTION_DAYS", "30"))
PROBLEM_RETENTION_DAYS = int(os.environ.get("PROBLEM_RETENTION_DAYS", "180"))


# ---- Getting rid of them again ----
# Two different clocks, because the two halves of a row are two different things.
def prune_problem_reports() -> int:
    with _connect() as conn:
        cleared = conn.execute(
            f"UPDATE {FAMILY_SCHEMA}.problem_reports "
            f"SET user_id = NULL, username = NULL, user_lang = NULL, chat_kind = NULL "
            f"WHERE shared_at IS NOT NULL AND user_id IS NOT NULL "
            f"AND shared_at < now() - make_interval(days => %s)",
            (PROBLEM_DETAIL_RETENTION_DAYS,),
        ).rowcount or 0
        removed = conn.execute(
            f"DELETE FROM {FAMILY_SCHEMA}.problem_reports "
            f"WHERE reported_at < now() - make_interval(days => %s)",
            (PROBLEM_RETENTION_DAYS,),
        ).rowcount or 0
        conn.commit()
    return cleared + removed


# Take one person off every problem they ever volunteered for, now.
def forget_problem_reporter(user_id: int) -> int:
    with _connect() as conn:
        changed = conn.execute(
            f"UPDATE {FAMILY_SCHEMA}.problem_reports "
            f"SET user_id = NULL, username = NULL, user_lang = NULL, chat_kind = NULL "
            f"WHERE user_id = %s",
            (user_id,),
        ).rowcount or 0
        conn.commit()
    return changed


FEEDBACK_RETENTION_DAYS = int(os.environ.get("FEEDBACK_RETENTION_DAYS", "30"))
FEEDBACK_DELIVERY_KEY = "feedback_delivery"
FEEDBACK_INSTANT, FEEDBACK_NIGHTLY = "instant", "nightly"


# ---- Feedback ----
# A public bot writes what somebody sent with /feedback; ManagerBot reads it and sends it to the operator.
def save_feedback(lang: "str | None", body: str) -> int:
    with _connect() as conn:
        row = conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.feedback (bot_id, lang, body) "
            f"VALUES (%s, %s, %s) RETURNING id",
            (_ledger_bot(), lang, body),
        ).fetchone()
        conn.commit()
    return int(row[0])


def _feedback_row(r) -> dict:
    return {"id": r[0], "bot_id": r[1], "lang": r[2], "body": r[3],
            "created_at": r[4], "delivered_at": r[5]}


# The oldest feedback nobody has been sent yet, marked as sent in the same statement.
def take_undelivered_feedback(limit: int = 20) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            f"UPDATE {FAMILY_SCHEMA}.feedback SET delivered_at = now() "
            f"WHERE id IN (SELECT id FROM {FAMILY_SCHEMA}.feedback "
            f"             WHERE delivered_at IS NULL ORDER BY id LIMIT %s "
            f"             FOR UPDATE SKIP LOCKED) "
            f"RETURNING id, bot_id, lang, body, created_at, delivered_at",
            (max(1, min(limit, 200)),),
        ).fetchall()
        conn.commit()
    return sorted((_feedback_row(r) for r in rows), key=lambda row: row["id"])


# The latest feedback, newest first, delivered or not.
def recent_feedback(limit: int = 10) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT id, bot_id, lang, body, created_at, delivered_at "
            f"FROM {FAMILY_SCHEMA}.feedback ORDER BY id DESC LIMIT %s",
            (max(1, min(limit, 50)),),
        ).fetchall()
    return [_feedback_row(r) for r in rows]


def feedback_count_since(hours: int = 24) -> int:
    with _connect() as conn:
        row = conn.execute(
            f"SELECT count(*) FROM {FAMILY_SCHEMA}.feedback "
            f"WHERE created_at > now() - make_interval(hours => %s)",
            (max(1, min(hours, 168)),),
        ).fetchone()
    return int(row[0])


# Drop feedback older than FEEDBACK_RETENTION_DAYS, sent or not.
def prune_feedback() -> int:
    with _connect() as conn:
        removed = conn.execute(
            f"DELETE FROM {FAMILY_SCHEMA}.feedback "
            f"WHERE created_at < now() - make_interval(days => %s)",
            (FEEDBACK_RETENTION_DAYS,),
        ).rowcount or 0
        conn.commit()
    return removed


_local_settings: dict = {}


# ---- Small shared memory: family.settings ----
# A key and a short text, for a fact that has to survive a redeploy and be the same in every process. Blocking.
def get_setting(key: str, default: "str | None" = None) -> "str | None":
    if not _enabled:
        return _local_settings.get(key, default)
    try:
        with _connect() as conn:
            row = conn.execute(
                f"SELECT value FROM {FAMILY_SCHEMA}.settings WHERE key = %s", (key,)).fetchone()
        return row[0] if row and row[0] is not None else default
    except Exception:
        logger.debug("Could not read family setting %s", key, exc_info=True)
        return default


# Every setting whose key starts with `prefix`, as {key: value}. Blocking.
def settings_with_prefix(prefix: str) -> dict:
    if not _enabled:
        return {key: value for key, value in _local_settings.items() if key.startswith(prefix)}
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    try:
        with _connect() as conn:
            rows = conn.execute(
                f"SELECT key, value FROM {FAMILY_SCHEMA}.settings WHERE key LIKE %s",
                (escaped + "%",)).fetchall()
        return {key: value for key, value in rows}
    except Exception:
        logger.debug("Could not read family settings %s*", prefix, exc_info=True)
        return {}


# Blocking. Never raises, for the same reason.
def set_setting(key: str, value: str) -> None:
    if not _enabled:
        _local_settings[key] = value
        return
    try:
        with _connect() as conn:
            conn.execute(
                f"INSERT INTO {FAMILY_SCHEMA}.settings (key, value) VALUES (%s, %s) "
                f"ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, value))
            conn.commit()
    except Exception:
        logger.debug("Could not write family setting %s", key, exc_info=True)


# monotonic; poll fast while time.monotonic() < this
_bus_active_until = 0.0


# Poll at the fast cadence for the next BUS_ACTIVE_WINDOW_SECONDS.
def mark_bus_active() -> None:
    global _bus_active_until
    _bus_active_until = time.monotonic() + BUS_ACTIVE_WINDOW_SECONDS


def bus_is_active() -> bool:
    return time.monotonic() < _bus_active_until


# ---- Outbound: heartbeats and events ----
# The module holding this bot's error counter / status text.
def _monitoring():
    for name in ("monitoring", "shared_features"):
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
        except Exception:
            return None
    return None


def write_heartbeat() -> None:
    sf = _monitoring()
    errors = getattr(sf, "_error_count", 0) if sf else 0
    with _connect() as conn:
        conn.execute(
            f"""
            INSERT INTO {FAMILY_SCHEMA}.heartbeats
                (bot_id, display_name, host, version, pid, db_schema, started_at, last_seen,
                 error_count, commands, release)
            VALUES (%s, %s, %s, %s, %s, %s, %s, now(), %s, %s, %s)
            ON CONFLICT (bot_id) DO UPDATE SET
                display_name = excluded.display_name,
                host = excluded.host,
                version = excluded.version,
                release = excluded.release,
                pid = excluded.pid,
                db_schema = excluded.db_schema,
                started_at = excluded.started_at,
                last_seen = excluded.last_seen,
                error_count = excluded.error_count,
                commands = excluded.commands
            """,
            (_bot_id, _display_name, HOSTNAME, VERSION, os.getpid(),
             getattr(db, "DB_SCHEMA", "public"), _start_time, errors,
             ",".join(sorted(COMMANDS)), LABEL),
        )
        conn.commit()


# Usage samples are one small row per bot per window and are the only thing here anybody will want to look *back*
# through, so they outlive the rest.
USAGE_RETENTION_DAYS = int(os.environ.get("FAMILY_USAGE_RETENTION_DAYS") or 45)


# Blocking -- call it through asyncio.to_thread from async code, or let report_event_soon() below do that.
def report_event(level: str, kind: str, message: str, details: str | None = None,
                 occurred_at: "datetime | None" = None) -> None:
    if not _enabled:
        return
    message, details = redact.redact(message), redact.redact(details)
    with _connect() as conn:
        conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.events (bot_id, level, kind, message, details, occurred_at) "
            f"VALUES (%s, %s, %s, %s, %s, coalesce(%s, now()))",
            (_bot_id, level, kind, message[:4000], (details or "")[:8000] or None, occurred_at),
        )
        conn.commit()


# ManagerBot picks this up on its event pump's next pass.
OUTBOX_MAX = 200
_outbox: "deque[tuple]" = deque(maxlen=OUTBOX_MAX)


def keep_for_later(level: str, kind: str, message: str, details: "str | None") -> None:
    if len(_outbox) == _outbox.maxlen:
        logger.error("The event outbox is full; the oldest held event is dropped: %s", _outbox[0][2][:200])
    _outbox.append((level, kind, message, details, datetime.now(timezone.utc)))


def flush_outbox() -> int:
    sent = 0
    while _outbox:
        level, kind, message, details, occurred_at = _outbox[0]
        report_event(level, kind, message + " (held while the database was unreachable)", details,
                     occurred_at)
        _outbox.popleft()
        sent += 1
    return sent


# One sampling window's worth of what this process cost. Blocking.
def record_usage(window_minutes: int, rss_mb, peak_rss_mb, ceiling_mb,
                 cpu_seconds, updates: int, users: int, sleepable_seconds: int = 0,
                 max_gap_seconds: int = 0, jobs_ok: int = 0, jobs_failed: int = 0) -> None:
    if not _enabled:
        return
    with _connect() as conn:
        conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.usage_samples "
            f"(bot_id, window_minutes, rss_mb, peak_rss_mb, ceiling_mb, cpu_seconds, "
            f"updates, users, sleepable_seconds, max_gap_seconds, jobs_ok, jobs_failed) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (_bot_id, window_minutes, rss_mb, peak_rss_mb, ceiling_mb, cpu_seconds,
             updates, users, sleepable_seconds, max_gap_seconds, jobs_ok, jobs_failed),
        )
        conn.commit()


# Add a window's button counts to today's (UTC) row of each button. Blocking.
def record_taps(taps: dict) -> None:
    if not _enabled or not taps:
        return
    rows = [(_bot_id, key, count) for key, count in taps.items()
            if isinstance(key, str) and isinstance(count, int) and not isinstance(count, bool) and count > 0]
    if not rows:
        return
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO {FAMILY_SCHEMA}.button_taps AS t (bot_id, day, button, taps) "
                f"VALUES (%s, (now() AT TIME ZONE 'UTC')::date, %s, %s) "
                f"ON CONFLICT (bot_id, day, button) DO UPDATE SET taps = t.taps + EXCLUDED.taps",
                rows,
            )
        conn.commit()


# Taps per bot and button over the last `days` UTC days (today and the days-1 before it), most tapped first within a
# bot.
def button_taps_history(days: int = 7) -> list[dict]:
    if not _enabled:
        return []
    with _connect() as conn:
        cur = conn.execute(
            f"SELECT bot_id, button, SUM(taps)::bigint AS taps FROM {FAMILY_SCHEMA}.button_taps "
            f"WHERE day > (now() AT TIME ZONE 'UTC')::date - %s "
            f"GROUP BY bot_id, button ORDER BY bot_id, SUM(taps) DESC, button",
            (days,),
        )
        names = [column.name for column in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]


STATS_RETENTION_DAYS = int(os.environ.get("FAMILY_STATS_RETENTION_DAYS") or 400)


# Add a window's anonymous counts, {(metric, key): n}, to today's (UTC) rows, or another `day`'s.
def record_stats(stats: dict, day=None) -> None:
    if not _enabled or not stats:
        return
    rows = [(_bot_id, day, metric[:40], key[:60], n) for (metric, key), n in stats.items()
            if isinstance(metric, str) and isinstance(key, str) and isinstance(n, int)
            and not isinstance(n, bool) and n > 0]
    if not rows:
        return
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO {FAMILY_SCHEMA}.daily_stats AS t (bot_id, day, metric, key, n) "
                f"VALUES (%s, coalesce(%s::date, (now() AT TIME ZONE 'UTC')::date), %s, %s, %s) "
                f"ON CONFLICT (bot_id, day, metric, key) DO UPDATE SET n = t.n + EXCLUDED.n",
                rows,
            )
        conn.commit()


# The largest of something in a day, {what: n}: a later, larger number replaces the day's, a smaller one does not.
MAXIMA = "most_by_one"


def record_maxima(maxima: dict, day=None) -> None:
    rows = [(_bot_id, day, MAXIMA, key[:60], int(n)) for key, n in maxima.items() if n > 0]
    if not _enabled or not rows:
        return
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO {FAMILY_SCHEMA}.daily_stats AS t (bot_id, day, metric, key, n) "
                f"VALUES (%s, coalesce(%s::date, (now() AT TIME ZONE 'UTC')::date), %s, %s, %s) "
                f"ON CONFLICT (bot_id, day, metric, key) DO UPDATE SET n = greatest(t.n, EXCLUDED.n)", rows)
        conn.commit()


# Counts per bot, metric and key over the last `days` UTC days, largest first within a metric.
def stats_history(days: int = 30) -> list[dict]:
    if not _enabled:
        return []
    with _connect() as conn:
        cur = conn.execute(
            f"SELECT bot_id, metric, key, SUM(n)::bigint AS n, MAX(n) AS top FROM {FAMILY_SCHEMA}.daily_stats "
            f"WHERE day > (now() AT TIME ZONE 'UTC')::date - %s "
            f"GROUP BY bot_id, metric, key ORDER BY bot_id, metric, SUM(n) DESC, key",
            (days,),
        )
        names = [column.name for column in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]


# Recent samples, newest first.
def usage_history(bot_id: str | None = None, hours: int = 24) -> list[dict]:
    if not _enabled:
        return []
    where = "sampled_at > now() - make_interval(hours => %s)"
    params: tuple = (hours,)
    if bot_id:
        where += " AND bot_id = %s"
        params += (bot_id,)
    with _connect() as conn:
        cur = conn.execute(
            f"SELECT bot_id, sampled_at, window_minutes, rss_mb, peak_rss_mb, "
            f"ceiling_mb, cpu_seconds, updates, users, sleepable_seconds, "
            f"max_gap_seconds, jobs_ok, jobs_failed "
            f"FROM {FAMILY_SCHEMA}.usage_samples WHERE {where} "
            f"ORDER BY sampled_at DESC LIMIT 5000",
            params,
        )
        names = [column.name for column in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]


def report_event_soon(level: str, kind: str, message: str, details: str | None = None,
                      keep: bool = False) -> None:
    def _run():
        try:
            report_event(level, kind, message, details)
        except Exception:
            if keep:
                logger.warning("Could not report a family event now; it is held and sent once the "
                               "database answers", exc_info=True)
                keep_for_later(level, kind, message, details)
            else:
                logger.debug("Could not report a family event", exc_info=True)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _run()
        return
    loop.run_in_executor(None, _run)


def _where_am_i() -> str:
    sf = _monitoring()
    detect = getattr(sf, "detect_host_environment", None) if sf else None
    if detect is not None:
        try:
            return detect()
        except Exception:
            pass
    return HOSTNAME


# ---- Inbound: the command queue ----
# Each entry returns (text, file_name, file_bytes). Blocking -- call through asyncio.to_thread.
def ping_probe() -> dict:
    local_before = datetime.now(timezone.utc)
    started = time.perf_counter()
    # Through pooled_read, so this is ONE round trip and reports the distance to the database rather than the distance
    # times however many statements the pool wraps around it.
    with db.pooled_read() as conn:
        server_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    elapsed_ms = (time.perf_counter() - started) * 1000
    local_after = datetime.now(timezone.utc)
    midpoint = local_before + (local_after - local_before) / 2
    return {
        "db_ms": round(elapsed_ms, 2),
        "skew_ms": round((server_now - midpoint).total_seconds() * 1000, 1),
        "host": HOSTNAME,
        "where": _where_am_i(),
        "version": LABEL,
        "commands_as_of": VERSION,
        "pid": os.getpid(),
    }


# The id the user-path probe reads with.
PROBE_USER_ID = 0


# Blocking -- call through asyncio.to_thread.
def user_path_probe() -> dict:
    read = getattr(db, "get_user_language", None)
    started = time.perf_counter()
    if read is not None:
        read(PROBE_USER_ID)
        what = "user_settings"
    else:
        # ManagerBot has no user_settings.
        with db.pooled_read() as conn:
            conn.execute("SELECT 1").fetchone()
        what = "SELECT 1"
    return {"info_ms": round((time.perf_counter() - started) * 1000, 2), "info_query": what}


# One call to the Bot API and back, in milliseconds.
async def _telegram_round_trip(context) -> float | None:
    bot = getattr(context, "bot", None)
    if bot is None or not hasattr(bot, "get_webhook_info"):
        return None
    started = time.perf_counter()
    await bot.get_webhook_info()
    return round((time.perf_counter() - started) * 1000, 2)


# Plain `ping` answers a sentence.
async def _cmd_ping(context, args):
    up = datetime.now(timezone.utc) - _start_time
    if not args or args[0] != "trace":
        return f"pong -- up {_format_delta(up)}", None, None
    try:
        probe = await asyncio.to_thread(ping_probe)
    except Exception as exc:
        probe = {"error": f"{type(exc).__name__}: {exc}"}
    probe["up"] = _format_delta(up)
    user: dict = {}
    try:
        user.update(await asyncio.to_thread(user_path_probe))
    except Exception as exc:
        user["info_error"] = f"{type(exc).__name__}: {exc}"
    try:
        telegram_ms = await _telegram_round_trip(context)
        if telegram_ms is not None:
            user["telegram_ms"] = telegram_ms
    except Exception as exc:
        user["telegram_error"] = f"{type(exc).__name__}: {exc}"
    if "info_ms" in user and "telegram_ms" in user:
        # The answer's own cost: read the row, hand the reply to Telegram.
        user["total_ms"] = round(user["info_ms"] + user["telegram_ms"], 2)
    probe["user"] = user
    return json.dumps(probe, separators=(",", ":")), None, None


async def _cmd_status(context, args):
    sf = _monitoring()
    now = datetime.now(timezone.utc)
    hour = await _active_users_since(now - timedelta(hours=1))
    since_start = await _active_users_since(_start_time)
    if sf and hasattr(sf, "build_status_text"):
        return sf.build_status_text(_start_time, hour, since_start), None, None
    return (
        f"Started: {_start_time:%Y-%m-%d %H:%M:%S UTC}\n"
        f"Active users (last hour): {hour}\n"
        f"Active users (since start): {since_start}"
    ), None, None


async def _cmd_errors(context, args):
    sf = _monitoring()
    if sf and hasattr(sf, "error_summary"):
        return sf.error_summary(), None, None
    return "No error tracking in this bot.", None, None


async def _cmd_users(context, args):
    hours = int(args[0]) if args and args[0].isdigit() else 24
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    return f"{await _active_users_since(since)} active user(s) in the last {hours}h.", None, None


async def _cmd_dbdump(context, args):
    dump = getattr(db, "dump_database_csv_zip", None)
    if dump is None:
        return "This bot has no database export.", None, None
    data = await asyncio.to_thread(dump)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    return f"{len(data)/1024:.0f} KB", f"{_bot_id}_db_{stamp}.zip", data


# Every distribution this process can import, as `name==version`, sorted
def installed_versions() -> list[str]:
    from importlib import metadata
    seen: dict[str, str] = {}
    for dist in metadata.distributions():
        name = (dist.metadata["Name"] or "").strip()
        if name and name.lower() not in seen:
            seen[name.lower()] = f"{name}=={dist.version}"
    return [seen[key] for key in sorted(seen)]


# `versions` sends the whole list as a requirements-style file; `versions <name>` answers the matching lines as text.
async def _cmd_versions(context, args):
    import platform
    lines = await asyncio.to_thread(installed_versions)
    head = f"{_display_name or _bot_id} {LABEL} (commands as of {VERSION}), Python {platform.python_version()}, {len(lines)} packages"
    if args:
        wanted = args[0].lower()
        found = [line for line in lines if wanted in line.lower()]
        return f"{head}; matching '{args[0]}':\n" + ("\n".join(found) or "(none)"), None, None
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    data = (f"# {head}, read {stamp} UTC\n" + "\n".join(lines) + "\n").encode()
    return head, f"{_bot_id}_versions_{stamp}.txt", data


async def _cmd_whois(context, args):
    if not args or not args[0].lstrip("-").isdigit():
        return "Usage: whois <user_id>", None, None
    user_id = int(args[0])
    lines = [f"{user_id}"]
    try:
        chat = await context.bot.get_chat(user_id)
        name = " ".join(p for p in (chat.first_name, chat.last_name) if p)
        if name:
            lines.append(f"Name: {name}")
        if chat.username:
            lines.append(f"Username: @{chat.username}")
        if chat.bio:
            lines.append(f"Bio: {chat.bio}")
    except Exception as exc:
        lines.append(f"Couldn't fetch their profile from this bot: {exc}")
        lines.append("(They may have never messaged this bot, or blocked it.)")
    return "\n".join(lines), None, None


# Tells one person, as this bot and in their language, that the operator changed their ⚡ balance: "told", or why not.
async def _cmd_tellcredit(context, args):
    if len(args) != 3 or not all(arg.lstrip("-").isdigit() for arg in args):
        return "Usage: tellcredit <user_id> <before> <after>", None, None
    user_id, before, after = (int(arg) for arg in args)
    lang = await asyncio.to_thread(_language_of, user_id)
    try:
        await context.bot.send_message(chat_id=user_id,
                                       text=phrase("credit_updated", lang, before=before, after=after))
    except Exception as exc:
        return f"not reached ({type(exc).__name__}: {exc})", None, None
    return "told", None, None


# Sends as THIS bot -- that is the whole point of routing it here rather than having ManagerBot send it.
async def _cmd_message(context, args):
    if len(args) < 2 or not args[0].lstrip("-").isdigit():
        return "Usage: message <user_id> <text>", None, None
    await context.bot.send_message(chat_id=int(args[0]), text=" ".join(args[1:]))
    return "Sent.", None, None


# The last lines one of the log files would hold, kept in memory.
class _RecentLines(logging.Handler):
    def __init__(self, capacity: int, level: int, only: str | None = None):
        super().__init__(level)
        self.lines: deque = deque(maxlen=capacity)
        self.only = only

    def emit(self, record) -> None:
        if self.only and record.name != self.only:
            return
        try:
            self.lines.extend(self.format(record).splitlines())
        except Exception:
            pass

    def tail(self, wanted: int) -> list[str]:
        return list(self.lines)[-wanted:]


_RECENT_LOGS = {
    "bot.log": _RecentLines(1500, logging.INFO),
    "errors.log": _RecentLines(800, logging.WARNING),
    "problems.log": _RecentLines(500, logging.INFO, only="problems"),
}


# Keep the latest lines of each log in memory, for /logs on a host with no log files.
def keep_recent_log_lines() -> None:
    root = logging.getLogger()
    fmt = next((h.formatter for h in root.handlers if h.formatter is not None), None) \
        or logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
    for handler in _RECENT_LOGS.values():
        if handler not in root.handlers:
            handler.setFormatter(fmt)
            root.addHandler(handler)


# Reads the last `wanted` lines by seeking backwards from the end of the file. bot.log rotates at 2 MB.
def _tail_lines(path: Path, wanted: int) -> list[str]:
    block = 8192
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        data = b""
        while end > 0 and data.count(b"\n") <= wanted:
            step = min(block, end)
            end -= step
            f.seek(end)
            data = f.read(step) + data
    return data.decode("utf-8", errors="replace").splitlines()[-wanted:]


# Named so ManagerBot's logs page under /help reads the same numbers the command uses.
LOG_TAIL_DEFAULT = 40
LOG_TAIL_MAX = 500


async def _cmd_logs(context, args):
    lines_wanted = min(int(args[0]), LOG_TAIL_MAX) if args and args[0].isdigit() else LOG_TAIL_DEFAULT
    which = "errors.log"
    if args and args[-1] in ("bot", "all"):
        which = "bot.log"
    elif args and args[-1] in ("problems", "problem"):
        which = "problems.log"
    path = Path(__file__).resolve().parent / "logs" / which
    if path.exists():
        tail = await asyncio.to_thread(_tail_lines, path, lines_wanted)
        where = which
    else:
        # No file on this host (the cloud writes none unless LOG_TO_FILES=1).
        tail = _RECENT_LOGS[which].tail(lines_wanted)
        where = f"{which} (kept in memory since this process started; no log files on this host)"
    if not tail:
        return f"{where}: nothing yet.", None, None
    return f"--- {where}, last {len(tail)} line(s) ---\n" + "\n".join(tail), None, None


# Restart the process this bot is in, through the soft stop (lifecycle.soft_stop).
async def _cmd_restart(context, args):
    if "force" not in [arg.lower() for arg in args]:
        issued = next((arg for arg in args if arg.replace(".", "", 1).isdigit()), None)
        return await lifecycle.soft_stop(1, issued), None, None

    async def _bye():
        await asyncio.sleep(2)
        logger.warning("Restarting: asked to by ManagerBot.")
        os._exit(1)

    asyncio.create_task(_bye())
    return "Restarting now (a supervisor brings it back; a hand-started process just stops).", None, None


# Stop the process this bot is in and stay down, if nobody is using it.
async def _cmd_softstop(context, args):
    issued = args[0] if args else None
    return await lifecycle.soft_stop(0, issued), None, None


# Stop only this bot, if nobody is using it.
async def _cmd_softstopbot(context, args):
    issued = args[0] if args else None
    return await lifecycle.soft_stop_bot(issued), None, None


# Deliberately raise inside this bot.
async def _cmd_crashtest(context, args):
    app = getattr(context, "application", None)
    if app is None:
        raise RuntimeError("Manual crashtest via ManagerBot -- error tracking works.")

    async def _boom():
        raise RuntimeError(
            f"Manual crashtest for {_bot_id} via ManagerBot -- error tracking works.")

    app.create_task(_boom())
    return ("Raised. The alert should arrive in a moment; if it does not, "
            "the crash reporting is what is broken."), None, None


# ---- Talking to everybody, and announcing an update before it lands ----
# Four commands that all share one shape: ManagerBot decides, the bot the user actually talks to does the speaking.
def _i18n():
    try:
        return importlib.import_module("i18n")
    except ImportError:
        return None
    except Exception:
        return None


# Fallbacks for ManagerBot, and for any key a translation file has not caught up with yet. Never the normal path in the
# four public bots.
_PLAIN = {
    "gift_granted": "\U0001f381 A gift: {amount} free ⚡%CREDITS% have been added, "
                    "good until {date}: about {conversions} paid conversions in {convert} or big downloads "
                    "in {download}. /balance",
    "credit_updated": "\U0001f381 The balance has been updated from {before} ⚡ to {after} ⚡!",
}


# One of the sentences above, translated if this bot can.
def phrase(key: str, lang: str | None = None, **kwargs) -> str:
    i18n = _i18n()
    if i18n is not None:
        try:
            text = i18n.t(lang or "en", key, **kwargs)
            if text and text != key:
                return text
        except Exception:
            pass
    return names.branded(_PLAIN.get(key, key)).format(**kwargs)


def _language_of(user_id: int) -> str | None:
    fn = getattr(db, "get_user_language", None)
    if fn is None:
        return None
    try:
        return fn(user_id)
    except Exception:
        return None


# Who counts as "active" when a broadcast is aimed rather than sent to everybody.
BROADCAST_ACTIVE_DAYS = int(os.environ.get("FAMILY_BROADCAST_ACTIVE_DAYS", "7"))


def _everyone() -> list[int]:
    fn = getattr(db, "list_all_users", None)
    if fn is None:
        return []
    try:
        return fn()
    except Exception:
        logger.exception("Could not read this bot's user list")
        return []


# Everyone seen in the last `days`, or None if this bot cannot say.
def _recently_active(days: int) -> list[int] | None:
    fn = getattr(db, "active_user_ids_since", None)
    if fn is None:
        return None
    try:
        return fn(datetime.now(timezone.utc) - timedelta(days=days))
    except Exception:
        logger.exception("Could not read this bot's active users")
        return None


# Telegram's documented ceiling for bulk sends is about 30 messages a second.
BROADCAST_PER_SECOND = float(os.environ.get("FAMILY_BROADCAST_PER_SECOND", "20"))


# (delivered, skipped).
async def _send_to_each(context, targets, text_for) -> tuple[int, int]:
    delivered = skipped = 0
    delay = 1.0 / BROADCAST_PER_SECOND if BROADCAST_PER_SECOND > 0 else 0
    for user_id, chat_id in targets:
        text = text_for(user_id)
        if not text:
            skipped += 1
            continue
        try:
            await context.bot.send_message(chat_id=chat_id, text=text)
            delivered += 1
        except Exception as exc:
            skipped += 1
            logger.debug("Broadcast skipped %s: %s", chat_id, exc)
        if delay:
            await asyncio.sleep(delay)
    return delivered, skipped


# Sends one message to everyone this bot knows, as this bot.
async def _cmd_broadcast(context, args):
    aimed = bool(args) and args[0] == "--active"
    if aimed:
        args = args[1:]
    text = " ".join(args).strip()
    if not text:
        return "Usage: broadcast [--active] <text>", None, None

    if aimed:
        users = await asyncio.to_thread(_recently_active, BROADCAST_ACTIVE_DAYS)
        if users is None:
            return ("This bot cannot tell who is active, so --active would have "
                    "reached nobody. Nothing was sent."), None, None
        who = f"active in the last {BROADCAST_ACTIVE_DAYS} day(s)"
    else:
        users = await asyncio.to_thread(_everyone)
        who = "everyone this bot knows"

    if not users:
        return f"Nobody to broadcast to ({who}).", None, None
    delivered, skipped = await _send_to_each(
        context, ((uid, uid) for uid in users), lambda _uid: text,
    )
    return (
        f"Broadcast to {delivered} of {len(users)} user(s), {who}"
        + (f"; {skipped} unreachable." if skipped else "."),
        None, None,
    )


# ---- the gift: bonus credit for everyone, once ----
# One promotion at a time, once per person and key.
GIFT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")
# What _gift_args says of a key that does not fit GIFT_KEY_RE.
GIFT_KEY_RULE = "The key is 3-40 lowercase letters, digits or dashes, starting with a letter or digit."
GIFT_MAX_DAYS = 400
# Never real people: anonymous group admins, channels posting as themselves.
_GIFT_NOT_PEOPLE = {1087968824, 136817688, 777000}
GIFT_CREDITS_PER_CONVERSION = 10


# `YYYY-MM-DD` -> the moment the gift runs out: the end of that day, UTC.
def _gift_last_day(text: str) -> "datetime | None":
    try:
        day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return day + timedelta(days=1)


# (key, amount, expires_at, last day as written), or the sentence saying what is wrong.
def _gift_args(args: list[str]) -> "tuple[str, int, datetime, str] | str":
    if len(args) != 3:
        return "Usage: gift <key> <credits> <last day YYYY-MM-DD> [--go]"
    key, raw_amount, raw_day = args
    if not GIFT_KEY_RE.fullmatch(key):
        return GIFT_KEY_RULE
    amount = int(raw_amount) if re.fullmatch(r"[0-9]{1,6}", raw_amount) else 0
    if not 0 < amount <= GIFT_MAX_CREDIT:
        return f"The amount is a whole number of credits, 1 to {GIFT_MAX_CREDIT}."
    expires = _gift_last_day(raw_day)
    now = datetime.now(timezone.utc)
    if expires is None or not now + timedelta(days=1) <= expires <= now + timedelta(days=GIFT_MAX_DAYS + 1):
        return f"The last day is a date, YYYY-MM-DD, from tomorrow (UTC) to {GIFT_MAX_DAYS} days ahead."
    return key, amount, expires, raw_day


def _gift_already_given(key: str) -> set:
    prefix = f"stars:granted:{key}:"
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT key FROM {FAMILY_SCHEMA}.settings WHERE key LIKE %s", (prefix + "%",)
        ).fetchall()
    given = set()
    for (claim,) in rows:
        tail = claim[len(prefix):]
        if tail.lstrip("-").isdigit():
            given.add(int(tail))
    return given


# A sibling as somebody can tap it, from SIBLING_BOTS (the format shared_features documents), or its plain name.
def _bot_handle(bot) -> str:
    for entry in os.environ.get("SIBLING_BOTS", "").split(","):
        parts = entry.strip().split(":")
        if len(parts) == 3 and parts[0] == bot.key and parts[2].strip().lstrip("@"):
            return "@" + parts[2].strip().lstrip("@")
    return bot.title


def gift_notice(lang: "str | None", amount: int, expires_at: datetime) -> str:
    last_day = expires_at - timedelta(days=1)
    return phrase(
        "gift_granted", lang, amount=amount, date=last_day.strftime("%d.%m.%Y"),
        conversions=max(1, amount // GIFT_CREDITS_PER_CONVERSION),
        convert=_bot_handle(names.CONVERT),
        download=_bot_handle(names.DOWNLOAD),
    )


async def _cmd_gift(context, args):
    go = "--go" in args
    parsed = _gift_args([a for a in args if a != "--go"])
    if isinstance(parsed, str):
        return parsed, None, None
    key, amount, expires, raw_day = parsed
    fn = getattr(db, "list_all_users", None)
    if fn is None:
        return "This bot keeps no list of its users, so it has nobody to give to.", None, None
    try:
        users = [uid for uid in await asyncio.to_thread(fn)
                 if isinstance(uid, int) and uid > 0 and uid not in _GIFT_NOT_PEOPLE]
    except Exception as exc:
        return f"Could not read this bot's users ({type(exc).__name__}); nothing was given.", None, None
    users = list(dict.fromkeys(users))
    given = await asyncio.to_thread(_gift_already_given, key)
    due = [uid for uid in users if uid not in given]
    head = (f"Gift '{key}': {amount} ⚡ of bonus credit each, good until {raw_day} "
            f"(the end of that day, UTC).")

    if not go:
        return (
            f"{head}\nThis bot knows {len(users)} people; {len(due)} would get it now "
            f"({len(users) - len(due)} already have it, from this bot or another), "
            f"{len(due) * amount} ⚡ in all.\nNothing was given: this was only the count.\n\n"
            f"What each of them is told (in their own language; English here):\n"
            f"{gift_notice('en', amount, expires)}",
            None, None,
        )

    granted = already = failed = told = unreachable = 0
    delay = 1.0 / BROADCAST_PER_SECOND if BROADCAST_PER_SECOND > 0 else 0
    for uid in due:
        try:
            balance = await asyncio.to_thread(grant_bonus_once, uid, amount, key, expires)
        except Exception as exc:
            failed += 1
            logger.warning("Gift %s: could not give it to one person (%s)", key, type(exc).__name__)
            continue
        if balance is None:
            already += 1
            continue
        granted += 1
        try:
            lang = await asyncio.to_thread(_language_of, uid)
            await context.bot.send_message(chat_id=uid, text=gift_notice(lang, amount, expires))
            told += 1
        except Exception as exc:
            unreachable += 1
            logger.debug("Gift %s: a notice could not be delivered (%s)", key, type(exc).__name__)
        if delay:
            await asyncio.sleep(delay)
    out = (f"{head}\nGave it to {granted} people ({granted * amount} ⚡) and told {told} of them"
           + (f"; {unreachable} could not be reached but have the credit" if unreachable else "")
           + f". {len(users) - len(due) + already} already had it.")
    if failed:
        out += f"\n{failed} failed (database errors, see the log); run the same command again to finish them."
    return out, None, None


COMMANDS = {
    "ping": _cmd_ping,
    "status": _cmd_status,
    "errors": _cmd_errors,
    "users": _cmd_users,
    "dbdump": _cmd_dbdump,
    "versions": _cmd_versions,
    "whois": _cmd_whois,
    "message": _cmd_message,
    "logs": _cmd_logs,
    "restart": _cmd_restart,
    "softstop": _cmd_softstop,
    "softstopbot": _cmd_softstopbot,
    "crashtest": _cmd_crashtest,
    "broadcast": _cmd_broadcast,
    "gift": _cmd_gift,
    "tellcredit": _cmd_tellcredit,
}

COMMAND_HELP = {
    "ping": "is it alive, and for how long",
    "status": "uptime, host, crash count, active users",
    "errors": "errors since that bot last started",
    "users": "active users -- users [hours], default 24",
    "dbdump": "that bot's own tables as a zip of CSVs",
    "versions": "versions [name] -- the installed packages as a requirements file, or the lines matching name",
    "whois": "whois <user_id> -- look a user up through that bot",
    "message": "message <user_id> <text> -- DM someone as that bot",
    "logs": "logs [n] [bot|problems] -- tail errors.log, bot.log with 'bot', problems.log with 'problems'",
    "restart": "restart that bot's process (its whole service) once nobody is using it; 'restart force' restarts that bot alone, at once",
    "softstop": "stop that bot's process (its whole service) and stay down, only if nobody is using it",
    "softstopbot": "stop only that bot, if nobody is using it; the rest of its service carries on",
    "crashtest": "raise on purpose, to check the crash alert still works",
    "broadcast": "broadcast [--active] <text> -- one message as that bot; --active aims it at recent users only",
    "gift": "gift <key> <credits> <last day YYYY-MM-DD> [--go] -- bonus credit for everyone, once each; counts unless --go",
    "tellcredit": "tellcredit <user_id> <before> <after> -- tell one person, as that bot, that the balance changed",
}


async def _active_users_since(since) -> int:
    fn = getattr(db, "count_active_users_since", None)
    if fn is None:
        return 0
    try:
        return await asyncio.to_thread(fn, since)
    except Exception:
        return 0


def _format_delta(delta: timedelta) -> str:
    days, rem = divmod(int(delta.total_seconds()), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


# FOR UPDATE SKIP LOCKED so two copies of the same bot (a laptop one and a deployed one both pointed at the same
# database) can't run the same command twice.
def _claim_next_command() -> tuple[int, str, str] | None:
    with _connect() as conn:
        cur = conn.execute(
            f"""
            UPDATE {FAMILY_SCHEMA}.commands SET status = 'running', claimed_at = now()
            WHERE id = (
                SELECT id FROM {FAMILY_SCHEMA}.commands
                WHERE target_bot = %s AND status = 'pending'
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            RETURNING id, command, args
            """,
            (_bot_id,),
        )
        row = cur.fetchone()
        conn.commit()
        return row


# ---- a bot handing something to ManagerBot ----
# The queue the other way round: ManagerBot rides the same bus, so a bot can queue a command for it. `args` names the
# payload; it must hold nothing private, since it is logged.
MANAGER_ID = names.MANAGER.bus_id


# Whether ManagerBot is running and knows this command (an older one, during a deploy, does not).
def manager_takes(command: str) -> bool:
    if not _enabled:
        return False
    with _connect() as conn:
        row = conn.execute(
            f"SELECT commands FROM {FAMILY_SCHEMA}.heartbeats "
            f"WHERE bot_id = %s AND last_seen > now() - make_interval(secs => %s)",
            (MANAGER_ID, HEARTBEAT_SECONDS * 2 + 10)).fetchone()
    return bool(row) and command in (row[0] or "").split(",")


def hand_to_manager(command: str, args: str, payload: str, file_name: "str | None" = None,
                    data: "bytes | None" = None) -> None:
    with _connect() as conn:
        conn.execute(
            f"INSERT INTO {FAMILY_SCHEMA}.commands (target_bot, command, args, output, file_name, file_bytes) "
            f"VALUES (%s, %s, %s, %s, %s, %s)", (MANAGER_ID, command, args, payload, file_name, data))
        conn.commit()


# ManagerBot's side: the payload of the command it is running, or None.
def handed_over(command: str, args: str) -> "tuple[str, str | None, bytes | None] | None":
    with _connect() as conn:
        return conn.execute(
            f"SELECT output, file_name, file_bytes FROM {FAMILY_SCHEMA}.commands "
            f"WHERE target_bot = %s AND command = %s AND args = %s AND status = 'running' "
            f"ORDER BY id DESC LIMIT 1", (MANAGER_ID, command, args)).fetchone()


def _finish_command(command_id: int, ok: bool, output: str, file_name, file_bytes) -> None:
    with _connect() as conn:
        conn.execute(
            f"""
            UPDATE {FAMILY_SCHEMA}.commands
            SET status = %s, ok = %s, output = %s, file_name = %s, file_bytes = %s, finished_at = now()
            WHERE id = %s
            """,
            ("done" if ok else "failed", ok, output[:60000], file_name, file_bytes, command_id),
        )
        conn.commit()


# ManagerBot's result pump collects this on its next pass.
_STOP_COMMANDS = frozenset({"softstop", "softstopbot", "restart"})
_running_here: dict = {}


def running_here() -> int:
    return sum(1 for command in _running_here.values() if command not in _STOP_COMMANDS)


async def _run_one_command(context, row) -> None:
    command_id, command, raw_args = row
    handler = COMMANDS.get(command)
    logger.info("ManagerBot asked for: %s %s", command, raw_args)
    _running_here[command_id] = command
    try:
        if handler is None:
            ok, output, name, data = False, f"Unknown command '{command}'.", None, None
        else:
            output, name, data = await handler(context, raw_args.split())
            ok = True
    except Exception as exc:
        logger.exception("Family command %r failed", command)
        ok, output, name, data = False, f"{type(exc).__name__}: {exc}", None, None
    finally:
        _running_here.pop(command_id, None)

    try:
        await asyncio.to_thread(_finish_command, command_id, ok, output, name, data)
    except Exception:
        logger.exception("Could not write the result of family command %s back", command_id)


MAX_COMMANDS_PER_PASS = int(os.environ.get("FAMILY_MAX_COMMANDS_PER_PASS", "10"))


async def _poll_commands(context) -> None:
    ran = 0
    for _ in range(MAX_COMMANDS_PER_PASS):
        try:
            row = await asyncio.to_thread(_claim_next_command)
        except Exception:
            logger.debug("Family command poll failed (database unreachable?)", exc_info=True)
            break
        if not row:
            break
        await _run_one_command(context, row)
        ran += 1
    if ran:
        # Commands cluster -- one arriving means another probably is too.
        mark_bus_active()


_last_bus_poll_at = 0.0


async def _bus_tick(context) -> None:
    global _last_bus_poll_at
    due = BUS_POLL_ACTIVE_SECONDS if bus_is_active() else BUS_POLL_IDLE_SECONDS
    now = time.monotonic()
    if now - _last_bus_poll_at < due:
        return
    _last_bus_poll_at = now
    await _poll_commands(context)


async def _send_heartbeat(context) -> None:
    try:
        importlib.import_module("resources").note_memory()
    except Exception:
        logger.debug("Could not read memory", exc_info=True)
    try:
        await asyncio.to_thread(write_heartbeat)
    except Exception:
        logger.debug("Heartbeat failed (database unreachable?)", exc_info=True)
        return
    if _outbox:
        try:
            sent = await asyncio.to_thread(flush_outbox)
            logger.info("Sent %d event(s) held while the database was unreachable.", sent)
        except Exception:
            logger.debug("Held events could not be sent yet", exc_info=True)


# ---- Housekeeping -- every bot tidies up after itself ----
def _prune_family_rows() -> tuple[int, int, int, int]:
    with _connect() as conn:
        cur = conn.execute(
            f"DELETE FROM {FAMILY_SCHEMA}.commands "
            f"WHERE target_bot = %s AND delivered = TRUE "
            f"AND finished_at < now() - make_interval(hours => %s)",
            (_bot_id, COMMAND_RETENTION_HOURS),
        )
        commands = cur.rowcount
        cur = conn.execute(
            f"DELETE FROM {FAMILY_SCHEMA}.events "
            f"WHERE bot_id = %s AND notified = TRUE "
            f"AND occurred_at < now() - make_interval(days => %s)",
            (_bot_id, EVENT_RETENTION_DAYS),
        )
        events = cur.rowcount
        cur = conn.execute(
            f"DELETE FROM {FAMILY_SCHEMA}.usage_samples "
            f"WHERE bot_id = %s AND sampled_at < now() - make_interval(days => %s)",
            (_bot_id, USAGE_RETENTION_DAYS),
        )
        samples = cur.rowcount
        # Button-tap counts live as long as the usage samples do.
        cur = conn.execute(
            f"DELETE FROM {FAMILY_SCHEMA}.button_taps "
            f"WHERE bot_id = %s AND day < (now() AT TIME ZONE 'UTC')::date - %s",
            (_bot_id, USAGE_RETENTION_DAYS),
        )
        taps = cur.rowcount
        conn.execute(
            f"DELETE FROM {FAMILY_SCHEMA}.daily_stats "
            f"WHERE bot_id = %s AND day < (now() AT TIME ZONE 'UTC')::date - %s",
            (_bot_id, STATS_RETENTION_DAYS),
        )
        conn.commit()
    return commands, events, samples, taps


def _prune() -> str:
    commands, events, samples, taps = _prune_family_rows()
    parts = [f"{commands} command(s)", f"{events} event(s)", f"{samples} usage sample(s)",
             f"{taps} button tap row(s)"]
    try:
        parts.append(f"{expire_bonus_credit()} expired bonus credit")
    except Exception:
        logger.debug("Could not expire bonus credit", exc_info=True)
    # The volunteered halves of old problem reports, and then the old rows.
    try:
        parts.append(f"{prune_problem_reports()} problem row(s)")
    except Exception:
        logger.debug("Could not prune problem reports", exc_info=True)
    try:
        parts.append(f"{prune_feedback()} feedback row(s)")
    except Exception:
        logger.debug("Could not prune feedback", exc_info=True)
    own = getattr(db, "prune_old_data", None)
    if own is not None:
        parts.append(f"{own()} activity row(s)")
    return ", ".join(parts)


async def _housekeeping(context) -> None:
    try:
        removed = await asyncio.to_thread(_prune)
    except Exception:
        logger.debug("Housekeeping pass failed (database unreachable?)", exc_info=True)
        return
    logger.info("Housekeeping: pruned %s.", removed)


# ---- Wiring ----
def attach(app, bot_id: str, display_name: str, start_time: datetime) -> None:
    global _bot_id, _display_name, _start_time, _enabled

    keep_recent_log_lines()

    if os.environ.get("FAMILY_BUS", "on").lower() in ("off", "0", "false", "no"):
        logger.info("Family bus disabled (FAMILY_BUS=off) -- running standalone.")
        return

    bot_id = os.environ.get("FAMILY_BOT_ID") or bot_id
    display_name = os.environ.get("FAMILY_LABEL") or display_name
    _bot_id, _display_name, _start_time = bot_id, display_name, start_time

    try:
        write_heartbeat()
    except Exception as exc:
        logger.warning(
            "Family bus unavailable for now (%s) -- this bot runs fine without it. The heartbeat "
            "keeps trying; ManagerBot reports it as down until the shared database answers.", exc,
        )

    _enabled = True
    lifecycle.add_work_source("family command(s)", running_here)

    sf = _monitoring()
    if sf and hasattr(sf, "set_event_hook"):
        sf.set_event_hook(report_event_soon)

    report_event_soon("info", "startup", f"{display_name} started on {HOSTNAME}.")

    if app.job_queue is None:
        logger.warning("No job queue -- install python-telegram-bot[job-queue]. Family bus is off.")
        _enabled = False
        return

    app.job_queue.run_repeating(_send_heartbeat, interval=HEARTBEAT_SECONDS, first=HEARTBEAT_SECONDS)

    # The command bus.
    app.job_queue.run_repeating(
        _bus_tick, interval=BUS_POLL_ACTIVE_SECONDS, first=BUS_POLL_ACTIVE_SECONDS
    )
    # A bot that has just started is usually about to be pinged by ManagerBot's roll-call.
    mark_bus_active()

    # First pass a minute in rather than at startup, so a restart loop cannot turn into a delete storm.
    app.job_queue.run_repeating(_housekeeping, interval=HOUSEKEEPING_SECONDS, first=60)
    logger.info(
        "Family bus on: heartbeat every %ss, commands polled (%ss busy / %ss idle), "
        "tidy-up every %ss.",
        HEARTBEAT_SECONDS, BUS_POLL_ACTIVE_SECONDS, BUS_POLL_IDLE_SECONDS, HOUSEKEEPING_SECONDS,
    )
