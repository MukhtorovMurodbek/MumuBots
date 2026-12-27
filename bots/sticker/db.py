# Postgres layer for StickerBot -- these tables are this bot's alone.
import logging
import os
import uuid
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
            CREATE TABLE IF NOT EXISTS packs (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                name TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                owner_username TEXT,
                owner_name TEXT
            )
            """
        )
        # The creator's username and display name when the pack was made.
        if _column(conn, "packs", "owner_username") is None:
            conn.execute("ALTER TABLE packs ADD COLUMN IF NOT EXISTS owner_username TEXT")
        if _column(conn, "packs", "owner_name") is None:
            conn.execute("ALTER TABLE packs ADD COLUMN IF NOT EXISTS owner_name TEXT")
        if _column(conn, "packs", "public") is None:
            conn.execute("ALTER TABLE packs ADD COLUMN IF NOT EXISTS public BOOLEAN NOT NULL DEFAULT FALSE")
        # Who has used the bot in which group chat.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS group_members (
                chat_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (chat_id, user_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pack_editors (
                pack_name TEXT NOT NULL,
                user_id BIGINT NOT NULL,
                added_at TEXT NOT NULL,
                PRIMARY KEY (pack_name, user_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pack_share_tokens (
                pack_name TEXT PRIMARY KEY,
                token TEXT NOT NULL UNIQUE
            )
            """
        )
        if _column(conn, "pack_share_tokens", "max_editors") is None:
            conn.execute("ALTER TABLE pack_share_tokens ADD COLUMN IF NOT EXISTS max_editors INTEGER "
                         f"NOT NULL DEFAULT {DEFAULT_MAX_EDITORS}")
        if _column(conn, "pack_share_tokens", "valid_days") is None:
            conn.execute("ALTER TABLE pack_share_tokens ADD COLUMN IF NOT EXISTS valid_days INTEGER "
                         f"DEFAULT {DEFAULT_VALID_DAYS}")
        if _column(conn, "pack_share_tokens", "expires_at") is None:
            conn.execute("ALTER TABLE pack_share_tokens ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ "
                         f"DEFAULT (now() + interval '{DEFAULT_VALID_DAYS} days')")
        # Whether the pack's co-editors may delete stickers.
        if _column(conn, "pack_share_tokens", "editors_delete") is None:
            conn.execute("ALTER TABLE pack_share_tokens ADD COLUMN IF NOT EXISTS editors_delete BOOLEAN "
                         "NOT NULL DEFAULT FALSE")
        # People the creator invited by @username who have not used the bot since.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pack_invites (
                pack_name TEXT NOT NULL,
                username_mark TEXT NOT NULL,
                username TEXT,
                added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (pack_name, username_mark)
            )
            """
        )
        if _column(conn, "pack_invites", "username") is None:
            conn.execute("ALTER TABLE pack_invites ADD COLUMN IF NOT EXISTS username TEXT")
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
        # NULL: no language picked yet.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id BIGINT PRIMARY KEY,
                language TEXT
            )
            """
        )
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
            "SELECT user_id FROM user_settings "
            "UNION "
            "SELECT DISTINCT user_id FROM activity_events"
        )
        return [int(r[0]) for r in cur.fetchall()]


# None means the user hasn't picked a language yet (no row, or a row with no language set).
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


def add_pack(
    user_id: int,
    name: str,
    title: str,
    owner_username: str | None = None,
    owner_name: str | None = None,
) -> None:
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO packs (user_id, name, title, created_at, owner_username, owner_name)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (user_id, name, title, datetime.now(timezone.utc).isoformat(), owner_username, owner_name),
        )
        conn.commit()


# Returns list of (name, title) for a user's own packs, newest first.
def get_user_packs(user_id: int) -> list[tuple[str, str]]:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT name, title FROM packs WHERE user_id = %s ORDER BY created_at DESC",
            (user_id,),
        )
        return cur.fetchall()


def get_pack_owner(name: str) -> int | None:
    with pooled_read() as conn:
        cur = conn.execute("SELECT user_id FROM packs WHERE name = %s", (name,))
        row = cur.fetchone()
        return row[0] if row else None


