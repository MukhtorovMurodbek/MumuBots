"""3.1.0 opens what 2.1.1 to 3.0.0 sealed with the data key (shared/security/unseal.py): AnonBot's
pseudonyms become Telegram ids, sealed names and saved state are stored plain, rows nobody can be
found for go, and a second run changes nothing. The rows are written here the way 3.0.0 wrote them;
the full rehearsal against 3.0.0's own code is in the private notes."""
import base64
import json

import pytest

from conftest import connect, load

MANAGER = "manager_bot"
FAMILY, ANON, STICKER = "ut_family", "ut_anon", "ut_sticker"
HOLDER, GUEST, PAYER, STRANGER = 501, 502, 503, 909


@pytest.fixture
def sealed():
    vault = load(MANAGER, "vault")
    p = vault.pseudonym
    with connect() as conn:
        for schema in (FAMILY, ANON, STICKER):
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"CREATE TABLE {FAMILY}.settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(f"INSERT INTO {FAMILY}.settings VALUES ('data_key:v1', %s), ('sealed:anon:v1', '1')",
                     (vault.fingerprint(),))
        conn.execute(f"CREATE TABLE {FAMILY}.erasures (id BIGSERIAL PRIMARY KEY, bot TEXT, db_schema TEXT, "
                     f"sealed_user BYTEA NOT NULL, erased_at TIMESTAMPTZ DEFAULT now())")
        conn.execute(f"INSERT INTO {FAMILY}.erasures (bot, db_schema, sealed_user) VALUES ('x', 'y', %s)",
                     (vault.seal_id(STRANGER, "reserve.erasure"),))
        conn.execute(f"CREATE TABLE {ANON}.user_settings (user_id BIGINT PRIMARY KEY, language TEXT, "
                     f"user_sealed BYTEA)")
        conn.execute(f"CREATE TABLE {ANON}.anon_links (owner_user_id BIGINT PRIMARY KEY, token TEXT, "
                     f"owner_sealed BYTEA)")
        conn.execute(f"CREATE TABLE {ANON}.anon_conversations (id BIGSERIAL PRIMARY KEY, owner_user_id BIGINT, "
                     f"follower_user_id BIGINT, conv_number INT, owner_sealed BYTEA, follower_sealed BYTEA, "
                     f"UNIQUE (owner_user_id, follower_user_id, conv_number))")
        conn.execute(f"CREATE TABLE {ANON}.anon_relay (chat_id BIGINT, message_id BIGINT, conversation_id BIGINT, "
                     f"PRIMARY KEY (chat_id, message_id))")
        conn.execute(f"CREATE TABLE {ANON}.anon_blocks (owner_user_id BIGINT, follower_user_id BIGINT, "
                     f"PRIMARY KEY (owner_user_id, follower_user_id))")
        conn.execute(f"CREATE TABLE {ANON}.star_transactions (id BIGSERIAL PRIMARY KEY, user_id BIGINT, "
                     f"username_sealed BYTEA)")
        conn.execute(f"CREATE TABLE {ANON}.runtime_state (kind TEXT, key TEXT, value JSONB, "
                     f"updated_at TIMESTAMPTZ DEFAULT now(), PRIMARY KEY (kind, key))")
        for person in (HOLDER, GUEST, PAYER):
            conn.execute(f"INSERT INTO {ANON}.user_settings VALUES (%s, 'en', %s)",
                         (p(person), vault.seal_id(person, "anon.user")))
        conn.execute(f"INSERT INTO {ANON}.anon_links VALUES (%s, 'tok', %s)",
                     (p(HOLDER), vault.seal_id(HOLDER, "anon.link.owner")))
        conn.execute(f"INSERT INTO {ANON}.anon_conversations (owner_user_id, follower_user_id, conv_number, "
                     f"owner_sealed, follower_sealed) VALUES (%s, %s, 1, %s, %s)",
                     (p(HOLDER), p(GUEST), vault.seal_id(HOLDER, "anon.conversation.owner"),
                      vault.seal_id(GUEST, "anon.conversation.follower")))
        conn.execute(f"INSERT INTO {ANON}.anon_relay VALUES (%s, 10, 1), (%s, 11, 1)", (p(HOLDER), p(GUEST)))
        conn.execute(f"INSERT INTO {ANON}.anon_blocks VALUES (%s, %s), (%s, %s)",
                     (p(HOLDER), p(GUEST), p(HOLDER), p(STRANGER)))
        conn.execute(f"INSERT INTO {ANON}.star_transactions (user_id, username_sealed) VALUES (%s, %s)",
                     (vault.pseudonym_in(PAYER, "anon.payer"), vault.seal_text("Payer_Name", "stars.username")))
        state = vault.seal_json({"key": str(HOLDER), "data": {"lang": "uz"}}, "lifecycle.state")
        conn.execute(f"INSERT INTO {ANON}.runtime_state (kind, key, value) VALUES ('user', %s, %s)",
                     (str(p(HOLDER)), json.dumps({"sealed": base64.b64encode(state).decode()})))
        conn.execute(f"CREATE TABLE {STICKER}.packs (id BIGSERIAL PRIMARY KEY, name TEXT, owner_sealed BYTEA)")
        conn.execute(f"INSERT INTO {STICKER}.packs (name, owner_sealed) VALUES ('p', %s)",
                     (vault.seal_json({"username": "Ann", "name": "Ann A"}, "sticker.pack.owner"),))
        conn.execute(f"CREATE TABLE {STICKER}.pack_invites (pack_name TEXT, username_mark TEXT, "
                     f"username_sealed BYTEA, PRIMARY KEY (pack_name, username_mark))")
        conn.execute(f"INSERT INTO {STICKER}.pack_invites VALUES ('p', %s, %s)",
                     (vault.text_mark("bob_b", "sticker.invite"), vault.seal_text("Bob_B", "sticker.invite.username")))
    yield
    with connect() as conn:
        for schema in (FAMILY, ANON, STICKER):
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def _open(schema, **kwargs):
    unseal = load(MANAGER, "unseal")
    with connect() as conn:
        report = unseal.open_schema(conn, schema, FAMILY, **kwargs)
        conn.commit()
    return report


