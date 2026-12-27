# AnonBot's tables.
import json
import logging
import os
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone


from database import (
    _column, check_database_url, connect, DATABASE_URL, DB_SCHEMA, ensure_schema, pooled, pooled_read,
)

_log = logging.getLogger(__name__)


def init_db(dsn: str = DATABASE_URL) -> None:
    for _problem in check_database_url(dsn):
        logging.getLogger(__name__).warning("%s", _problem)

    # A plain connection, so another database can be given.
    ensure_schema(dsn)
    with closing(connect(dsn)) as conn:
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
        amount = _column(conn, "star_transactions", "amount_stars")
        if amount is not None and amount[0] != "bigint":
            conn.execute("ALTER TABLE star_transactions ALTER COLUMN amount_stars TYPE BIGINT")
        if _column(conn, "star_transactions", "currency") is None:
            conn.execute("ALTER TABLE star_transactions ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'XTR'")
        # The payer's username.
        if _column(conn, "star_transactions", "username") is None:
            conn.execute("ALTER TABLE star_transactions ADD COLUMN IF NOT EXISTS username TEXT")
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
        # NULL: no language picked yet.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id BIGINT PRIMARY KEY,
                language TEXT,
                from_activity BOOLEAN NOT NULL DEFAULT FALSE
            )
            """
        )
        # Every row that exists before this column does gets FALSE, which is never pruned.
        if _column(conn, "user_settings", "from_activity") is None:
            conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS "
                         "from_activity BOOLEAN NOT NULL DEFAULT FALSE")
        # Whether this person has been told that reactions now reach the other side of a conversation.
        knows = _column(conn, "user_settings", "knows_reactions")
        if knows is None:
            conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS knows_reactions BOOLEAN")
        if knows is None or (knows[1] or "").lower() != "true":
            conn.execute("ALTER TABLE user_settings ALTER COLUMN knows_reactions SET DEFAULT TRUE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_links (
                owner_user_id BIGINT PRIMARY KEY,
                token TEXT NOT NULL UNIQUE,
                is_paused INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_conversations (
                id BIGSERIAL PRIMARY KEY,
                owner_user_id BIGINT NOT NULL,
                follower_user_id BIGINT NOT NULL,
                conv_number INTEGER NOT NULL,
                started_at TEXT NOT NULL,
                last_activity_at TEXT NOT NULL,
                last_owner_msg_id BIGINT,
                last_follower_msg_id BIGINT
            )
            """
        )
        # Set when the guest sends their FIRST message in a conversation.
        if _column(conn, "anon_conversations", "follower_first_msg_at") is None:
            conn.execute("ALTER TABLE anon_conversations ADD COLUMN IF NOT EXISTS follower_first_msg_at TEXT")
        # Replaced by the column above.
        if _column(conn, "anon_conversations", "owner_replied_at") is not None:
            conn.execute("ALTER TABLE anon_conversations DROP COLUMN IF EXISTS owner_replied_at")
        # Filed away, either by the inbox holder from /conversations or by prune_old_data once a conversation has been
        # silent long enough for its reply anchors to be removed. It is filing and nothing else: no message is ever
        # refused because of it, and the guest is never told.
        if _column(conn, "anon_conversations", "archived_at") is None:
            conn.execute("ALTER TABLE anon_conversations ADD COLUMN IF NOT EXISTS archived_at TEXT")
        # What /conversations reads: one inbox's threads, newest activity first.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_anon_conversations_pair "
            "ON anon_conversations (owner_user_id, follower_user_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_anon_conversations_owner_activity "
            "ON anon_conversations (owner_user_id, last_activity_at DESC)"
        )
        # Natural key for a conversation.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_anon_conversations_natural "
            "ON anon_conversations (owner_user_id, follower_user_id, conv_number)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_follower_state (
                follower_user_id BIGINT PRIMARY KEY,
                owner_user_id BIGINT NOT NULL,
                conversation_id BIGINT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_relay (
                chat_id BIGINT NOT NULL,
                message_id BIGINT NOT NULL,
                conversation_id BIGINT NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            )
            """
        )
        # True for the Reply button's ForceReply prompt, and only for that.
        if _column(conn, "anon_relay", "is_prompt") is None:
            conn.execute("ALTER TABLE anon_relay ADD COLUMN IF NOT EXISTS is_prompt BOOLEAN NOT NULL DEFAULT FALSE")
        # The message in the OTHER chat that this one is the same message as
        if _column(conn, "anon_relay", "peer_message_id") is None:
            conn.execute("ALTER TABLE anon_relay ADD COLUMN IF NOT EXISTS peer_message_id BIGINT")
        # "The first / newest message of THIS conversation in THIS chat".
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_anon_relay_conversation "
            "ON anon_relay (chat_id, conversation_id, message_id)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_blocks (
                owner_user_id BIGINT NOT NULL,
                follower_user_id BIGINT NOT NULL,
                blocked_at TEXT NOT NULL,
                PRIMARY KEY (owner_user_id, follower_user_id)
            )
            """
        )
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
        conn.execute("DROP TABLE IF EXISTS promo_seen")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_reports (
                id BIGSERIAL PRIMARY KEY,
                reported_at TEXT NOT NULL,
                conversation_id BIGINT,
                reporter_user_id BIGINT NOT NULL,
                reported_user_id BIGINT NOT NULL,
                message_id BIGINT NOT NULL,
                whole_conversation BOOLEAN NOT NULL DEFAULT FALSE,
                content JSONB,
                UNIQUE (reporter_user_id, message_id)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_anon_reports_reported ON anon_reports (reported_user_id, reported_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_anon_reports_reporter ON anon_reports (reporter_user_id, reported_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_report_counts (
                user_id BIGINT PRIMARY KEY,
                times_reported INTEGER NOT NULL DEFAULT 0,
                last_reported_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anon_bans (
                user_id BIGINT PRIMARY KEY,
                banned_at TEXT NOT NULL,
                report_id BIGINT
            )
            """
        )
        conn.commit()


# ---- /status active-user tracking ----
# One row per user per flush window.
def record_activity_batch(user_ids) -> None:
    people = sorted({int(u) for u in user_ids})
    if not people:
        return
    with pooled() as conn:
        conn.execute(
            "INSERT INTO activity_events (user_id, occurred_at) "
            "SELECT unnest(%s::bigint[]), now()",
            (people,),
        )
        conn.execute(
            "INSERT INTO user_settings (user_id, from_activity) "
            "SELECT unnest(%s::bigint[]), TRUE ON CONFLICT (user_id) DO NOTHING",
            (people,),
        )
        conn.commit()


def count_active_users_since(since) -> int:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM activity_events WHERE occurred_at >= %s",
            (since,),
        )
        return cur.fetchone()[0]


# Everyone with activity since `since`, as real Telegram ids.
def active_user_ids_since(since) -> list[int]:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT DISTINCT user_id FROM activity_events WHERE occurred_at >= %s", (since,),
        )
        return [int(row[0]) for row in cur.fetchall()]


# Everyone this bot could send an unprompted message to, as real ids.
def list_all_users() -> list[int]:
    with pooled_read() as conn:
        cur = conn.execute("SELECT user_id FROM user_settings")
        return [int(row[0]) for row in cur.fetchall()]


# None means the user hasn't picked a language yet (no row, or a row with no language set).
def get_user_language(user_id: int) -> str | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT language FROM user_settings WHERE user_id = %s", (int(user_id),)
        )
        row = cur.fetchone()
        return row[0] if row else None


def set_user_language(user_id: int, language: str) -> None:
    # An explicit choice ends the row's life as an activity-only one: it is never pruned (see from_activity).
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO user_settings (user_id, language, from_activity) VALUES (%s, %s, FALSE)
            ON CONFLICT (user_id) DO UPDATE SET language = excluded.language, from_activity = FALSE
            """,
            (int(user_id), language),
        )
        conn.commit()


# True exactly once for a person who has not been told about reactions, and marks them told in the same statement.
def claim_reactions_note(user_id: int) -> bool:
    with pooled() as conn:
        row = conn.execute(
            "UPDATE user_settings SET knows_reactions = TRUE "
            "WHERE user_id = %s AND knows_reactions IS NOT TRUE RETURNING user_id",
            (int(user_id),),
        ).fetchone()
        conn.commit()
    return row is not None


# (chat, message, conversation) to pass a reaction to, or None.
def get_reaction_route(chat_id: int, message_id: int) -> "dict | None":
    with pooled_read() as conn:
        row = conn.execute(
            """
            SELECT r.peer_message_id, c.id, c.owner_user_id, c.follower_user_id,
                   EXISTS (SELECT 1 FROM anon_blocks b
                           WHERE b.owner_user_id = c.owner_user_id
                             AND b.follower_user_id = c.follower_user_id)
            FROM anon_relay r
            JOIN anon_conversations c ON c.id = r.conversation_id
            WHERE r.chat_id = %s AND r.message_id = %s
            """,
            (int(chat_id), message_id),
        ).fetchone()
    if row is None or row[0] is None:
        return None
    return {"peer_message_id": int(row[0]), "conversation_id": int(row[1]),
            "owner_user_id": int(row[2]), "follower_user_id": int(row[3]),
            "blocked": bool(row[4])}


# Every copy of a message in the other chat, both sides, and whether the guest is blocked.
def get_edit_route(chat_id: int, message_id: int) -> "dict | None":
    with pooled_read() as conn:
        row = conn.execute(
            """
            SELECT c.id, c.conv_number, c.owner_user_id, c.follower_user_id,
                   EXISTS (SELECT 1 FROM anon_blocks b
                           WHERE b.owner_user_id = c.owner_user_id
                             AND b.follower_user_id = c.follower_user_id),
                   ARRAY(SELECT t.message_id FROM anon_relay t
                         WHERE t.conversation_id = r.conversation_id
                           AND t.peer_message_id = r.message_id
                           AND t.chat_id <> r.chat_id
                         ORDER BY t.message_id)
            FROM anon_relay r
            JOIN anon_conversations c ON c.id = r.conversation_id
            WHERE r.chat_id = %s AND r.message_id = %s
            """,
            (int(chat_id), message_id),
        ).fetchone()
    if row is None:
        return None
    return {"conversation_id": int(row[0]), "conv_number": row[1],
            "owner_user_id": int(row[2]), "follower_user_id": int(row[3]),
            "blocked": bool(row[4]), "twins": [int(m) for m in row[5] or ()]}


def forget_anon_relays(chat_id: int, message_ids) -> None:
    ids = list(message_ids)
    if not ids:
        return
    with pooled() as conn:
        conn.execute(
            "DELETE FROM anon_relay WHERE chat_id = %s AND message_id = ANY(%s::bigint[])",
            (int(chat_id), ids),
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
            (int(user_id), username,
             amount_stars, item, status, payload, currency, now, now),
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
                            WHERE t.user_id = %(payer)s AND t.status = 'paid')
            FROM bumped b
            """,
            {"uid": int(user_id), "payer": int(user_id)},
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
            (int(user_id), now),
        )
        conn.commit()


# The id of the nudge this bot pinned in that person's chat, if any.
def get_pinned_donation_message(user_id: int) -> int | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT pinned_message_id FROM donation_prompts WHERE user_id = %s",
            (int(user_id),),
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
            (int(user_id), message_id),
        )
        conn.commit()


# ---- AnonBot: anonymous-inbox links, conversations, reply routing, blocks ----
# (token, is_paused) for this inbox holder, creating the row on first use. The token never changes on its own -- only
# regenerate_anon_link() rolls it.
def get_or_create_anon_link(owner_user_id: int) -> tuple[str, bool]:
    owner = int(owner_user_id)
    with pooled() as conn:
        cur = conn.execute(
            "SELECT token, is_paused FROM anon_links WHERE owner_user_id = %s", (owner,)
        )
        row = cur.fetchone()
        if row:
            return row[0], bool(row[1])
        token = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO anon_links (owner_user_id, token, is_paused, created_at) "
            "VALUES (%s, %s, 0, %s) ON CONFLICT (owner_user_id) DO NOTHING",
            (owner, token,
             datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
        return token, False


# Fresh token -- invalidates the old link for NEW conversations.
def regenerate_anon_link(owner_user_id: int) -> tuple[str, bool]:
    token = uuid.uuid4().hex
    with pooled() as conn:
        cur = conn.execute(
            """
            INSERT INTO anon_links (owner_user_id, token, is_paused, created_at)
            VALUES (%s, %s, 0, %s)
            ON CONFLICT (owner_user_id) DO UPDATE SET token = excluded.token
            RETURNING token, is_paused
            """,
            (int(owner_user_id), token, datetime.now(timezone.utc).isoformat()),
        )
        row = cur.fetchone()
        conn.commit()
    return row[0], bool(row[1])


# Everything the "someone tapped a link" path needs to decide what to do.
def get_link_view(token: str, follower_user_id: int) -> tuple[int | None, bool, bool]:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT l.owner_user_id, l.is_paused,
                   EXISTS (SELECT 1 FROM anon_blocks b
                           WHERE b.owner_user_id = l.owner_user_id
                             AND b.follower_user_id = %s)
            FROM anon_links l WHERE l.token = %s
              AND NOT EXISTS (SELECT 1 FROM anon_bans x WHERE x.user_id = l.owner_user_id)
            """,
            (int(follower_user_id), token),
        )
        row = cur.fetchone()
        if not row:
            return None, False, False
        return int(row[0]), bool(row[1]), bool(row[2])


# (is this follower blocked, does the inbox still exist, the inbox holder's language).
def get_delivery_context(owner_user_id: int, follower_user_id: int) -> tuple[bool, bool, str | None]:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT EXISTS (SELECT 1 FROM anon_blocks
                           WHERE owner_user_id = %s AND follower_user_id = %s),
                   EXISTS (SELECT 1 FROM anon_links WHERE owner_user_id = %s)
                   AND NOT EXISTS (SELECT 1 FROM anon_bans WHERE user_id = %s),
                   (SELECT language FROM user_settings WHERE user_id = %s)
            """,
            (int(owner_user_id), int(follower_user_id),
             int(owner_user_id), int(owner_user_id), int(owner_user_id)),
        )
        blocked, inbox_exists, language = cur.fetchone()
        return bool(blocked), bool(inbox_exists), language


def set_anon_link_paused(owner_user_id: int, paused: bool) -> None:
    with pooled() as conn:
        conn.execute(
            "UPDATE anon_links SET is_paused = %s WHERE owner_user_id = %s",
            (int(paused), int(owner_user_id)),
        )
        conn.commit()


def get_anon_link_state(owner_user_id: int) -> dict | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT token, is_paused, created_at FROM anon_links WHERE owner_user_id = %s",
            (int(owner_user_id),),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {"token": row[0], "is_paused": bool(row[1]), "created_at": row[2]}


# Always creates a brand-new conversation row and points the follower's active-routing state at it.
def start_new_anon_conversation(owner_user_id: int, follower_user_id: int) -> dict:
    owner = int(owner_user_id)
    follower = int(follower_user_id)
    with pooled() as conn:
        # Numbered per inbox holder, not per (holder, follower) pair.
        cur = conn.execute(
            "SELECT COALESCE(MAX(conv_number), 0) FROM anon_conversations "
            "WHERE owner_user_id = %s",
            (owner,),
        )
        conv_number = cur.fetchone()[0] + 1
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            """
            INSERT INTO anon_conversations
                (owner_user_id, follower_user_id,
                 conv_number, started_at, last_activity_at,
                 last_owner_msg_id, last_follower_msg_id)
            VALUES (%s, %s, %s, %s, %s, NULL, NULL)
            RETURNING id
            """,
            (owner, follower, conv_number, now, now),
        )
        conversation_id = cur.fetchone()[0]
        conn.execute(
            """
            INSERT INTO anon_follower_state (follower_user_id, owner_user_id, conversation_id)
            VALUES (%s, %s, %s)
            ON CONFLICT (follower_user_id) DO UPDATE SET
                owner_user_id = excluded.owner_user_id, conversation_id = excluded.conversation_id
            """,
            (follower, owner, conversation_id),
        )
        conn.commit()
        return {
            "id": conversation_id, "conv_number": conv_number,
            "owner_user_id": owner_user_id, "follower_user_id": follower_user_id,
            "last_owner_msg_id": None, "last_follower_msg_id": None,
        }


# Where a follower's next un-prompted message should be routed -- 'active' meaning 'the conversation their most recent
# /start link tap pointed at', see start_new_anon_conversation().
def get_active_conversation_for_follower(follower_user_id: int) -> dict | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT owner_user_id, conversation_id FROM anon_follower_state WHERE follower_user_id = %s",
            (int(follower_user_id),),
        )
        row = cur.fetchone()
        if not row:
            return None
        owner_id, conversation_id = row
        cur = conn.execute(
            "SELECT conv_number, last_owner_msg_id, last_follower_msg_id, follower_first_msg_at "
            "FROM anon_conversations WHERE id = %s AND owner_user_id = %s",
            (conversation_id, owner_id),
        )
        conv_row = cur.fetchone()
        if not conv_row:
            return None
        return {
            "id": conversation_id, "owner_user_id": int(owner_id), "follower_user_id": follower_user_id,
            "conv_number": conv_row[0], "last_owner_msg_id": conv_row[1], "last_follower_msg_id": conv_row[2], "follower_first_msg_at": conv_row[3],
        }


# The conversation, with the REAL inbox holder and follower ids.
def get_conversation(conversation_id: int) -> dict | None:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT owner_user_id, follower_user_id, conv_number, last_owner_msg_id,
                   last_follower_msg_id, follower_first_msg_at, started_at,
                   last_activity_at, archived_at
            FROM anon_conversations WHERE id = %s
            """,
            (conversation_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "id": conversation_id, "owner_user_id": int(row[0]), "follower_user_id": int(row[1]),
            "conv_number": row[2], "last_owner_msg_id": row[3], "last_follower_msg_id": row[4],
            "follower_first_msg_at": row[5], "started_at": row[6],
            "last_activity_at": row[7], "archived_at": row[8],
        }


def record_anon_relays(chat_id: int, message_ids, conversation_id: int) -> None:
    ids = list(message_ids)
    if not ids:
        return
    with pooled() as conn:
        conn.execute(
            "INSERT INTO anon_relay (chat_id, message_id, conversation_id) "
            "SELECT %s, unnest(%s::bigint[]), %s "
            "ON CONFLICT (chat_id, message_id) DO UPDATE SET "
            "conversation_id = excluded.conversation_id",
            (int(chat_id), ids, conversation_id),
        )
        conn.commit()


def forget_anon_relay(chat_id: int, message_id: int) -> None:
    with pooled() as conn:
        conn.execute(
            "DELETE FROM anon_relay WHERE chat_id = %s AND message_id = %s",
            (int(chat_id), message_id),
        )
        conn.commit()


# Everything one relayed message leaves behind, in one statement.
def record_relay_and_touch(
    conversation_id: int,
    owner_chat_id: int, owner_message_ids,
    follower_chat_id: int, follower_message_ids,
    last_owner_msg_id: int, last_follower_msg_id: int,
) -> None:
    with pooled() as conn:
        conn.execute(
            """
            WITH written AS (
                INSERT INTO anon_relay (chat_id, message_id, conversation_id, peer_message_id)
                SELECT chat_id, message_id, %(conv)s, peer FROM (
                    SELECT %(ochat)s::bigint AS chat_id, unnest(%(oids)s::bigint[]) AS message_id,
                           %(fmsg)s::bigint AS peer
                    UNION ALL
                    SELECT %(fchat)s::bigint, unnest(%(fids)s::bigint[]), %(omsg)s::bigint
                ) s
                ON CONFLICT (chat_id, message_id) DO UPDATE
                   SET conversation_id = excluded.conversation_id,
                       peer_message_id = excluded.peer_message_id
            )
            UPDATE anon_conversations
               SET last_owner_msg_id = %(omsg)s, last_follower_msg_id = %(fmsg)s,
                   last_activity_at = %(now)s, archived_at = NULL
             WHERE id = %(conv)s
            """,
            {
                "conv": conversation_id,
                "ochat": int(owner_chat_id), "oids": list(owner_message_ids),
                "fchat": int(follower_chat_id), "fids": list(follower_message_ids),
                "omsg": last_owner_msg_id, "fmsg": last_follower_msg_id,
                "now": datetime.now(timezone.utc).isoformat(),
            },
        )
        conn.commit()


# Records that the guest has now sent their opening message.
def mark_follower_opened(conversation_id: int, chat_id: int) -> int | None:
    with pooled() as conn:
        cur = conn.execute(
            "UPDATE anon_conversations SET follower_first_msg_at = %s "
            "WHERE id = %s AND follower_first_msg_at IS NULL "
            "RETURNING (SELECT min(message_id) FROM anon_relay "
            "           WHERE chat_id = %s AND conversation_id = %s)",
            (datetime.now(timezone.utc).isoformat(), conversation_id,
             int(chat_id), conversation_id),
        )
        row = cur.fetchone()
        conn.commit()
        return row[0] if row else None


# The Cancel button under the line a link tap opens with. The inbox holder was never told about it, so there is nothing
# on their side to undo.
def cancel_unopened_conversation(conversation_id: int, follower_user_id: int) -> bool:
    with pooled() as conn:
        cur = conn.execute(
            "DELETE FROM anon_conversations "
            "WHERE id = %s AND follower_user_id = %s AND follower_first_msg_at IS NULL "
            "AND last_follower_msg_id IS NULL AND last_owner_msg_id IS NULL",
            (conversation_id, int(follower_user_id)),
        )
        if cur.rowcount == 0:
            conn.rollback()
            return False
        conn.execute("DELETE FROM anon_relay WHERE conversation_id = %s", (conversation_id,))
        conn.execute(
            "DELETE FROM anon_follower_state WHERE follower_user_id = %s AND conversation_id = %s",
            (int(follower_user_id), conversation_id),
        )
        conn.commit()
        return True


# How many conversations this user is the inbox holder of, counting only the ones something was actually said in. That
# pushed an inbox holder into the ambiguous branch on the strength of conversations that had never contained a word.
def count_owner_conversations(owner_user_id: int) -> int:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT count(*) FROM anon_conversations WHERE owner_user_id = %s "
            "AND (follower_first_msg_at IS NOT NULL OR last_owner_msg_id IS NOT NULL)",
            (int(owner_user_id),),
        )
        return cur.fetchone()[0]


# Everything handle_message needs to route one un-replied message, in a single round trip.
def get_routing_context(user_id: int, chat_id: int) -> dict:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            WITH state AS (
                SELECT owner_user_id, conversation_id
                FROM anon_follower_state WHERE follower_user_id = %(uid)s
            )
            SELECT
              s.owner_user_id, s.conversation_id,
              c.conv_number, c.last_owner_msg_id, c.last_follower_msg_id, c.follower_first_msg_at,
              (SELECT count(*) FROM anon_conversations o
                WHERE o.owner_user_id = %(uid)s
                  AND (o.follower_first_msg_at IS NOT NULL OR o.last_owner_msg_id IS NOT NULL)),
              (SELECT r.conversation_id FROM anon_relay r
                WHERE r.chat_id = %(chat)s
                ORDER BY r.message_id DESC LIMIT 1),
              -- The newest thing this bot put in this chat for the ACTIVE
              -- conversation, which is the message a refusal points at. A
              -- refusal that says "reply to the message you are answering"
              -- without saying which one is the frustrating half of this
              -- rule; sending it as a reply to this id makes it visible.
              (SELECT r.message_id FROM anon_relay r
                WHERE r.chat_id = %(chat)s AND r.conversation_id = s.conversation_id
                ORDER BY r.message_id DESC LIMIT 1)
            FROM (SELECT 1) AS one
            LEFT JOIN state s ON TRUE
            LEFT JOIN anon_conversations c
                   ON c.id = s.conversation_id AND c.owner_user_id = s.owner_user_id
            """,
            {"uid": int(user_id), "chat": int(chat_id)},
        )
        row = cur.fetchone()
        owner_id, conversation_id = row[0], row[1]
        active = None
        if conversation_id is not None and row[2] is not None:
            active = {
                "id": conversation_id, "owner_user_id": int(owner_id), "follower_user_id": user_id,
                "conv_number": row[2], "last_owner_msg_id": row[3],
                "last_follower_msg_id": row[4], "follower_first_msg_at": row[5],
            }
        newest = row[7]
        newest_is_active = newest is None or newest == conversation_id
        return {"active": active, "owned": row[6] or 0,
                "newest_is_active": newest_is_active,
                "active_anchor": row[8]}


# This message's relay row: which conversation it belongs to.
def get_relay_row(chat_id: int, message_id: int) -> "dict | None":
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT conversation_id, peer_message_id FROM anon_relay "
            "WHERE chat_id = %s AND message_id = %s",
            (int(chat_id), message_id),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return {"conversation_id": row[0], "peer_message_id": row[1]}


# Which conversation this message in this chat belongs to, if any.
def get_conversation_for_relay(chat_id: int, message_id: int) -> "int | None":
    row = get_relay_row(chat_id, message_id)
    return row["conversation_id"] if row else None


# Forgets where this follower's next un-replied message was going to be routed.
def clear_follower_state(follower_user_id: int) -> bool:
    with pooled() as conn:
        cur = conn.execute(
            "DELETE FROM anon_follower_state WHERE follower_user_id = %s",
            (int(follower_user_id),),
        )
        conn.commit()
        return cur.rowcount > 0


def set_anon_blocked(owner_user_id: int, follower_user_id: int, blocked: bool) -> None:
    owner = int(owner_user_id)
    follower = int(follower_user_id)
    with pooled() as conn:
        if blocked:
            conn.execute(
                "INSERT INTO anon_blocks (owner_user_id, follower_user_id, blocked_at) VALUES (%s, %s, %s) "
                "ON CONFLICT (owner_user_id, follower_user_id) DO NOTHING",
                (owner, follower, datetime.now(timezone.utc).isoformat()),
            )
        else:
            conn.execute(
                "DELETE FROM anon_blocks WHERE owner_user_id = %s AND follower_user_id = %s",
                (owner, follower),
            )
        conn.commit()


# Blocked guests, each as (a conversation id to address them by, the conversation numbers they used).
def list_anon_blocks_with_conversations(owner_user_id: int) -> list[tuple[int | None, list[int]]]:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT MIN(c.id),
                   COALESCE(ARRAY_AGG(c.conv_number ORDER BY c.conv_number)
                            FILTER (WHERE c.conv_number IS NOT NULL), '{}')
            FROM anon_blocks b
            LEFT JOIN anon_conversations c
                   ON c.owner_user_id = b.owner_user_id
                  AND c.follower_user_id = b.follower_user_id
            WHERE b.owner_user_id = %s
            GROUP BY b.follower_user_id, b.blocked_at
            ORDER BY b.blocked_at DESC
            """,
            (int(owner_user_id),),
        )
        return [(row[0], list(row[1])) for row in cur.fetchall()]


