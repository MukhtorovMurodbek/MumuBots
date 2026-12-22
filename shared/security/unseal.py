from __future__ import annotations

import base64
import binascii
import logging
import os

from psycopg import sql as pgsql

import vault

logger = logging.getLogger(__name__)

DATA_KEY_SETTING = "data_key:v1"
ANON_STAGE_SETTING = "sealed:anon:v1"
LOCK_ID = 7_310_052_119_045_391_617

CEILING = vault.PSEUDONYM_CEILING
PAYER_DOMAIN = "anon.payer"
STATE_PURPOSE = "lifecycle.state"
ERASURE_PURPOSE = "reserve.erasure"
VAULT_SEAL_BYTE = bytes([vault.SEAL_VERSION])

ANON_MARK = "anon_conversations"
ANON_IDS = {
    "user_settings": ("user_id",),
    "anon_links": ("owner_user_id",),
    "anon_conversations": ("owner_user_id", "follower_user_id"),
    "anon_follower_state": ("follower_user_id", "owner_user_id"),
    "anon_relay": ("chat_id",),
    "anon_blocks": ("owner_user_id", "follower_user_id"),
    "activity_events": ("user_id",),
    "donation_prompts": ("user_id",),
    "promo_seen": ("user_id",),
    "star_transactions": ("user_id",),
}
ANON_KEYS = {
    "user_settings": ("user_id",),
    "anon_links": ("owner_user_id",),
    "anon_follower_state": ("follower_user_id",),
    "anon_relay": ("chat_id", "message_id"),
    "anon_blocks": ("owner_user_id", "follower_user_id"),
    "donation_prompts": ("user_id",),
    "promo_seen": ("user_id", "promo"),
}
ANON_SEALS = (
    ("user_settings", "user_id", "user_sealed", "anon.user"),
    ("anon_links", "owner_user_id", "owner_sealed", "anon.link.owner"),
    ("anon_conversations", "owner_user_id", "owner_sealed", "anon.conversation.owner"),
    ("anon_conversations", "follower_user_id", "follower_sealed", "anon.conversation.follower"),
)
ROUTING_TABLES = ("user_settings", "anon_links", "anon_conversations", "anon_follower_state",
                  "anon_relay", "anon_blocks", "star_transactions")
CANDIDATE_COLUMNS = ("user_id", "owner_user_id", "follower_user_id", "chat_id")

LOSS_FLOOR = int(os.environ.get("MUMU_UNSEAL_LOSS_FLOOR") or 50)
LOSS_SHARE = float(os.environ.get("MUMU_UNSEAL_LOSS_SHARE") or 0.05)


class KeyNeeded(RuntimeError):
    pass


class TooMuchLoss(RuntimeError):
    pass


def _q(text: str, *names) -> pgsql.Composed:
    return pgsql.SQL(text).format(*[pgsql.Identifier(*n) if isinstance(n, tuple) else pgsql.Identifier(n)
                                    for n in names])


def _table(conn, schema: str, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s)", (f'"{schema}"."{table}"',)).fetchone()[0] is not None


def _column(conn, schema: str, table: str, column: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s AND column_name = %s",
        (schema, table, column)).fetchone() is not None


def _one(conn, text: str, *names, params=()) -> int:
    return int(conn.execute(_q(text, *names), params).fetchone()[0] or 0)


def _is_anon(conn, schema: str) -> bool:
    return _table(conn, schema, ANON_MARK)


def _sealed_in_anon(conn, schema: str) -> bool:
    for table, columns in ANON_IDS.items():
        if not _table(conn, schema, table):
            continue
        for column in columns:
            if _one(conn, "SELECT count(*) FROM (SELECT 1 FROM {}.{} WHERE {} < %s LIMIT 1) s",
                    schema, table, column, params=(CEILING,)):
                return True
    for table, _, sealed, _ in ANON_SEALS:
        if _column(conn, schema, table, sealed) and _one(
                conn, "SELECT count(*) FROM (SELECT 1 FROM {}.{} WHERE {} IS NOT NULL LIMIT 1) s",
                schema, table, sealed):
            return True
    return False


def _sealed_names(conn, schema: str) -> bool:
    for table, column in (("star_transactions", "username_sealed"), ("packs", "owner_sealed"),
                          ("pack_invites", "username_sealed")):
        if _column(conn, schema, table, column) and _one(
                conn, "SELECT count(*) FROM (SELECT 1 FROM {}.{} WHERE {} IS NOT NULL LIMIT 1) s",
                schema, table, column):
            return True
    if _table(conn, schema, "pack_invites"):
        if not _column(conn, schema, "pack_invites", "username"):
            return _one(conn, "SELECT count(*) FROM {}.{}", schema, "pack_invites") > 0
        return _one(conn, "SELECT count(*) FROM {}.{} WHERE username IS NULL", schema, "pack_invites") > 0
    return False


