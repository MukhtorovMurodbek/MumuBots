#!/usr/bin/env python3
"""Restore the family's database from its reserve copies, for an emergency only."""
from __future__ import annotations

import argparse
import base64
import contextlib
import importlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]
MANAGER = "manager_bot"


def _open_script():
    spec = importlib.util.spec_from_file_location("open_sealed_data", ROOT / "scripts" / "security" / "open_sealed_data.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Refusal(Exception):
    pass


def _need(identity: "str | None", what: str) -> str:
    if not identity:
        raise Refusal(f"{what} is encrypted to the offline key: give --backup-key-file, the file "
                      f"holding its AGE-SECRET-KEY-1... line.")
    return identity


def read_copy(path: Path, copies, identity: "str | None" = None) -> "tuple[bytes, datetime, str]":
    blob = path.read_bytes()
    header = copies.read_header(blob)
    if header is not None:
        archive = copies.open_archive(blob, _need(identity, path.name))
        return archive, datetime.fromisoformat(header["taken_at"]), header["kind"]
    offline_key = importlib.import_module(f"{MANAGER}.offline_key")
    kind = "plain"
    if offline_key.is_encrypted(blob):
        blob, kind = offline_key.decrypt(blob, _need(identity, path.name)), "encrypted"
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("MANIFEST.json"))
    return blob, datetime.fromisoformat(manifest["created_at"]), kind


def journal_notes(path: "Path | None") -> list:
    if path is None:
        return []
    notes = []
    for line in path.read_text(encoding="ascii").splitlines():
        try:
            entry = json.loads(line)
            user = int(entry["user_id"]) if "user_id" in entry else base64.b64decode(entry["user"])
            notes.append((entry["bot"], entry["db_schema"], datetime.fromisoformat(entry["at"]), user))
        except (ValueError, KeyError, TypeError):
            print("  (a damaged line in the journal was skipped)")
    return notes


def table_notes(url: str, family_schema: str) -> list:
    with psycopg.connect(url) as conn:
        if conn.execute("SELECT to_regclass(%s)", (f"{family_schema}.erasures",)).fetchone()[0] is None:
            return []
        plain = conn.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = %s "
            "AND table_name = 'erasures' AND column_name = 'user_id'", (family_schema,)).fetchone()
        column = "user_id" if plain else "NULL::bigint"
        return [(bot, schema, at, int(user) if user is not None else bytes(sealed))
                for bot, schema, at, sealed, user in conn.execute(
                    f"SELECT bot, db_schema, erased_at, sealed_user, {column} FROM {family_schema}.erasures").fetchall()]


def erase_again(notes: list, since: datetime, script, reserve, say=print,
                identity: "str | None" = None) -> "tuple[int, int, int]":
    people, rows, failed = set(), 0, 0
    offline_key = importlib.import_module(f"{MANAGER}.offline_key")
    for bot, schema, at, sealed in sorted(notes, key=lambda note: note[2]):
        if at <= since:
            continue
        try:
            if isinstance(sealed, int):
                user_id = sealed
            elif offline_key.is_encrypted(sealed):
                user_id = int(offline_key.decrypt(sealed, _need(identity, "an erasure note")).decode("ascii"))
            else:
                # sealed with the data key, before 3.1.0: needs --key-file
                user_id = importlib.import_module(f"{bot}.vault").open_id(sealed, "reserve.erasure")
            if (bot, user_id) in people:
                continue
            db = script.load_bot_db(bot)
            if db.DB_SCHEMA != schema:
                raise RuntimeError(f"the note is for schema {schema}; this run's {bot} uses {db.DB_SCHEMA}")
            rows += db.erase_user(user_id)
            rows += importlib.import_module(f"{bot}.lifecycle").forget_user(user_id)
            rows += importlib.import_module(f"{bot}.family_link").forget_problem_reporter(user_id)
            people.add((bot, user_id))
        except Exception as exc:
            failed += 1
            say(f"  ! a note for {bot} of {at:%Y-%m-%d %H:%M} UTC could not be applied: {type(exc).__name__}: {exc}")
    return len(people), rows, failed


def keep_journal_notes(url: str, family_schema: str, notes: list, present: list) -> int:
    have = {(bot, schema, at) for bot, schema, at, _ in present}
    missing = [note for note in notes if note[:3] not in have]
    with psycopg.connect(url) as conn:
        for bot, schema, at, sealed in missing:
            plain = sealed if isinstance(sealed, int) else None
            conn.execute(f"INSERT INTO {family_schema}.erasures (bot, db_schema, erased_at, sealed_user, user_id) "
                         f"VALUES (%s, %s, %s, %s, %s)",
                         (bot, schema, at, None if plain is not None else sealed, plain))
        conn.commit()
    return len(missing)