# ---- the inbox holder's own view of the inbox (/conversations) ----
# Three states, and they do not overlap: open, archived, blocked.
CONVERSATIONS_PER_PAGE = 6

# A conversation only counts once somebody has said something in it.
_LIVE_CONVERSATIONS = """
    FROM anon_conversations c
    LEFT JOIN anon_blocks b
           ON b.owner_user_id = c.owner_user_id
          AND b.follower_user_id = c.follower_user_id
   WHERE c.owner_user_id = %(owner)s
     AND (c.follower_first_msg_at IS NOT NULL OR c.last_owner_msg_id IS NOT NULL)
"""


# How many of this inbox's threads are open, archived and blocked.
def count_owner_conversation_states(owner_user_id: int) -> dict:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT
              count(*) FILTER (WHERE b.follower_user_id IS NULL AND c.archived_at IS NULL),
              count(*) FILTER (WHERE b.follower_user_id IS NULL AND c.archived_at IS NOT NULL),
              count(*) FILTER (WHERE b.follower_user_id IS NOT NULL)
            """
            + _LIVE_CONVERSATIONS,
            {"owner": int(owner_user_id)},
        )
        row = cur.fetchone()
        return {"open": row[0] or 0, "archived": row[1] or 0, "blocked": row[2] or 0}


# One page of the inbox's threads, whichever tab is open, newest activity first.
def list_owner_conversations(owner_user_id: int, archived: bool = False,
                             offset: int = 0, limit: int = CONVERSATIONS_PER_PAGE) -> list[dict]:
    with pooled_read() as conn:
        cur = conn.execute(
            """
            SELECT c.id, c.conv_number, c.started_at, c.last_activity_at, c.archived_at
            """
            + _LIVE_CONVERSATIONS
            + """
     AND b.follower_user_id IS NULL
     AND (c.archived_at IS NOT NULL) = %(archived)s
   ORDER BY c.last_activity_at DESC, c.conv_number DESC
   LIMIT %(limit)s OFFSET %(offset)s
            """,
            {"owner": int(owner_user_id), "archived": archived,
             "limit": limit, "offset": max(0, offset)},
        )
        return [
            {"id": r[0], "conv_number": r[1], "started_at": r[2],
             "last_activity_at": r[3], "archived_at": r[4]}
            for r in cur.fetchall()
        ]


# File a conversation away, or bring it back.
def set_conversation_archived(conversation_id: int, owner_user_id: int, archived: bool) -> bool:
    with pooled() as conn:
        cur = conn.execute(
            "UPDATE anon_conversations SET archived_at = %s "
            "WHERE id = %s AND owner_user_id = %s",
            (datetime.now(timezone.utc).isoformat() if archived else None,
             conversation_id, int(owner_user_id)),
        )
        changed = cur.rowcount > 0
        conn.commit()
        return changed


# The earliest message of this conversation still on record in this chat, which is what "go to the start" scrolls to.
def first_relay_message(chat_id: int, conversation_id: int) -> int | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT min(message_id) FROM anon_relay "
            "WHERE chat_id = %s AND conversation_id = %s",
            (int(chat_id), conversation_id),
        )
        row = cur.fetchone()
        return row[0] if row else None


# Counts only conversations something was actually said in.
def get_anon_stats(owner_user_id: int) -> dict:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT COUNT(DISTINCT follower_user_id), COUNT(*) FROM anon_conversations "
            "WHERE owner_user_id = %s "
            "AND (follower_first_msg_at IS NOT NULL OR last_owner_msg_id IS NOT NULL)",
            (int(owner_user_id),),
        )
        distinct_followers, conversations = cur.fetchone()
        return {"distinct_followers": distinct_followers or 0, "conversations": conversations or 0}


# ---- housekeeping ----
ACTIVITY_RETENTION_DAYS = int(os.environ.get("ACTIVITY_RETENTION_DAYS", "90"))
RELAY_RETENTION_DAYS = int(os.environ.get("RELAY_RETENTION_DAYS", "30"))
# ---- reports and bars ----
# A person can report a message to the operator (bot.py has the flow).
REPORT_RETENTION_DAYS = 90
# How many reports one person can send in 24 hours.
REPORTS_PER_DAY = int(os.environ.get("REPORTS_PER_DAY", "10"))


def _days_ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


# The report's number and report_patterns(), or "already" (that person reported that message before) or "limit".
def save_report(reporter_id: int, reported_id: int, conversation_id: int, message_id: int,
                content: dict, whole: bool) -> "dict | str":
    reporter, reported = int(reporter_id), int(reported_id)
    now = datetime.now(timezone.utc).isoformat()
    with pooled() as conn:
        if conn.execute("SELECT 1 FROM anon_reports WHERE reporter_user_id = %s AND message_id = %s",
                        (reporter, message_id)).fetchone():
            return "already"
        today = conn.execute(
            "SELECT count(*) FROM anon_reports WHERE reporter_user_id = %s AND reported_at >= %s",
            (reporter, _days_ago(1)),
        ).fetchone()[0]
        if today >= REPORTS_PER_DAY:
            return "limit"
        row = conn.execute(
            """
            INSERT INTO anon_reports (reported_at, conversation_id, reporter_user_id, reported_user_id,
                                      message_id, whole_conversation, content)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (reporter_user_id, message_id) DO NOTHING
            RETURNING id
            """,
            (now, conversation_id, reporter, reported,
             message_id, whole, json.dumps(content, ensure_ascii=False)),
        ).fetchone()
        if row is None:
            conn.rollback()
            return "already"
        conn.execute(
            """
            INSERT INTO anon_report_counts (user_id, times_reported, last_reported_at)
            VALUES (%s, 1, %s)
            ON CONFLICT (user_id) DO UPDATE SET times_reported = anon_report_counts.times_reported + 1,
                                                last_reported_at = excluded.last_reported_at
            """,
            (reported, now),
        )
        conn.commit()
    return {"id": row[0], "reported_at": now, **report_patterns(reporter_id, reported_id)}


def report_patterns(reporter_id: int, reported_id: int) -> dict:
    reporter, reported = int(reporter_id), int(reported_id)
    since = _days_ago(REPORT_RETENTION_DAYS)
    with pooled_read() as conn:
        counted = dict(conn.execute(
            "SELECT user_id, times_reported FROM anon_report_counts WHERE user_id = ANY(%s)",
            ([reporter, reported],),
        ).fetchall())
        reporters = conn.execute(
            "SELECT count(DISTINCT reporter_user_id) FROM anon_reports "
            "WHERE reported_user_id = %s AND reported_at >= %s",
            (reported, since),
        ).fetchone()[0]
        filed, against = conn.execute(
            "SELECT count(*), count(DISTINCT reported_user_id) FROM anon_reports "
            "WHERE reporter_user_id = %s AND reported_at >= %s",
            (reporter, since),
        ).fetchone()
    return {"times_reported": counted.get(reported, 0), "reporters": reporters,
            "filed": filed, "filed_against": against,
            "reporter_times_reported": counted.get(reporter, 0)}


def _report(row) -> dict:
    report_id, at, conversation_id, reporter, reported, message_id, whole, content = row
    return {"id": report_id, "reported_at": at, "conversation_id": conversation_id,
            "reporter": reporter, "reported": reported, "message_id": message_id,
            "whole_conversation": bool(whole), "content": content if isinstance(content, dict) else {}}


# Newest first, for /reports.
def list_reports(limit: int = 10) -> list[dict]:
    with pooled_read() as conn:
        rows = conn.execute(
            "SELECT id, reported_at, conversation_id, reporter_user_id, reported_user_id, "
            "message_id, whole_conversation, content "
            "FROM anon_reports ORDER BY id DESC LIMIT %s",
            (limit,),
        ).fetchall()
    return [_report(row) for row in rows]


# One report, for the bar buttons on its card.
def get_report(report_id: int) -> "dict | None":
    with pooled_read() as conn:
        row = conn.execute(
            "SELECT id, reported_at, conversation_id, reporter_user_id, reported_user_id, "
            "message_id, whole_conversation, content "
            "FROM anon_reports WHERE id = %s",
            (report_id,),
        ).fetchone()
    return _report(row) if row else None


# Bars an account from the bot, or lifts the bar.
def set_banned(user_id: int, banned: bool, report_id: "int | None" = None) -> bool:
    person = int(user_id)
    with pooled() as conn:
        if banned:
            cur = conn.execute(
                "INSERT INTO anon_bans (user_id, banned_at, report_id) VALUES (%s, %s, %s) "
                "ON CONFLICT (user_id) DO NOTHING",
                (person, datetime.now(timezone.utc).isoformat(), report_id),
            )
        else:
            cur = conn.execute("DELETE FROM anon_bans WHERE user_id = %s", (person,))
        conn.commit()
        return cur.rowcount > 0


# Every barred account, for the check bot.py runs before every update.
def banned_ids() -> "set[int]":
    with pooled_read() as conn:
        return {row[0] for row in conn.execute("SELECT user_id FROM anon_bans").fetchall()}


# For /bans: newest bar first.
def list_bans() -> list[dict]:
    with pooled_read() as conn:
        rows = conn.execute(
            "SELECT user_id, banned_at, report_id FROM anon_bans ORDER BY banned_at DESC"
        ).fetchall()
    return [{"user_id": user_id, "banned_at": banned_at, "report_id": report_id}
            for user_id, banned_at, report_id in rows]


# One conversation's messages in one chat, oldest first, as the relay map knows them (rows marked as prompts left out).
def conversation_message_ids(chat_id: int, conversation_id: int) -> list[int]:
    with pooled_read() as conn:
        rows = conn.execute(
            "SELECT message_id FROM anon_relay WHERE chat_id = %s AND conversation_id = %s "
            "AND NOT is_prompt ORDER BY message_id",
            (int(chat_id), conversation_id),
        ).fetchall()
    return [row[0] for row in rows]


# Returns how many rows were removed.
def prune_old_data() -> int:
    with pooled() as conn:
        cur = conn.execute(
            "DELETE FROM activity_events WHERE occurred_at < now() - make_interval(days => %s)",
            (ACTIVITY_RETENTION_DAYS,),
        )
        removed = cur.rowcount
        # A settings row that exists only because its person was active (from_activity) goes with the last of that
        # activity.
        cur = conn.execute(
            "DELETE FROM user_settings s WHERE s.from_activity "
            "AND NOT EXISTS (SELECT 1 FROM activity_events a WHERE a.user_id = s.user_id)"
        )
        removed += cur.rowcount
        cur = conn.execute(
            """
            DELETE FROM anon_relay WHERE conversation_id IN (
                SELECT id FROM anon_conversations
                WHERE last_activity_at < to_char(
                    now() - make_interval(days => %s), 'YYYY-MM-DD"T"HH24:MI:SS'
                )
            )
            """,
            (RELAY_RETENTION_DAYS,),
        )
        removed += cur.rowcount
        # ...and the conversations those rows belonged to are archived, in the same pass and by the same rule.
        cur = conn.execute(
            """
            UPDATE anon_conversations SET archived_at = %s
             WHERE archived_at IS NULL
               AND last_activity_at < to_char(
                   now() - make_interval(days => %s), 'YYYY-MM-DD"T"HH24:MI:SS'
               )
            """,
            (datetime.now(timezone.utc).isoformat(), RELAY_RETENTION_DAYS),
        )
        archived = cur.rowcount
        cur = conn.execute("DELETE FROM anon_reports WHERE reported_at < %s",
                           (_days_ago(REPORT_RETENTION_DAYS),))
        removed += cur.rowcount
        conn.commit()
    if archived:
        logging.getLogger(__name__).info(
            "Archived %s conversation(s) with no reply anchors left", archived)
    return removed


# ---- erasing one person, on request ----
# What /deletemydata reaches -- see shared_features.py, which owns the command and the confirmation. Blocking; call
# through asyncio.to_thread.
def erase_user(user_id: int) -> int:
    removed = 0
    person = int(user_id)
    with pooled() as conn:
        cur = conn.execute(
            "SELECT id FROM anon_conversations WHERE owner_user_id = %s OR follower_user_id = %s",
            (person, person),
        )
        conversations = [row[0] for row in cur.fetchall()]
        if conversations:
            cur = conn.execute(
                "DELETE FROM anon_relay WHERE conversation_id = ANY(%s)", (conversations,)
            )
            removed += cur.rowcount or 0
            cur = conn.execute("DELETE FROM anon_conversations WHERE id = ANY(%s)", (conversations,))
            removed += cur.rowcount or 0
        # Written out rather than looped, so that no part of a statement here is assembled at runtime.
        for statement, params in (
            ("DELETE FROM anon_follower_state WHERE follower_user_id = %s OR owner_user_id = %s",
             (person, person)),
            ("DELETE FROM anon_blocks WHERE owner_user_id = %s OR follower_user_id = %s",
             (person, person)),
            ("DELETE FROM anon_links WHERE owner_user_id = %s", (person,)),
            ("DELETE FROM anon_reports WHERE reporter_user_id = %s OR reported_user_id = %s",
             (person, person)),
            ("DELETE FROM anon_report_counts WHERE user_id = %s", (person,)),
        ):
            cur = conn.execute(statement, params)
            removed += cur.rowcount or 0
        for table in ("user_settings", "donation_prompts", "activity_events"):
            cur = conn.execute(f"DELETE FROM {table} WHERE user_id = %s", (person,))
            removed += cur.rowcount or 0
        conn.execute(
            "UPDATE star_transactions SET username = NULL "
            "WHERE user_id = %s AND username IS NOT NULL",
            (int(user_id),),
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