def _sealed_state(conn, schema: str) -> bool:
    return _table(conn, schema, "runtime_state") and _one(
        conn, "SELECT count(*) FROM {}.{} WHERE jsonb_typeof(value -> 'sealed') = 'string'",
        schema, "runtime_state") > 0


def _sealed_erasures(conn, family_schema: str) -> bool:
    return _table(conn, family_schema, "erasures") and _one(
        conn, "SELECT count(*) FROM {}.{} WHERE substring(sealed_user FROM 1 FOR 1) = %s",
        family_schema, "erasures", params=(VAULT_SEAL_BYTE,)) > 0


def sealed_parts(conn, schema: str, family_schema: str) -> list[str]:
    parts = []
    if _table(conn, schema, ANON_MARK) and _sealed_in_anon(conn, schema):
        parts.append("ids")
    if _sealed_names(conn, schema):
        parts.append("names")
    if _sealed_state(conn, schema):
        parts.append("saved state")
    if _sealed_erasures(conn, family_schema):
        parts.append("erasure notes")
    return parts


def _stamp(conn, family_schema: str, key: str) -> "str | None":
    if not _table(conn, family_schema, "settings"):
        return None
    row = conn.execute(_q("SELECT value FROM {}.settings WHERE key = %s", family_schema), (key,)).fetchone()
    return row[0] if row else None


def _require_key(conn, family_schema: str) -> None:
    try:
        fingerprint = vault.require()
    except vault.VaultError as exc:
        raise KeyNeeded(f"Sealed data is still in the database and the data key is not usable: {exc}") from None
    stamped = _stamp(conn, family_schema, DATA_KEY_SETTING)
    if stamped is not None and stamped != fingerprint:
        raise KeyNeeded("The data key file is not the key this database was sealed with")


def _try(opener, *args, **kwargs):
    try:
        return opener(*args, **kwargs)
    except (vault.VaultError, TypeError, ValueError, UnicodeDecodeError):
        return None


def _family_schemas(conn, family_schema: str) -> list[str]:
    prefix = family_schema[:-len("family")] if family_schema.endswith("family") else ""
    rows = conn.execute(
        "SELECT nspname FROM pg_catalog.pg_namespace "
        "WHERE nspname <> 'information_schema' AND nspname NOT LIKE 'pg\\_%'").fetchall()
    return sorted(name for (name,) in rows
                  if (name.startswith(prefix) if prefix else not name.startswith("testbot_")))


def _candidates(conn, family_schema: str) -> set:
    found: set = set()
    schemas = _family_schemas(conn, family_schema)
    rows = conn.execute(
        "SELECT table_schema, table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = ANY(%s) AND column_name = ANY(%s) AND data_type = 'bigint'",
        (schemas, list(CANDIDATE_COLUMNS))).fetchall()
    for schema, table, column in rows:
        found.update(value for (value,) in conn.execute(
            _q("SELECT DISTINCT {} FROM {}.{} WHERE {} >= %s", column, schema, table, column),
            (CEILING,)).fetchall() if value is not None)
    return found