def get_pack_creator_info(name: str) -> dict | None:
    with pooled_read() as conn:
        cur = conn.execute(
            "SELECT user_id, title, created_at, owner_username, owner_name FROM packs WHERE name = %s",
            (name,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "owner_id": row[0],
            "title": row[1],
            "created_at": row[2],
            "owner_username": row[3],
            "owner_name": row[4],
        }


def get_pack_title(name: str) -> str | None:
    with pooled_read() as conn:
        cur = conn.execute("SELECT title FROM packs WHERE name = %s", (name,))
        row = cur.fetchone()
        return row[0] if row else None


def set_pack_title(name: str, title: str) -> None:
    with pooled() as conn:
        conn.execute("UPDATE packs SET title = %s WHERE name = %s", (title, name))
        conn.commit()


# Several at once, in one round trip: the titles /mypacks found changed on Telegram (see bot._refresh_pack_titles).
def set_pack_titles(titles: "dict[str, str]") -> None:
    with pooled() as conn:
        with conn.cursor() as cur:
            cur.executemany("UPDATE packs SET title = %s WHERE name = %s",
                            [(title, name) for name, title in titles.items()])
        conn.commit()


# ---- co-editing ----
# Records that user_id has been granted add-only access to pack_name (they opened a valid co-edit link).
def add_editor(pack_name: str, user_id: int) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO pack_editors (pack_name, user_id, added_at) VALUES (%s, %s, %s) "
            "ON CONFLICT (pack_name, user_id) DO NOTHING",
            (pack_name, user_id, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()


DEFAULT_MAX_EDITORS = 10
DEFAULT_VALID_DAYS = 7
# The choices the co-edit screen cycles through.
MAX_EDITORS_CHOICES = (3, 5, 10, 20, 50)
VALID_DAYS_CHOICES = (1, 7, 30, None)
# An invitation nobody has used is dropped after this many days.
INVITE_KEEP_DAYS = 30


# Everything the co-edit screen renders, on one connection, making the pack's link (with the defaults) if it has none.
def get_coedit_view(pack_name: str) -> dict:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO pack_share_tokens (pack_name, token, max_editors, valid_days, expires_at) "
            "VALUES (%s, %s, %s, %s, now() + make_interval(days => %s)) ON CONFLICT (pack_name) DO NOTHING",
            (pack_name, uuid.uuid4().hex, DEFAULT_MAX_EDITORS, DEFAULT_VALID_DAYS, DEFAULT_VALID_DAYS),
        )
        row = conn.execute(
            """
            SELECT t.token, p.title, p.id,
                   (SELECT COUNT(*) FROM pack_editors e WHERE e.pack_name = t.pack_name),
                   (SELECT COUNT(*) FROM pack_invites i WHERE i.pack_name = t.pack_name),
                   t.max_editors, t.valid_days, t.expires_at, t.editors_delete
              FROM pack_share_tokens t LEFT JOIN packs p ON p.name = t.pack_name
             WHERE t.pack_name = %s
            """,
            (pack_name,),
        ).fetchone()
        conn.commit()
    keys = ("token", "title", "pack_id", "editors", "invited", "max_editors", "valid_days", "expires_at",
            "editors_delete")
    return dict(zip(keys, row))


# Generates a fresh token for the pack, invalidating the old link, valid for the pack's period again from now.
def reset_share_token(pack_name: str) -> str:
    token = uuid.uuid4().hex
    with pooled() as conn:
        conn.execute(
            """
            INSERT INTO pack_share_tokens (pack_name, token, max_editors, valid_days, expires_at)
            VALUES (%(name)s, %(token)s, %(most)s, %(days)s, now() + make_interval(days => %(days)s))
            ON CONFLICT (pack_name) DO UPDATE SET
                token = excluded.token,
                expires_at = CASE WHEN pack_share_tokens.valid_days IS NULL THEN NULL
                                  ELSE now() + make_interval(days => pack_share_tokens.valid_days) END
            """,
            {"name": pack_name, "token": token, "most": DEFAULT_MAX_EDITORS, "days": DEFAULT_VALID_DAYS},
        )
        conn.commit()
    return token


# The link works for `days` from now (None: no limit).
def set_link_valid_days(pack_name: str, days: "int | None") -> None:
    get_coedit_view(pack_name)
    with pooled() as conn:
        conn.execute(
            "UPDATE pack_share_tokens SET valid_days = %(days)s, expires_at = CASE WHEN %(days)s::int IS NULL "
            "THEN NULL ELSE now() + make_interval(days => %(days)s::int) END WHERE pack_name = %(name)s",
            {"days": days, "name": pack_name},
        )
        conn.commit()


def set_max_editors(pack_name: str, most: int) -> None:
    get_coedit_view(pack_name)
    with pooled() as conn:
        conn.execute("UPDATE pack_share_tokens SET max_editors = %s WHERE pack_name = %s", (most, pack_name))
        conn.commit()


# Whether the pack's co-editors may delete stickers.
def set_editors_delete(pack_name: str, allowed: bool) -> None:
    get_coedit_view(pack_name)
    with pooled() as conn:
        conn.execute("UPDATE pack_share_tokens SET editors_delete = %s WHERE pack_name = %s",
                     (allowed, pack_name))
        conn.commit()


# Someone opened a co-edit link: (outcome, pack name).
def join_by_token(token: str, user_id: int) -> "tuple[str, str | None]":
    with pooled() as conn:
        row = conn.execute(
            "SELECT t.pack_name, p.user_id, t.max_editors, t.expires_at IS NOT NULL AND t.expires_at <= now() "
            "FROM pack_share_tokens t LEFT JOIN packs p ON p.name = t.pack_name "
            "WHERE t.token = %s FOR UPDATE OF t",
            (token,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return "invalid", None
        pack_name, owner_id, most, expired = row
        if owner_id is None:
            conn.rollback()
            return "gone", pack_name
        if owner_id == user_id:
            conn.rollback()
            return "own", pack_name
        if conn.execute("SELECT 1 FROM pack_editors WHERE pack_name = %s AND user_id = %s",
                        (pack_name, user_id)).fetchone():
            conn.rollback()
            return "already", pack_name
        if expired:
            conn.rollback()
            return "expired", pack_name
        taken = conn.execute(
            "SELECT (SELECT COUNT(*) FROM pack_editors WHERE pack_name = %(n)s) "
            "     + (SELECT COUNT(*) FROM pack_invites WHERE pack_name = %(n)s)",
            {"n": pack_name},
        ).fetchone()[0]
        if taken >= most:
            conn.rollback()
            return "full", pack_name
        conn.execute(
            "INSERT INTO pack_editors (pack_name, user_id, added_at) VALUES (%s, %s, %s) "
            "ON CONFLICT (pack_name, user_id) DO NOTHING",
            (pack_name, user_id, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
        return "joined", pack_name


# The co-edit screen's buttons carry the pack's number, not its name.
def pack_name_by_id(pack_id: int) -> "str | None":
    with pooled_read() as conn:
        row = conn.execute("SELECT name FROM packs WHERE id = %s", (pack_id,)).fetchone()
        return row[0] if row else None


def pack_editors(pack_name: str) -> "list[int]":
    with pooled_read() as conn:
        return [row[0] for row in conn.execute(
            "SELECT user_id FROM pack_editors WHERE pack_name = %s ORDER BY added_at, user_id",
            (pack_name,)).fetchall()]


def remove_editor(pack_name: str, user_id: int) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM pack_editors WHERE pack_name = %s AND user_id = %s", (pack_name, user_id))
        conn.commit()


# (name, title) of the packs this person co-edits, by title.
def shared_packs(user_id: int) -> "list[tuple[str, str]]":
    with pooled_read() as conn:
        return conn.execute(
            "SELECT p.name, p.title FROM pack_editors e JOIN packs p ON p.name = e.pack_name "
            "WHERE e.user_id = %s ORDER BY lower(p.title), p.name",
            (user_id,),
        ).fetchall()


# What an invitation is found by: the username without its @, in lower case (Telegram usernames are case-insensitive).
def _username_mark(username: str) -> str:
    return username.lstrip("@").lower()


# Invite these @usernames (already checked to look like usernames) to co-edit.
def add_invites(pack_name: str, usernames: "list[str]") -> "tuple[list[str], list[str]]":
    view = get_coedit_view(pack_name)
    room = view["max_editors"] - view["editors"] - view["invited"]
    invited, full = [], []
    with pooled() as conn:
        for name in usernames:
            mark = _username_mark(name)
            if conn.execute("SELECT 1 FROM pack_invites WHERE pack_name = %s AND username_mark = %s",
                            (pack_name, mark)).fetchone():
                invited.append(name)
                continue
            if room <= 0:
                full.append(name)
                continue
            conn.execute(
                # clock_timestamp(): now() is the transaction's start.
                "INSERT INTO pack_invites (pack_name, username_mark, username, added_at) "
                "VALUES (%s, %s, %s, clock_timestamp())",
                (pack_name, mark, name.lstrip("@")),
            )
            room -= 1
            invited.append(name)
        conn.commit()
    return invited, full


# (mark, @username) of the pack's pending invitations, oldest first.
def pack_invites(pack_name: str) -> "list[tuple[str, str]]":
    with pooled_read() as conn:
        rows = conn.execute(
            "SELECT username_mark, COALESCE(username, username_mark) FROM pack_invites WHERE pack_name = %s "
            "ORDER BY added_at, username_mark", (pack_name,)).fetchall()
    return [(mark, name) for mark, name in rows]


def remove_invite(pack_name: str, mark: str) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM pack_invites WHERE pack_name = %s AND username_mark = %s", (pack_name, mark))
        conn.commit()


# This person has used the bot.
def claim_invites(user_id: int, username: "str | None") -> "list[tuple[str, str]]":
    if not username:
        return []
    mark = _username_mark(username)
    with pooled() as conn:
        rows = conn.execute(
            "DELETE FROM pack_invites i USING packs p WHERE i.username_mark = %s AND p.name = i.pack_name "
            "RETURNING p.name, p.title, p.user_id",
            (mark,),
        ).fetchall()
        joined = []
        for name, title, owner_id in rows:
            if owner_id == user_id:
                continue
            conn.execute(
                "INSERT INTO pack_editors (pack_name, user_id, added_at) VALUES (%s, %s, %s) "
                "ON CONFLICT (pack_name, user_id) DO NOTHING",
                (name, user_id, datetime.now(timezone.utc).isoformat()),
            )
            joined.append((name, title))
        conn.commit()
    return joined


# Wipes all local traces of a pack (creator record, co-editors, share token).
def delete_pack_records(name: str) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM packs WHERE name = %s", (name,))
        conn.execute("DELETE FROM pack_editors WHERE pack_name = %s", (name,))
        conn.execute("DELETE FROM pack_share_tokens WHERE pack_name = %s", (name,))
        conn.execute("DELETE FROM pack_invites WHERE pack_name = %s", (name,))
        conn.commit()


# ---- public packs and group chats (group_mode.py) ----
def set_pack_public(name: str, public: bool) -> None:
    with pooled() as conn:
        conn.execute("UPDATE packs SET public = %s WHERE name = %s", (public, name))
        conn.commit()


def is_pack_public(name: str) -> bool:
    with pooled_read() as conn:
        row = conn.execute("SELECT public FROM packs WHERE name = %s", (name,)).fetchone()
        return bool(row and row[0])


# Whether user_id may add to (or retag stickers in) pack `name`, and delete stickers from it.
def pack_access(name: str, user_id: int, chat_id: "int | None" = None) -> "dict | None":
    with pooled_read() as conn:
        row = conn.execute(
            """
            SELECT p.user_id, p.title,
                   p.user_id = %(user)s
                   OR EXISTS (SELECT 1 FROM pack_editors e
                               WHERE e.pack_name = p.name AND e.user_id = %(user)s)
                   OR (p.public AND %(chat)s::bigint IS NOT NULL AND EXISTS (
                         SELECT 1 FROM group_members g
                          WHERE g.chat_id = %(chat)s::bigint
                            AND (g.user_id = p.user_id OR g.user_id IN (
                                 SELECT e.user_id FROM pack_editors e WHERE e.pack_name = p.name)))),
                   p.user_id = %(user)s
                   OR (COALESCE(t.editors_delete, FALSE) AND EXISTS (
                         SELECT 1 FROM pack_editors e WHERE e.pack_name = p.name AND e.user_id = %(user)s))
            FROM packs p LEFT JOIN pack_share_tokens t ON t.pack_name = p.name
            WHERE p.name = %(name)s
            """,
            {"user": user_id, "chat": chat_id, "name": name},
        ).fetchone()
    if row is None:
        return None
    return {"owner_id": row[0], "title": row[1], "allowed": bool(row[2]), "can_delete": bool(row[3])}


GROUP_PACKS_MAX = 50


# (name, title) of the public packs whose creator or a co-editor has used the bot in this group, by title.
def group_packs(chat_id: int) -> "list[tuple[str, str]]":
    with pooled_read() as conn:
        return conn.execute(
            """
            SELECT p.name, p.title FROM packs p
             WHERE p.public AND (
                   p.user_id IN (SELECT user_id FROM group_members WHERE chat_id = %(chat)s)
                   OR EXISTS (SELECT 1 FROM pack_editors e
                                JOIN group_members g ON g.user_id = e.user_id AND g.chat_id = %(chat)s
                               WHERE e.pack_name = p.name))
             ORDER BY lower(p.title), p.name
             LIMIT %(most)s
            """,
            {"chat": chat_id, "most": GROUP_PACKS_MAX},
        ).fetchall()


def note_group_member(chat_id: int, user_id: int) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO group_members (chat_id, user_id, seen_at) VALUES (%s, %s, now()) "
            "ON CONFLICT (chat_id, user_id) DO UPDATE SET seen_at = now()",
            (chat_id, user_id),
        )
        conn.commit()


def forget_group_member(chat_id: int, user_id: int) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM group_members WHERE chat_id = %s AND user_id = %s", (chat_id, user_id))
        conn.commit()


# The bot left the group, or was removed from it.
def forget_group(chat_id: int) -> None:
    with pooled() as conn:
        conn.execute("DELETE FROM group_members WHERE chat_id = %s", (chat_id,))
        conn.commit()


# The group became a supergroup, under a new id: its members are noted there.
def move_group(old_chat_id: int, new_chat_id: int) -> None:
    with pooled() as conn:
        conn.execute(
            "INSERT INTO group_members (chat_id, user_id, seen_at) "
            "SELECT %s, user_id, seen_at FROM group_members WHERE chat_id = %s "
            "ON CONFLICT (chat_id, user_id) DO NOTHING",
            (new_chat_id, old_chat_id),
        )
        conn.execute("DELETE FROM group_members WHERE chat_id = %s", (old_chat_id,))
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
            "DELETE FROM group_members WHERE seen_at < now() - make_interval(days => %s)",
            (ACTIVITY_RETENTION_DAYS,),
        )
        removed += cur.rowcount or 0
        cur = conn.execute(
            "DELETE FROM pack_invites WHERE added_at < now() - make_interval(days => %s)",
            (INVITE_KEEP_DAYS,),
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
        cur = conn.execute("SELECT name FROM packs WHERE user_id = %s", (user_id,))
        owned = [row[0] for row in cur.fetchall()]
        if owned:
            for table in ("pack_share_tokens", "pack_editors", "pack_invites"):
                cur = conn.execute(f"DELETE FROM {table} WHERE pack_name = ANY(%s)", (owned,))
                removed += cur.rowcount or 0
            cur = conn.execute("DELETE FROM packs WHERE user_id = %s", (user_id,))
            removed += cur.rowcount or 0
        cur = conn.execute("DELETE FROM pack_editors WHERE user_id = %s", (user_id,))
        removed += cur.rowcount or 0
        for table in ("user_settings", "donation_prompts", "activity_events", "group_members"):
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