def restore(url: str, copy_path: Path, latest_path: "Path | None", journal: "Path | None",
            script, now: "datetime | None" = None, say=print, identity: "str | None" = None) -> None:
    now = now or datetime.now(timezone.utc)
    copies = importlib.import_module(f"{MANAGER}.reserve_copies")
    family_db = importlib.import_module(f"{MANAGER}.family_db")
    reserve = importlib.import_module(f"{MANAGER}.reserve")
    link = script.load_family_link()

    archive, taken_at, kind = read_copy(copy_path, copies, identity)
    if now - taken_at > timedelta(days=reserve.KEEP_DAYS):
        raise Refusal(f"that copy was taken {taken_at:%Y-%m-%d}, more than {reserve.KEEP_DAYS} days ago. "
                      f"No copy that old is ever restored (LEGAL.md).")
    latest = None
    if latest_path is not None:
        latest_archive, latest_at, latest_kind = read_copy(latest_path, copies, identity)
        if latest_kind != "latest":
            raise Refusal("--latest takes the volume's latest.mumu-reserve")
        if latest_at > taken_at:
            latest = latest_archive
        else:
            say(f"--latest ({latest_at:%Y-%m-%d %H:%M} UTC) is not newer than --copy; it is not used.")
    with psycopg.connect(url) as conn:
        try:
            script.refuse_if_alive(conn, link, script.default_families(conn), script.ALIVE_WITHIN_SECONDS,
                                   "nothing was restored")
        except script.Refusal as exc:
            raise Refusal(str(exc)) from None

    with tempfile.TemporaryDirectory(prefix="mumu-restore-") as folder:
        say(f"Restoring the {kind} copy of {taken_at:%Y-%m-%d %H:%M} UTC:")
        first = Path(folder) / "copy.zip"
        first.write_bytes(archive)
        family_db.restore(url, first, "replace", None, False)
        if latest is not None:
            say(f"\nOver it, the volume's current copy of {latest_at:%Y-%m-%d %H:%M} UTC:")
            second = Path(folder) / "latest.zip"
            second.write_bytes(latest)
            family_db.restore(url, second, "replace", None, False)

    # A copy taken before 3.1.0 holds data sealed with the data key: it is opened first (--key-file),
    # since everything below, and the bots, read plain ids.
    say("\nOpening what the copy holds sealed:")
    script.open_all(url, [link.FAMILY_SCHEMA], say=say)
    link.init_family_schema()
    present = table_notes(url, link.FAMILY_SCHEMA)
    from_journal = journal_notes(journal)
    people, rows, failed = erase_again(present + from_journal, taken_at, script, reserve, say, identity)
    added = keep_journal_notes(url, link.FAMILY_SCHEMA, from_journal, present)
    say(f"\nErased again: {people} person/bot pair(s) who used /deletemydata after the copy "
        f"({rows} row(s)). {added} note(s) from the journal kept in the table.")
    if failed:
        raise RuntimeError(f"{failed} erasure note(s) could not be applied (above). Don't start the "
                           f"bots until they are: fix the cause and run this again.")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if any("://" in arg for arg in argv):
        print("The database address is never taken as an argument. Put it in an environment "
              "variable and give --database-url-env that variable's NAME.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--database-url-env", required=True, metavar="NAME")
    keys = parser.add_mutually_exclusive_group()
    keys.add_argument("--key-file", metavar="PATH",
                      help="the data key, needed only for a copy taken before 3.1.0")
    keys.add_argument("--key-env", metavar="NAME")
    parser.add_argument("--backup-key-file", type=Path, metavar="PATH",
                        help="the offline key's private half (AGE-SECRET-KEY-1...), for encrypted copies and notes")
    parser.add_argument("--copy", required=True, type=Path,
                        help="the nightly copy: botfamily_<date>.zip.age from Telegram, or the volume's nightly.mumu-reserve")
    parser.add_argument("--latest", type=Path, help="the volume's latest.mumu-reserve")
    parser.add_argument("--erasures", type=Path, help="the volume's erasures.jsonl")
    parser.add_argument("--yes", action="store_true", help="don't ask before replacing the tables")
    args = parser.parse_args(argv)

    url = os.environ.get(args.database_url_env)
    if not url:
        print(f"The environment variable {args.database_url_env} is not set.", file=sys.stderr)
        return 1
    if not args.yes and input("Every table in the copy is EMPTIED in that database, then loaded. "
                              "Continue? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Cancelled -- nothing was touched.")
        return 2

    key_copy = None
    if args.key_env:
        text = os.environ.get(args.key_env, "").strip()
        if not text:
            print(f"The environment variable {args.key_env} is not set.", file=sys.stderr)
            return 1
        handle, key_copy = tempfile.mkstemp(prefix="mumu-data-key-")
        with os.fdopen(handle, "w", encoding="ascii", errors="replace") as out:
            out.write(text + "\n")
        args.key_file = key_copy
    os.environ["DATABASE_URL"] = url
    try:
        script = _open_script()
        if args.key_file:
            script.hand_over_key(args.key_file)
        identity = args.backup_key_file.read_text(encoding="ascii") if args.backup_key_file else None
        restore(url, args.copy, args.latest, args.erasures, script, identity=identity)
        return 0
    except Refusal as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if key_copy is not None:
            with contextlib.suppress(OSError):
                os.remove(key_copy)


if __name__ == "__main__":
    sys.exit(main())