def _anon_ids(conn, schema: str, family_schema: str, report: dict, accept_loss: bool) -> None:
    opened: set = set()
    for table, id_column, sealed, purpose in ANON_SEALS:
        if not _column(conn, schema, table, sealed):
            continue
        rows = conn.execute(_q("SELECT {}, {} FROM {}.{} WHERE {} IS NOT NULL", id_column, sealed,
                               schema, table, sealed)).fetchall()
        good = 0
        for pseudo, blob in rows:
            if not vault.is_pseudonym(pseudo):
                continue
            real = _try(vault.open_id, blob, purpose, expected=pseudo)
            if real is not None:
                opened.add(real)
                good += 1
        report[f"{schema}.{table}.{sealed}: opened"] = good
        report[f"{schema}.{table}.{sealed}: did not open"] = sum(1 for p, _ in rows if vault.is_pseudonym(p)) - good

    candidates = opened | _candidates(conn, family_schema)
    pairs = {}
    for real in candidates:
        pairs[vault.pseudonym(real)] = real
        pairs[vault.pseudonym_in(real, PAYER_DOMAIN)] = real
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS unseal_idmap (pseudo BIGINT PRIMARY KEY, real BIGINT NOT NULL) "
                 "ON COMMIT DROP")
    conn.execute("TRUNCATE unseal_idmap")
    conn.execute("INSERT INTO unseal_idmap SELECT * FROM unnest(%s::bigint[], %s::bigint[])",
                 (list(pairs), list(pairs.values())))

    present = {t: cols for t, cols in ANON_IDS.items() if _table(conn, schema, t)}
    lost, total = 0, 0
    for table, columns in present.items():
        unmapped = " OR ".join("({0} < %s AND {0} NOT IN (SELECT pseudo FROM unseal_idmap))".format(
            pgsql.Identifier(c).as_string(conn)) for c in columns)
        pseudo = " OR ".join("{} < %s".format(pgsql.Identifier(c).as_string(conn)) for c in columns)
        n_unmapped = _one(conn, f"SELECT count(*) FROM {{}}.{{}} WHERE {unmapped}", schema, table,
                          params=(CEILING,) * len(columns))
        n_pseudo = _one(conn, f"SELECT count(*) FROM {{}}.{{}} WHERE {pseudo}", schema, table,
                        params=(CEILING,) * len(columns))
        report[f"{schema}.{table}: rows with a pseudonym"] = n_pseudo
        report[f"{schema}.{table}: deleted, not mappable"] = n_unmapped
        if table in ROUTING_TABLES:
            lost += n_unmapped
            total += n_pseudo
    if lost > max(LOSS_FLOOR, LOSS_SHARE * total) and not accept_loss:
        raise TooMuchLoss(f"{lost} of {total} rows AnonBot routes by could not be mapped to a Telegram id; "
                          f"nothing was changed. Set MUMU_UNSEAL_ACCEPT_LOSS=1 to delete them anyway.")

    for table, columns in present.items():
        unmapped = " OR ".join("({0} < %s AND {0} NOT IN (SELECT pseudo FROM unseal_idmap))".format(
            pgsql.Identifier(c).as_string(conn)) for c in columns)
        if table == "anon_conversations":
            gone = [row[0] for row in conn.execute(
                _q(f"DELETE FROM {{}}.{{}} WHERE {unmapped} RETURNING id", schema, table),
                (CEILING,) * len(columns)).fetchall()]
            if gone:
                for child in ("anon_relay", "anon_follower_state"):
                    if child in present:
                        report[f"{schema}.{child}: deleted with their conversation"] = conn.execute(
                            _q("DELETE FROM {}.{} WHERE conversation_id = ANY(%s)", schema, child),
                            (gone,)).rowcount or 0
        else:
            conn.execute(_q(f"DELETE FROM {{}}.{{}} WHERE {unmapped}", schema, table),
                         (CEILING,) * len(columns))

    def ident(column: str) -> str:
        return pgsql.Identifier(column).as_string(conn)

    def mapped(column: str, alias: str = "") -> str:
        ref = alias + ident(column)
        return f"CASE WHEN {ref} < {CEILING} THEN (SELECT real FROM unseal_idmap WHERE pseudo = {ref}) ELSE {ref} END"

    for table, columns in present.items():
        keys = ANON_KEYS.get(table)
        if keys:
            # A row already stored with the plain id wins over a pseudonym row of the same person.
            pseudo_any = " OR ".join(f"p.{ident(c)} < {CEILING}" for c in columns)
            plain = " AND ".join(f"q.{ident(c)} >= {CEILING}" for c in columns)
            same = " AND ".join(f"q.{ident(k)} = " + (mapped(k, "p.") if k in columns else f"p.{ident(k)}")
                                for k in keys)
            report[f"{schema}.{table}: deleted, a plain row exists"] = conn.execute(
                _q(f"DELETE FROM {{}}.{{}} p WHERE ({pseudo_any}) AND EXISTS "
                   f"(SELECT 1 FROM {{}}.{{}} q WHERE {plain} AND {same})", schema, table, schema, table)
            ).rowcount or 0
        if table == "anon_conversations":
            _renumber(conn, schema, report)
        sets = ", ".join(f"{ident(c)} = {mapped(c)}" for c in columns)
        pseudo = " OR ".join(f"{ident(c)} < {CEILING}" for c in columns)
        report[f"{schema}.{table}: rows mapped to Telegram ids"] = conn.execute(
            _q(f"UPDATE {{}}.{{}} SET {sets} WHERE {pseudo}", schema, table)).rowcount or 0

    for table, _, sealed, _ in ANON_SEALS:
        if _column(conn, schema, table, sealed):
            conn.execute(_q("UPDATE {}.{} SET {} = NULL WHERE {} IS NOT NULL", schema, table, sealed, sealed))
    # A 3.0.0 AnonBot started on this database now opens in maintenance instead of reading plain ids.
    if _table(conn, family_schema, "settings"):
        conn.execute(_q("DELETE FROM {}.settings WHERE key = %s", family_schema), (ANON_STAGE_SETTING,))


