#!/usr/bin/env python3
"""Open the data sealed with the data key (2.1.1 to 3.0.0) and store it plain, in every schema of the family.

Each 3.1.0 bot does the same for its own schema when it starts (family_link.open_sealed_data), so this is
for a dry run before a deploy (--dry-run: everything is done, the counts are printed, and it is rolled
back), for a database restored from a copy taken before 3.1.0 (restore_reserve.py runs it), and for
TestBot's family. The database address is taken from an environment variable, never as an argument, and
no id, name or sealed value is printed: only counts.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import importlib.util
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANAGER = "manager_bot"
REAL_FAMILY = "family"
TEST_FAMILY = "testbot_family"
ALIVE_WITHIN_SECONDS = 180

_registered = False


class Refusal(Exception):
    pass


def _bot_modules_ready() -> None:
    global _registered
    if _registered:
        return
    main = sys.modules.get("main")
    if main is None or getattr(main, "ROOT", None) != ROOT:
        spec = importlib.util.spec_from_file_location("main", ROOT / "main.py")
        main = importlib.util.module_from_spec(spec)
        sys.modules["main"] = main
        spec.loader.exec_module(main)
    for bot in main.discover()[0]:
        main.register(bot)
    if main._BotFinder not in sys.meta_path:
        sys.meta_path.insert(0, main._BotFinder)
    _registered = True


def load_bot_db(folder: str):
    _bot_modules_ready()
    return importlib.import_module(f"{folder}.db")


def load_family_link():
    _bot_modules_ready()
    return importlib.import_module(f"{MANAGER}.family_link")


def load_unseal():
    _bot_modules_ready()
    return importlib.import_module(f"{MANAGER}.unseal")


# Point every loaded copy of vault.py at `key_file` (each bot has its own copy, read at import).
def hand_over_key(key_file: str) -> None:
    os.environ["DATA_KEY_FILE"] = key_file
    for name, module in list(sys.modules.items()):
        if name.endswith(".vault") and hasattr(module, "require"):
            module.KEY_FILE = key_file
            module._keys = None


def default_families(conn) -> "list[str]":
    names = {row[0] for row in conn.execute(
        "SELECT nspname FROM pg_catalog.pg_namespace "
        "WHERE nspname <> 'information_schema' AND nspname NOT LIKE 'pg\\_%'").fetchall()}
    return [REAL_FAMILY] + ([TEST_FAMILY] if any(name.startswith("testbot_") for name in names) else [])


def refuse_if_alive(conn, link, fams: "list[str]", alive_within: int, nothing_done: str) -> None:
    alive = [bot for family in fams for bot in link.fresh_heartbeats(conn, alive_within, family)]
    if alive:
        raise Refusal("these bots look alive (a heartbeat in the last "
                      f"{alive_within // 60} minutes): {', '.join(sorted(set(alive)))}. "
                      f"Stop them, wait, and run this again; {nothing_done}")


def family_schemas(conn, family: str) -> "list[str]":
    prefix = family[:-len("family")] if family.endswith("family") else ""
    rows = conn.execute(
        "SELECT DISTINCT schemaname FROM pg_catalog.pg_tables "
        "WHERE schemaname <> 'information_schema' AND schemaname NOT LIKE 'pg\\_%'").fetchall()
    return sorted(name for (name,) in rows if name != family
                  and (name.startswith(prefix) if prefix else not name.startswith("testbot_")))


# Open every schema of `families`, each in a transaction of its own (as the bots do at start), committed
# unless `dry_run`. Returns {"schema: what": count}; raises unseal.KeyNeeded or unseal.TooMuchLoss.
def open_all(url: str, families: "list[str] | None" = None, dry_run: bool = False,
             accept_loss: "bool | None" = None, say=print) -> dict:
    import psycopg

    unseal = load_unseal()
    totals: dict = {}
    with psycopg.connect(url) as conn:
        families = families or default_families(conn)
        plan = [(family, schema) for family in families for schema in family_schemas(conn, family)]
    for family, schema in plan:
        with psycopg.connect(url) as conn:
            report = unseal.open_schema(conn, schema, family, accept_loss=accept_loss)
            (conn.rollback if dry_run else conn.commit)()
        for what, count in report.items():
            if isinstance(count, int) and count:
                totals[what] = count
                say(f"  {what}: {count}")
    say(("Dry run, rolled back: " if dry_run else "Done: ")
        + (f"{sum(totals.values())} change(s)." if totals else "nothing sealed was left."))
    return totals


_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if any("://" in arg for arg in argv):
        print("The database address is never taken as an argument. Put it in an environment "
              "variable and give --database-url-env that variable's NAME.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--database-url-env", required=True, metavar="NAME",
                        help="the NAME of the environment variable that holds the database URL")
    parser.add_argument("--key-file", metavar="PATH", help="the data key file (default: DATA_KEY_FILE)")
    parser.add_argument("--family", action="append", help="family schema (default: family, and "
                                                          "testbot_family when TestBot's schemas exist)")
    parser.add_argument("--dry-run", action="store_true", help="do everything, print the counts, roll back")
    parser.add_argument("--accept-loss", action="store_true",
                        help="delete AnonBot rows that cannot be mapped even when there are many")
    parser.add_argument("--even-if-alive", action="store_true",
                        help="run although bots have a fresh heartbeat (a dry run never needs it)")
    args = parser.parse_args(argv)
    if not _ENV_NAME.match(args.database_url_env) or not os.environ.get(args.database_url_env):
        print(f"The environment variable {args.database_url_env} is not set.", file=sys.stderr)
        return 1
    url = os.environ[args.database_url_env]
    os.environ["DATABASE_URL"] = url
    key_file = args.key_file or os.environ.get("DATA_KEY_FILE")
    if key_file:
        hand_over_key(key_file)
    _bot_modules_ready()
    unseal = load_unseal()
    try:
        if not (args.dry_run or args.even_if_alive):
            import psycopg

            with psycopg.connect(url) as conn:
                refuse_if_alive(conn, load_family_link(), args.family or default_families(conn),
                                ALIVE_WITHIN_SECONDS, "nothing was changed")
        open_all(url, args.family, args.dry_run, args.accept_loss or None)
        return 0
    except Refusal as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    except (unseal.KeyNeeded, unseal.TooMuchLoss) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        sys.exit(main())