def test_anonbot_ids_become_telegram_ids_and_strangers_go(sealed):
    report = _open(ANON)
    assert report[f"{ANON}.anon_blocks: deleted, not mappable"] == 1
    with connect() as conn:
        q = lambda sql: conn.execute(sql).fetchall()  # noqa: E731
        assert sorted(q(f"SELECT user_id, user_sealed FROM {ANON}.user_settings")) == [
            (HOLDER, None), (GUEST, None), (PAYER, None)]
        assert q(f"SELECT owner_user_id, owner_sealed FROM {ANON}.anon_links") == [(HOLDER, None)]
        assert q(f"SELECT owner_user_id, follower_user_id FROM {ANON}.anon_conversations") == [(HOLDER, GUEST)]
        assert sorted(q(f"SELECT chat_id FROM {ANON}.anon_relay")) == [(HOLDER,), (GUEST,)]
        assert q(f"SELECT owner_user_id, follower_user_id FROM {ANON}.anon_blocks") == [(HOLDER, GUEST)]
        assert q(f"SELECT user_id, username, username_sealed FROM {ANON}.star_transactions") == [
            (PAYER, "Payer_Name", None)]
        assert q(f"SELECT key, value FROM {ANON}.runtime_state") == [(str(HOLDER), {"lang": "uz"})]
        assert q(f"SELECT user_id, sealed_user FROM {FAMILY}.erasures") == [(STRANGER, None)]
        assert q(f"SELECT key FROM {FAMILY}.settings ORDER BY key") == [("data_key:v1",)]
    assert _open(ANON) == {"sealed parts": "none"}


def test_names_and_invitations_are_stored_plain(sealed):
    _open(STICKER)
    with connect() as conn:
        assert conn.execute(f"SELECT owner_username, owner_name, owner_sealed FROM {STICKER}.packs").fetchall() == [
            ("Ann", "Ann A", None)]
        assert conn.execute(f"SELECT username_mark, username FROM {STICKER}.pack_invites").fetchall() == [
            ("bob_b", "Bob_B")]


def test_nothing_changes_without_the_right_key_or_with_too_much_loss(sealed, monkeypatch, tmp_path):
    unseal, vault = load(MANAGER, "unseal"), load(MANAGER, "vault")
    other = tmp_path / "other.key"
    other.write_text(vault.new_key() + "\n")
    monkeypatch.setattr(vault, "KEY_FILE", str(other))
    monkeypatch.setattr(vault, "_keys", None)
    with pytest.raises(unseal.KeyNeeded, match="not the key"):
        _open(ANON)
    monkeypatch.undo()
    vault._keys = None
    monkeypatch.setattr(unseal, "LOSS_FLOOR", 0)
    monkeypatch.setattr(unseal, "LOSS_SHARE", 0.0)
    with pytest.raises(unseal.TooMuchLoss):
        _open(ANON, accept_loss=False)
    with connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {ANON}.user_settings WHERE user_id < 0").fetchone()[0] == 3


def test_the_script_dry_run_counts_and_changes_nothing(sealed, monkeypatch, capsys):
    import importlib.util
    from conftest import DATABASE_URL, ROOT
    spec = importlib.util.spec_from_file_location("open_sealed_data", ROOT / "scripts" / "security" / "open_sealed_data.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setenv("REHEARSAL_DB", DATABASE_URL)
    assert script.main(["--database-url-env", "REHEARSAL_DB", "--family", FAMILY, "--dry-run"]) == 0
    said = capsys.readouterr().out
    assert "Dry run, rolled back" in said and f"{ANON}.anon_links: rows mapped to Telegram ids: 1" in said
    assert str(HOLDER) not in said and "Payer_Name" not in said
    with connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {ANON}.user_settings WHERE user_id < 0").fetchone()[0] == 3
    assert script.main(["--database-url-env", "postgresql://x"]) == 2