# A conversation written under pseudonyms whose (holder, guest, number) is already taken by a plain row
# (a 3.0.0 copy still running beside 3.1.0) gets the holder's next number instead.
def _renumber(conn, schema: str, report: dict) -> None:
    rows = conn.execute(_q(
        "SELECT p.id, m1.real FROM {}.anon_conversations p "
        "JOIN unseal_idmap m1 ON m1.pseudo = p.owner_user_id "
        "JOIN unseal_idmap m2 ON m2.pseudo = p.follower_user_id "
        "WHERE EXISTS (SELECT 1 FROM {}.anon_conversations q WHERE q.owner_user_id = m1.real "
        "AND q.follower_user_id = m2.real AND q.conv_number = p.conv_number) ORDER BY p.id",
        schema, schema)).fetchall()
    for row_id, owner in rows:
        conn.execute(_q(
            "UPDATE {}.anon_conversations SET conv_number = (SELECT COALESCE(MAX(conv_number), 0) + 1 "
            "FROM {}.anon_conversations WHERE owner_user_id = ANY(%s)) WHERE id = %s", schema, schema),
            ([owner, vault.pseudonym(owner)], row_id))
    report[f"{schema}.anon_conversations: renumbered"] = len(rows)


def _names(conn, schema: str, report: dict) -> None:
    if _column(conn, schema, "star_transactions", "username_sealed"):
        conn.execute(_q("ALTER TABLE {}.star_transactions ADD COLUMN IF NOT EXISTS username TEXT", schema))
        rows = conn.execute(_q("SELECT id, username_sealed FROM {}.star_transactions "
                               "WHERE username_sealed IS NOT NULL", schema)).fetchall()
        good = 0
        for row_id, blob in rows:
            name = _try(vault.open_text, blob, "stars.username")
            good += name is not None
            conn.execute(_q("UPDATE {}.star_transactions SET username = COALESCE(username, %s), "
                            "username_sealed = NULL WHERE id = %s", schema), (name, row_id))
        report[f"{schema}.star_transactions.username_sealed: opened"] = good
        report[f"{schema}.star_transactions.username_sealed: did not open, cleared"] = len(rows) - good
    if _column(conn, schema, "packs", "owner_sealed"):
        conn.execute(_q("ALTER TABLE {}.packs ADD COLUMN IF NOT EXISTS owner_username TEXT, "
                        "ADD COLUMN IF NOT EXISTS owner_name TEXT", schema))
        rows = conn.execute(_q("SELECT id, owner_sealed FROM {}.packs WHERE owner_sealed IS NOT NULL",
                               schema)).fetchall()
        good = 0
        for row_id, blob in rows:
            owner = _try(vault.open_json, blob, "sticker.pack.owner")
            owner = owner if isinstance(owner, dict) else {}
            good += bool(owner)
            conn.execute(_q("UPDATE {}.packs SET owner_username = COALESCE(owner_username, %s), "
                            "owner_name = COALESCE(owner_name, %s), owner_sealed = NULL WHERE id = %s", schema),
                         (owner.get("username"), owner.get("name"), row_id))
        report[f"{schema}.packs.owner_sealed: opened"] = good
        report[f"{schema}.packs.owner_sealed: did not open, cleared"] = len(rows) - good
    if _table(conn, schema, "pack_invites"):
        conn.execute(_q("ALTER TABLE {}.pack_invites ADD COLUMN IF NOT EXISTS username TEXT", schema))
        sealed = "username_sealed" if _column(conn, schema, "pack_invites", "username_sealed") else "NULL"
        rows = conn.execute(_q(f"SELECT pack_name, username_mark, {sealed} FROM {{}}.pack_invites "
                               f"WHERE username IS NULL", schema)).fetchall()
        good = 0
        for pack, mark, blob in rows:
            name = _try(vault.open_text, blob, "sticker.invite.username") if blob is not None else None
            conn.execute(_q("DELETE FROM {}.pack_invites WHERE pack_name = %s AND username_mark = %s", schema),
                         (pack, mark))
            if name:
                name = name.lstrip("@")
                good += 1
                conn.execute(_q("INSERT INTO {}.pack_invites (pack_name, username_mark, username) "
                                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", schema),
                             (pack, name.lower(), name))
        report[f"{schema}.pack_invites: opened"] = good
        report[f"{schema}.pack_invites: did not open, deleted"] = len(rows) - good


def _state_key_matches(kind: str, key: str, stored_key: str) -> bool:
    if kind == "user":
        return str(vault.pseudonym(int(key))) == stored_key
    if kind == "conversation":
        name, bar, pair = key.partition("|")
        return bool(bar) and f"{name}|" + ":".join(
            str(vault.pseudonym(int(part))) for part in pair.split(":")) == stored_key
    return False


def _open_state(kind: str, stored_key: str, value) -> "tuple[str, object] | None":
    try:
        blob = base64.b64decode(value["sealed"], validate=True)
        payload = vault.open_json(blob, STATE_PURPOSE)
        key, data = payload["key"], payload["data"]
        return (key, data) if _state_key_matches(kind, key, stored_key) else None
    except (vault.VaultError, binascii.Error, KeyError, TypeError, ValueError, AttributeError):
        return None


def _state(conn, schema: str, report: dict) -> None:
    from psycopg.types.json import Jsonb

    if not _table(conn, schema, "runtime_state"):
        return
    rows = conn.execute(_q("SELECT kind, key, value, updated_at FROM {}.runtime_state "
                           "WHERE jsonb_typeof(value -> 'sealed') = 'string'", schema)).fetchall()
    good = 0
    for kind, stored_key, value, updated_at in rows:
        conn.execute(_q("DELETE FROM {}.runtime_state WHERE kind = %s AND key = %s", schema), (kind, stored_key))
        opened = _open_state(kind, stored_key, value)
        if opened is None:
            continue
        good += 1
        conn.execute(_q("INSERT INTO {}.runtime_state (kind, key, value, updated_at) VALUES (%s, %s, %s, %s) "
                        "ON CONFLICT (kind, key) DO NOTHING", schema),
                     (kind, opened[0], Jsonb(opened[1]), updated_at))
    report[f"{schema}.runtime_state: opened"] = good
    report[f"{schema}.runtime_state: did not open, deleted"] = len(rows) - good


def _erasures(conn, family_schema: str, report: dict) -> None:
    if not _table(conn, family_schema, "erasures"):
        return
    conn.execute(_q("ALTER TABLE {}.erasures ADD COLUMN IF NOT EXISTS user_id BIGINT", family_schema))
    conn.execute(_q("ALTER TABLE {}.erasures ALTER COLUMN sealed_user DROP NOT NULL", family_schema))
    rows = conn.execute(_q("SELECT id, sealed_user FROM {}.erasures WHERE user_id IS NULL "
                           "AND substring(sealed_user FROM 1 FOR 1) = %s", family_schema),
                        (VAULT_SEAL_BYTE,)).fetchall()
    good = 0
    for row_id, blob in rows:
        real = _try(vault.open_id, blob, ERASURE_PURPOSE)
        if real is None:
            # Under the right key a note that does not open never will; nothing could ever apply it.
            conn.execute(_q("DELETE FROM {}.erasures WHERE id = %s", family_schema), (row_id,))
            continue
        good += 1
        conn.execute(_q("UPDATE {}.erasures SET user_id = %s, sealed_user = NULL WHERE id = %s", family_schema),
                     (real, row_id))
    report[f"{family_schema}.erasures: opened"] = good
    report[f"{family_schema}.erasures: did not open, deleted"] = len(rows) - good


# Open everything sealed with the data key in `schema` (and the family's erasure notes), in the caller's
# transaction; the caller commits, or rolls back for a dry run. Safe to run again: only what is still
# sealed is touched, so a second run changes nothing and a later one sweeps up what a 3.0.0 copy wrote.
def open_schema(conn, schema: str, family_schema: str = "family", *, accept_loss: "bool | None" = None) -> dict:
    if getattr(conn, "autocommit", False):
        raise ValueError("open_schema needs a connection with autocommit off")
    if accept_loss is None:
        accept_loss = os.environ.get("MUMU_UNSEAL_ACCEPT_LOSS", "").strip() in ("1", "yes", "true")
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
    parts = sealed_parts(conn, schema, family_schema)
    report: dict = {"sealed parts": ", ".join(parts) or "none"}
    if not parts:
        return report
    _require_key(conn, family_schema)
    if "ids" in parts:
        _anon_ids(conn, schema, family_schema, report, accept_loss)
    if "names" in parts:
        _names(conn, schema, report)
    if "saved state" in parts:
        _state(conn, schema, report)
    if "erasure notes" in parts:
        _erasures(conn, family_schema, report)
    left = sealed_parts(conn, schema, family_schema)
    if left:
        raise RuntimeError(f"Still sealed in {schema} after opening: {', '.join(left)}")
    return report
