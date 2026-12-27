# Restore the database from its reserve copies, for an emergency only. Stop the bots first.
# python main.py --module manager.restore --database-url-env NAME --copy FILE
#     [--latest FILE] [--erasures FILE] [--backup-key-file FILE]
# It empties and reloads every table in the copy, then erases again whoever used /deletemydata since.
from __future__ import annotations

import argparse
import base64
import importlib
import io
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

import names

ALIVE_WITHIN_SECONDS = 180


class Refusal(Exception):
    pass


# A module of the bot whose tables are in `schema`; imported late, since db reads DATABASE_URL on import.
def _of(schema: str, module: str):
    bot = next((bot for bot in names.BOTS if bot.schema == schema), None)
    if bot is None:
        raise RuntimeError(f"no bot keeps its data in {schema}")
    if bot.key not in sys.modules:
        launcher = sys.modules.get("main") or sys.modules["__main__"]
        launcher.register(next(b for b in launcher.discover()[0] if b.folder == bot.key))
    return importlib.import_module(f"{bot.key}.{module}")


def _need(identity: "str | None", what: str) -> str:
    if not identity:
        raise Refusal(f"{what} is encrypted to the offline key: give --backup-key-file, the file "
                      f"holding its AGE-SECRET-KEY-1... line.")
    return identity


def read_copy(path: Path, identity: "str | None" = None) -> "tuple[bytes, datetime, str]":
    import offline_key
    import reserve_copies
    blob = path.read_bytes()
    header = reserve_copies.read_header(blob)
    if header is not None:
        archive = reserve_copies.open_archive(blob, _need(identity, path.name))
        return archive, datetime.fromisoformat(header["taken_at"]), header["kind"]
    kind = "plain"
    if offline_key.is_encrypted(blob):
        blob, kind = offline_key.decrypt(blob, _need(identity, path.name)), "encrypted"
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("MANIFEST.json"))
    return blob, datetime.fromisoformat(manifest["created_at"]), kind


def journal_notes(path: "Path | None") -> list:
    notes = []
    for line in path.read_text(encoding="ascii").splitlines() if path else ():
        try:
            entry = json.loads(line)
            user = int(entry["user_id"]) if "user_id" in entry else base64.b64decode(entry["user"])
            notes.append((entry["bot"], entry["db_schema"], datetime.fromisoformat(entry["at"]), user))
        except (ValueError, KeyError, TypeError):
            print("  (a damaged line in the journal was skipped)")
    return notes


def table_notes(url: str, family_schema: str) -> list:
    with psycopg.connect(url) as conn:
        return [(bot, schema, at, int(user) if user is not None else bytes(sealed))
                for bot, schema, at, sealed, user in conn.execute(
                    f"SELECT bot, db_schema, erased_at, sealed_user, user_id FROM {family_schema}.erasures").fetchall()]


def erase_again(notes: list, since: datetime, say=print, identity: "str | None" = None) -> "tuple[int, int, int]":
    import offline_key
    people, rows, failed = set(), 0, 0
    for _, schema, at, user in sorted(notes, key=lambda note: note[2]):
        if at <= since:
            continue
        try:
            user_id = user if isinstance(user, int) else int(offline_key.decrypt(user, _need(identity, "an erasure note")))
            if (schema, user_id) in people:
                continue
            rows += _of(schema, "db").erase_user(user_id)
            rows += _of(schema, "lifecycle").forget_user(user_id)
            rows += _of(schema, "family_link").forget_problem_reporter(user_id)
            people.add((schema, user_id))
        except Exception as exc:
            failed += 1
            say(f"  ! a note for {schema} of {at:%Y-%m-%d %H:%M} UTC could not be applied: {type(exc).__name__}: {exc}")
    return len(people), rows, failed


def keep_journal_notes(url: str, family_schema: str, notes: list, present: list) -> int:
    have = {note[:3] for note in present}
    missing = [note for note in notes if note[:3] not in have]
    with psycopg.connect(url) as conn:
        for bot, schema, at, user in missing:
            plain = isinstance(user, int)
            conn.execute(f"INSERT INTO {family_schema}.erasures (bot, db_schema, erased_at, sealed_user, user_id) "
                         f"VALUES (%s, %s, %s, %s, %s)",
                         (bot, schema, at, None if plain else user, user if plain else None))
        conn.commit()
    return len(missing)


def restore(url: str, copy_path: Path, latest_path: "Path | None", journal: "Path | None",
            now: "datetime | None" = None, say=print, identity: "str | None" = None) -> None:
    import family_db
    import family_link
    import reserve
    now = now or datetime.now(timezone.utc)
    archive, taken_at, kind = read_copy(copy_path, identity)
    if now - taken_at > timedelta(days=reserve.KEEP_DAYS):
        raise Refusal(f"that copy was taken {taken_at:%Y-%m-%d}, more than {reserve.KEEP_DAYS} days ago. "
                      f"No copy that old is ever restored (LEGAL.md).")
    latest = None
    if latest_path is not None:
        latest_archive, latest_at, latest_kind = read_copy(latest_path, identity)
        if latest_kind != "latest":
            raise Refusal("--latest takes the volume's latest.reserve")
        if latest_at > taken_at:
            latest = latest_archive
        else:
            say(f"--latest ({latest_at:%Y-%m-%d %H:%M} UTC) is not newer than --copy; it is not used.")
    with psycopg.connect(url) as conn:
        alive = family_link.fresh_heartbeats(conn, ALIVE_WITHIN_SECONDS)
    if alive:
        raise Refusal(f"these bots look alive (a heartbeat in the last {ALIVE_WITHIN_SECONDS // 60} minutes): "
                      f"{', '.join(alive)}. Stop them, wait, and run this again; nothing was restored")

    with tempfile.TemporaryDirectory(prefix="restore-") as folder:
        say(f"Restoring the {kind} copy of {taken_at:%Y-%m-%d %H:%M} UTC:")
        first = Path(folder) / "copy.zip"
        first.write_bytes(archive)
        family_db.restore(url, first, "replace", None, False)
        if latest is not None:
            say(f"\nOver it, the volume's current copy of {latest_at:%Y-%m-%d %H:%M} UTC:")
            second = Path(folder) / "latest.zip"
            second.write_bytes(latest)
            family_db.restore(url, second, "replace", None, False)

    family_link.init_family_schema()
    present = table_notes(url, family_link.FAMILY_SCHEMA)
    from_journal = journal_notes(journal)
    people, rows, failed = erase_again(present + from_journal, taken_at, say, identity)
    added = keep_journal_notes(url, family_link.FAMILY_SCHEMA, from_journal, present)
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
    parser = argparse.ArgumentParser(prog="main.py --module manager.restore")
    parser.add_argument("--database-url-env", required=True, metavar="NAME")
    parser.add_argument("--backup-key-file", type=Path, metavar="PATH",
                        help="the offline key's private half (AGE-SECRET-KEY-1...), for encrypted copies and notes")
    parser.add_argument("--copy", required=True, type=Path,
                        help="the nightly copy: botfamily_<date>.zip.age from Telegram, or the volume's nightly.reserve")
    parser.add_argument("--latest", type=Path, help="the volume's latest.reserve")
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
    os.environ["DATABASE_URL"] = url
    try:
        identity = args.backup_key_file.read_text(encoding="ascii") if args.backup_key_file else None
        restore(url, args.copy, args.latest, args.erasures, identity=identity)
        return 0
    except Refusal as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
