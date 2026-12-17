# Surviving a restart or a redeploy without anybody noticing.
#
# A redeploy replaces the running container. The old one keeps running while the new one builds; once
# the new one has started, Railway keeps the old one for the service's overlap time, then sends it SIGTERM
# and allows up to its draining time (120 s) before SIGKILL. Railway's docs say a service with a volume
# never has two deployments mounted at once, but on 2026-11-10 production (MumuCombined, which had a
# volume) showed a new container starting while the old one still polled, so the code does not count on
# it: on SIGTERM a bot stops polling at once (_drain_and_stop), and an overlap of 0 keeps the two from
# ever polling together. Telegram keeps the updates sent in any gap (24 h) and hands them over on the
# next getUpdates, so a gap costs latency and nothing else -- as long as nothing calls
# run_polling(drop_pending_updates=True).
#
# What this file is for, then, is what a restart would otherwise lose:
#   1. Everything the bot was in the middle of. user_data and every ConversationHandler state live in
#      the process's memory; PostgresPersistence writes both to the bot's own schema, so the new
#      process picks a conversation up mid-sentence.
#   2. Work in flight. An encode or a download running at SIGTERM is waited for (up to
#      SIGTERM_WAIT_SECONDS); whoever is still waiting after that is told, in their own chat, that an
#      update interrupted them, instead of watching "converting..." forever. busy() marks that work.
#   3. The operator being paged for a deploy done on purpose: mark_expected_restart() leaves a note
#      that ManagerBot's watchdog reads.
# And, at the end, the soft stop behind ManagerBot's /shutdown and /restart.
#
# Until 3.0.0 a lease row (family.poll_lease) made a new process wait for the old one to stop polling,
# and ManagerBot's /pause, /warn and /resume announced an update and kept a waitlist of people to tell
# when it was over. Both went after 3.0.0 (the operator's call, 2026-12-17): Railway starts the new
# container only once its build is done, and the old one now stops polling the moment it is told to stop.
# drop_retired_tables() removes their tables.
#
# Copied byte-identically into every bot, like shared_features.py, family_link.py and live_message.py.
# Everything here is opt-out with one setting (DEPLOY_SAFETY=off), and every piece degrades to "the way
# it worked before" rather than to a bot that will not start.
from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
import signal
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import db
import vault

logger = logging.getLogger(__name__)

ENABLED = os.environ.get("DEPLOY_SAFETY", "on").lower() not in ("off", "0", "false", "no")

# Saved state older than this is not loaded at startup, and is deleted when noticed. Matches
# shared_features' USER_DATA_TTL_HOURS: a conversation nobody has touched for half a day is over.
STATE_TTL_HOURS = int(os.environ.get("DEPLOY_STATE_TTL_HOURS", "12"))

# How often in-memory state is written out besides at shutdown: insurance against the ways a process
# dies without warning (an OOM kill, a host failure). One small upsert per changed user per pass.
PERSIST_SECONDS = float(os.environ.get("DEPLOY_PERSIST_SECONDS", "180"))

_app = None
_draining = False
_drain_started: float | None = None
_bot_id: str | None = None


STATE_TABLE = "runtime_state"

# ---- 2. State that outlives the process ----
# One table in the bot's own schema (search_path is already pointed there by
# db.py, so this needs no qualification and cannot collide with a sibling's).
#
# JSONB rather than pickle, on purpose. It is readable from ManagerBot's /sql,
# it can be pruned by age with plain SQL, and it cannot execute anything on
# the way back in. The price is that values which are not JSON -- notably
# whole telegram.Message objects -- are dropped instead of stored; every
# caller in this family already treats those as in-memory-only, and the one
# place that keeps one (AnonBot's held message) has said "expired" when it is
# missing since the day it was written.
#
# What the table's rows are sealed under (shared/security/vault.py).
STATE_PURPOSE = "lifecycle.state"


# Sealed since 2.1.2CHL. user_data holds a person's language, a half-built
# pack's name, an AnonBot inbox token; a conversation's key says who is in
# which chat. So a row keeps neither in the clear:
#   key    the same shape as before, each id replaced by its pseudonym, so the
#          primary key still finds a person's row and /deletemydata can still
#          delete it (forget_user);
#   value  {"sealed": <base64>}, which opens to {"key": <the original key>,
#          "data": <the original value>}.
# Reading opens every row and hands back the original key and value, so
# nothing above this block ever sees a pseudonym. A row that does not open,
# or whose sealed key is not the one it sits under, is skipped with a warning
# (the table and the kind, never a key or a value).
#
# The key a row is stored under. ValueError when `key` is not one this
# table knows how to hide (a part that is not a number, a part that already
# is a pseudonym, a kind not stored here) -- never a plain key by default.
def _pseudo_key(kind: str, key: str) -> str:
    if kind == "user":
        return str(vault.pseudonym(int(key)))
    if kind == "conversation":
        name, bar, pair = key.partition("|")
        if not bar:
            raise ValueError("a conversation key has the form name|chat:user")
        return f"{name}|" + ":".join(str(vault.pseudonym(int(part))) for part in pair.split(":"))
    raise ValueError(f"unknown kind of saved state: {kind!r}")


# (the key to store, the value to store) for one row.
def _seal_state(kind: str, key: str, value) -> "tuple[str, dict]":
    stored_key = _pseudo_key(kind, key)
    blob = vault.seal_json({"key": key, "data": value}, STATE_PURPOSE)
    return stored_key, {"sealed": base64.b64encode(blob).decode("ascii")}


# (the original key, the original value) of a stored row. VaultError when
# the row is not sealed, does not open, or has been moved to another key.
def unseal_state(kind: str, stored_key: str, stored_value) -> "tuple[str, object]":
    if not isinstance(stored_value, dict) or not isinstance(stored_value.get("sealed"), str):
        raise vault.VaultError("A saved state row is not sealed")
    try:
        blob = base64.b64decode(stored_value["sealed"], validate=True)
    except (ValueError, binascii.Error):
        raise vault.VaultError("A saved state row is not sealed") from None
    try:
        payload = vault.open_json(blob, STATE_PURPOSE)
    # it opened, but is not the JSON that was sealed
    except ValueError:
        raise vault.VaultError("A saved state row is malformed") from None
    try:
        key, data = payload["key"], payload["data"]
        belongs = _pseudo_key(kind, key) == stored_key
    except (KeyError, TypeError, ValueError, AttributeError):
        raise vault.VaultError("A saved state row is malformed") from None
    if not belongs:
        raise vault.VaultError("A saved state row does not belong to its key")
    return key, data


def init_state_table() -> None:
    with db.pooled() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
                kind       TEXT NOT NULL,
                key        TEXT NOT NULL,
                value      JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (kind, key)
            )
            """
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{STATE_TABLE}_age "
            f"ON {STATE_TABLE} (updated_at)"
        )
        conn.commit()


# `value` if it survives a JSON round trip unchanged, else None.
#
# Tuples are the one thing deliberately *not* accommodated: JSON has no
# tuple, so one would come back as a list and quietly change type under
# code that unpacked it. Nothing in this family keeps a tuple in user_data
# that has to survive a restart, so refusing them is safer than converting
# them.
def _json_safe(value):
    import json

    try:
        encoded = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    if json.loads(encoded) != value:
        return None
    return value


def _clean(data: dict) -> dict:
    out = {}
    for key, value in data.items():
        if not isinstance(key, str):
            continue
        kept = _json_safe(value)
        if kept is None and value is not None:
            logger.debug("Not persisting user_data[%r]: not JSON", key)
            continue
        out[key] = value
    return out


def _write_state(rows: list[tuple[str, str, dict]]) -> None:
    if not rows:
        return
    from psycopg.types.json import Jsonb

    sealed = []
    for kind, key, value in rows:
        try:
            stored_key, stored_value = _seal_state(kind, key, value)
        except ValueError:
            logger.warning("%s: not saving a %s row whose key cannot be hidden.", STATE_TABLE, kind)
            continue
        sealed.append((kind, stored_key, Jsonb(stored_value)))
    if not sealed:
        return
    with db.pooled() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                f"""
                INSERT INTO {STATE_TABLE} (kind, key, value, updated_at)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (kind, key) DO UPDATE
                SET value = excluded.value, updated_at = excluded.updated_at
                """,
                sealed,
            )
        conn.commit()


def _delete_state(rows: list[tuple[str, str]]) -> None:
    stored = []
    for kind, key in rows:
        try:
            stored.append((kind, _pseudo_key(kind, key)))
        except ValueError:
            # never saved under a key that could be hidden, so there is nothing to delete
            continue
    if not stored:
        return
    with db.pooled() as conn:
        with conn.cursor() as cur:
            cur.executemany(f"DELETE FROM {STATE_TABLE} WHERE kind = %s AND key = %s", stored)
        conn.commit()


# Everything of one kind that is still young enough to mean something,
# deleting the rest on the way past -- the only pruning this table needs,
# and it happens once per process start. (key, value) as they were saved,
# the ids real again; a row that does not open is skipped.
def _read_state(kind: str) -> list[tuple[str, dict]]:
    with db.pooled() as conn:
        conn.execute(
            f"DELETE FROM {STATE_TABLE} WHERE updated_at < now() - make_interval(hours => %s)",
            (STATE_TTL_HOURS,),
        )
        cur = conn.execute(f"SELECT key, value FROM {STATE_TABLE} WHERE kind = %s", (kind,))
        rows = cur.fetchall()
        conn.commit()
    opened = []
    for stored_key, stored_value in rows:
        try:
            opened.append(unseal_state(kind, stored_key, stored_value))
        except vault.VaultError:
            logger.warning("%s: a saved %s row did not open -- skipping it.", STATE_TABLE, kind)
    return opened


def _key_usable() -> bool:
    import family_link

    return family_link.vault_usable()


def forget_user(user_id: int) -> int:
    if not _key_usable():
        return 0
    who = vault.pseudonym(user_id)
    removed = 0
    with db.pooled() as conn:
        if conn.execute("SELECT to_regclass(%s)", (STATE_TABLE,)).fetchone()[0] is not None:
            cur = conn.execute(
                f"DELETE FROM {STATE_TABLE} WHERE (kind = 'user' AND key = %s) "
                f"OR (kind = 'conversation' AND (key LIKE %s OR key LIKE %s))",
                (str(who), f"%:{who}", f"%|{who}"),
            )
            removed += cur.rowcount or 0
        conn.commit()
    return removed


try:
    from telegram.ext import BasePersistence, PersistenceInput
except ImportError:  # pragma: no cover -- only if PTB is missing entirely
    BasePersistence = object
    PersistenceInput = None


# user_data and conversation states, in the bot's own Postgres schema.
#
# Written at shutdown (python-telegram-bot calls flush() there) and every
# PERSIST_SECONDS in between, not on every update: the point is to survive
# a restart, and a restart gives ample warning. Conversation states are the
# exception -- they are single small rows, they change rarely, and being
# one state behind is the difference between picking a conversation up and
# dropping it, so those are written as they happen.
class PostgresPersistence(BasePersistence):
    def __init__(self):
        super().__init__(
            store_data=PersistenceInput(
                bot_data=False, chat_data=False, user_data=True, callback_data=False
            ),
            # python-telegram-bot's own timer only *collects* changes (it
            # calls update_user_data and stops there); the writing is driven
            # from install()'s job below, so PTB's pass is pushed far out
            # rather than doing the same deep copies twice a period.
            update_interval=max(PERSIST_SECONDS * 10, 600),
        )
        self._user_data: dict[int, dict] = {}
        self._dirty_users: set[int] = set()
        self._dropped_users: set[int] = set()
        self._conversations: dict[str, dict] = {}
        self._conversations_loaded = False


    # ---- loading, once, at startup ----
    async def get_user_data(self) -> dict[int, dict]:
        try:
            rows = await asyncio.to_thread(_read_state, "user")
        except Exception:
            logger.warning("Could not read saved user state; starting with none.", exc_info=True)
            return {}
        loaded = {}
        for key, value in rows:
            try:
                loaded[int(key)] = dict(value)
            except (TypeError, ValueError):
                continue
        self._user_data = loaded
        if loaded:
            logger.info("Restored in-progress state for %d user(s).", len(loaded))
        return loaded

    async def get_conversations(self, name: str) -> dict:
        if not self._conversations_loaded:
            self._conversations_loaded = True
            try:
                rows = await asyncio.to_thread(_read_state, "conversation")
            except Exception:
                logger.warning("Could not read saved conversations; starting with none.", exc_info=True)
                rows = []
            for key, value in rows:
                handler, _, pair = key.partition("|")
                try:
                    # Rebuilt with the same arity it was stored with: a
                    # ConversationHandler's key is (chat, user) by default but
                    # (user,) with per_chat=False, and handing back the wrong
                    # shape would silently match nothing.
                    conv_key = tuple(int(part) for part in pair.split(":"))
                except ValueError:
                    continue
                self._conversations.setdefault(handler, {})[conv_key] = value.get("state")
        restored = self._conversations.get(name, {})
        if restored:
            logger.info("Restored %d open %s conversation(s).", len(restored), name)
        return dict(restored)

    async def get_bot_data(self):
        return {}

    async def get_chat_data(self):
        return {}

    async def get_callback_data(self):
        return None


    # ---- collecting changes ----
    async def update_user_data(self, user_id: int, data: dict) -> None:
        self._user_data[user_id] = data
        self._dirty_users.add(user_id)
        self._dropped_users.discard(user_id)

    async def update_conversation(self, name: str, key: tuple, new_state) -> None:
        conversations = self._conversations.setdefault(name, {})
        if new_state is None:
            conversations.pop(key, None)
        else:
            conversations[key] = new_state
        row_key = f"{name}|" + ":".join(str(part) for part in key)
        try:
            if new_state is None:
                await asyncio.to_thread(_delete_state, [("conversation", row_key)])
            else:
                await asyncio.to_thread(_write_state, [("conversation", row_key, {"state": new_state})])
        except Exception:
            logger.debug("Could not persist a conversation state", exc_info=True)

    async def drop_user_data(self, user_id: int) -> None:
        self._user_data.pop(user_id, None)
        self._dirty_users.discard(user_id)
        self._dropped_users.add(user_id)

    async def update_bot_data(self, data) -> None:
        return None

    async def update_chat_data(self, chat_id: int, data) -> None:
        return None

    async def update_callback_data(self, data) -> None:
        return None

    async def drop_chat_data(self, chat_id: int) -> None:
        return None

    async def refresh_user_data(self, user_id: int, user_data: dict) -> None:
        return None

    async def refresh_chat_data(self, chat_id: int, chat_data) -> None:
        return None

    async def refresh_bot_data(self, bot_data) -> None:
        return None


    # ---- writing them out ----
    async def flush(self) -> None:
        dirty, dropped = set(self._dirty_users), set(self._dropped_users)
        writes, deletes = [], [("user", str(u)) for u in dropped]
        for user_id in dirty:
            kept = _clean(self._user_data.get(user_id) or {})
            if kept:
                writes.append(("user", str(user_id), kept))
            else:
                # Their state emptied out -- a /cancel, a /done, or nothing
                # worth keeping in the first place. Without this the row
                # would be restored as an empty dict forever.
                deletes.append(("user", str(user_id)))
        self._dirty_users.clear()
        self._dropped_users.clear()
        if not writes and not deletes:
            return
        try:
            await asyncio.to_thread(_write_state, writes)
            await asyncio.to_thread(_delete_state, deletes)
        except Exception:
            logger.warning("Could not save in-progress state.", exc_info=True)
            # Nothing that was in this pass is known to be saved, so it is all
            # still to do: kept for the next pass rather than forgotten until
            # the person next does something. Anyone who changed, or was
            # dropped, while the write was failing is as they now are, not as
            # they were.
            self._dirty_users |= dirty - self._dropped_users
            self._dropped_users |= dropped - self._dirty_users


# ---- 3. Work that is in flight when the platform says stop ----
# python-telegram-bot already waits for running handlers before it shuts down,
# so short work finishes on its own. The problem is the long kind: a video
# encode or a download can outlast whatever grace period the platform allows
# before SIGKILL, and the user is left watching a "converting..." that will
# never change.
#
# There is no way to make that work survive. There is a way to make sure the
# user hears about it, which is all busy() does: it keeps a note of who is
# waiting on what, and the stop handler answers all of them at once.
#
# chat id -> the message to send there if this work does not survive. The
# message rather than a label, because this file is byte-identical in five
# bots and four of them are trilingual: the caller has the user's language in
# hand and this file has no business importing i18n to go and find it.
_in_flight: dict[int, tuple[int, str]] = {}
# When each stretch began, so a soft stop that finds one can say how long it has run.
_in_flight_since: dict[int, float] = {}
_next_ticket = 0


# True once a stop signal has arrived. Check it before starting
# anything slow -- see the guard in each bot's media handlers.
def is_draining() -> bool:
    return _draining


# Mark a stretch of slow work, so a redeploy in the middle of it ends
# with an explanation rather than with silence.
#
# async with lifecycle.busy(chat_id, i18n.t(lang, "restarting_send_again")):
#     ...
#
# `if_interrupted` is the finished, translated message to send if a stop
# signal arrives while this is running -- and nothing at all otherwise.
@asynccontextmanager
async def busy(chat_id: int, if_interrupted: str):
    global _next_ticket
    _next_ticket += 1
    ticket = _next_ticket
    _in_flight[ticket] = (chat_id, if_interrupted)
    _in_flight_since[ticket] = time.monotonic()
    try:
        yield
    finally:
        _in_flight.pop(ticket, None)
        _in_flight_since.pop(ticket, None)


# One message each, to everyone who was mid-something. Best-effort and
# strictly time-boxed: this runs inside the platform's shutdown grace
# period, and holding that up to retry a send helps nobody.
async def _tell_the_interrupted(bot) -> None:
    waiting = list(_in_flight.values())
    if not waiting:
        return
    logger.info("Telling %d user(s) that an update interrupted them.", len(waiting))
    for chat_id, message in waiting:
        try:
            await asyncio.wait_for(
                bot.send_message(chat_id=chat_id, text=message), timeout=5,
            )
        except Exception:
            logger.debug("Could not warn %s about the restart", chat_id, exc_info=True)


RESTART_NOTE_PREFIX = "restarting:"


def mark_expected_restart(bot_id: str) -> None:
    try:
        import family_link

        with db.pooled() as conn:
            conn.execute(
                f"""
                INSERT INTO {family_link.FAMILY_SCHEMA}.settings (key, value)
                VALUES (%s, %s)
                ON CONFLICT (key) DO UPDATE SET value = excluded.value
                """,
                (RESTART_NOTE_PREFIX + bot_id, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
    except Exception:
        logger.debug("Could not leave a redeploy note", exc_info=True)


# True when nothing slow should be *started*: a stop signal has arrived, or a soft stop is checking
# whether anybody is using the bot. The check every long handler makes (refuse_new_work).
def is_paused() -> bool:
    return _draining or _closing


# ---- 4. A deploy is not a crash ----
# ManagerBot calls a bot down when its heartbeat goes stale, which is exactly
# what a redeploy does to it. Leaving a note in the shared settings table
# lets the watchdog tell "this was on purpose" from "something is wrong"
# -- see ManagerBot's watchdog.
#
# Who is mid-something right now, as (chat_id, the message they would
# get if it were interrupted) -- one entry per stretch of slow work. The
# same registry the shutdown path reads; the data-key recheck waits for it
# to empty before it restarts the bot.
def in_flight() -> "list[tuple[int, str]]":
    return list(_in_flight.values())


# ---- Wiring ----
#
# Pass to ApplicationBuilder().persistence(). None when deploy safety is
# off, in which case every ConversationHandler must also drop
# persistent=True -- which is what persistent() below is for.
def persistence():
    if not ENABLED:
        return None
    if not _key_usable():
        logger.warning("No saved state: the data key is not usable, so conversations will not "
                       "survive a restart until it is.")
        return None
    try:
        init_state_table()
    except Exception as exc:
        logger.warning(
            "No state table (%s) -- conversations will not survive a restart, "
            "which is how this bot behaved before.", exc,
        )
        return None
    return PostgresPersistence()


_persistence_on = False


# For ConversationHandler(persistent=..., name=...). Adding a persistent
# handler to an Application that has no persistence is an error, so the two
# have to agree.
def persistent() -> bool:
    return _persistence_on


def _on_stop_signal(sig: int) -> None:
    global _draining, _drain_started
    if _draining:
        return
    _draining = True
    _drain_started = time.monotonic()
    logger.info("Got %s -- draining. Finishing what's in flight, then stopping.",
                signal.Signals(sig).name if hasattr(signal, "Signals") else sig)
    app = _app
    if app is None:
        return
    asyncio.get_running_loop().create_task(_drain_and_stop(app))


async def _drain_and_stop(app) -> None:
    # Stop taking updates first, before waiting for the work in flight: the new container may already be
    # polling (Railway's overlap), and Telegram hands each update to one poller only. Updates already
    # fetched are still handled (Application.stop() queues its stop signal behind them), and the work
    # in flight carries on below. Without the poll lease this is what keeps two copies from sharing a
    # token for the whole drain.
    try:
        if app.updater is not None and app.updater.running:
            await app.updater.stop()
    except Exception:
        logger.debug("Could not stop polling ahead of the drain", exc_info=True)
    # Off the event loop: this is a database write, and the signal handler
    # that led here runs *in* the loop -- blocking it would hold up the
    # very shutdown it is announcing.
    if _bot_id:
        try:
            await asyncio.to_thread(mark_expected_restart, _bot_id)
        except Exception:
            logger.debug("Could not leave a redeploy note", exc_info=True)
    try:
        await _wait_for_work(SIGTERM_WAIT_SECONDS)
    except Exception:
        logger.debug("Could not wait for work in progress", exc_info=True)
    try:
        await _tell_the_interrupted(app.bot)
    except Exception:
        logger.debug("Drain announcement failed", exc_info=True)
    try:
        app.stop_running()
    except RuntimeError:
        # A stop signal that arrived before run_polling() had finished
        # starting. Nothing is serving anyone yet, so there is nothing to
        # drain gracefully -- just go.
        logger.info("Stopped before startup finished; exiting.")
        os._exit(0)


async def optional(name: str, step) -> None:
    try:
        result = step() if callable(step) else step
        if asyncio.iscoroutine(result):
            await result
    except Exception:
        logger.warning("Startup step %r failed; the bot starts without it.", name, exc_info=True)


def optional_now(name: str, step, *args):
    try:
        return step(*args)
    except Exception:
        logger.warning("Startup step %r failed; the bot starts without it.", name, exc_info=True)
        return None


def can_handle_signals() -> bool:
    return sys.platform != "win32" and hasattr(signal, "SIGTERM")


# Wrap each bot's run_polling() arguments.
#
# Where the stop signals can be taken here, they are, because
# python-telegram-bot's own handler goes straight to shutdown and there is
# no way to get a word in before it -- and the word is the whole point:
# an update interrupted the work, send it again. Where they cannot (Windows has
# no loop.add_signal_handler), the key is simply left out and PTB's own
# default handling stands.
def polling_kwargs(**extra) -> dict:
    if ENABLED and can_handle_signals():
        extra["stop_signals"] = ()
    return extra


# Collect what changed and write it out. Both halves are needed: PTB's
# update_persistence() is what copies live user_data into the persistence
# object, and flush() is what puts it in Postgres.
async def _persist_job(context) -> None:
    app = _app
    if app is None or app.persistence is None:
        return
    try:
        await app.update_persistence()
        await app.persistence.flush()
    except Exception:
        logger.debug("Periodic state save failed; the next pass retries", exc_info=True)


# One line in each bot's main(), next to family_link.attach().
#
# Everything it wires is best-effort: a bot whose database is unreachable
# keeps running exactly as it did before any of this existed. `admin_ids`
# are the operator's accounts, whose own messages do not count as somebody using the bot
# when a soft stop asks.
def install(app, bot_id: str, admin_ids=()) -> None:
    global _app, _bot_id, _persistence_on, _admins
    _app, _bot_id = app, bot_id
    _admins = frozenset(int(x) for x in admin_ids or ())
    _persistence_on = app.persistence is not None
    if not ENABLED:
        logger.info("Deploy safety off (DEPLOY_SAFETY=off).")
        return
    if not _persistence_on:
        logger.warning("Running without persistence -- open conversations will not survive a restart.")
    elif app.job_queue is not None:
        app.job_queue.run_repeating(_persist_job, interval=PERSIST_SECONDS, first=PERSIST_SECONDS)
    logger.info("Deploy safety on: state in %s, in-flight work waited for and announced on SIGTERM.",
                STATE_TABLE)


# Register as (part of) each bot's post_init, before it starts polling:
# it takes the stop signals so a redeploy can say goodbye properly.
async def on_start(bot_id: str) -> None:
    global _bot_id
    _bot_id = bot_id
    if not ENABLED:
        return
    # Running again, so whatever stop the last /shutdown recorded is over.
    try:
        await asyncio.to_thread(_set_note, STOPPED_NOTE_PREFIX + bot_id, "")
    except Exception:
        logger.debug("Could not clear the stopped-on-purpose note", exc_info=True)

    try:
        await asyncio.to_thread(drop_retired_tables)
    except Exception:
        logger.debug("Could not drop the retired tables; the next start tries again", exc_info=True)

    # polling_kwargs() has told python-telegram-bot not to install its own handlers, so if none of
    # these land the process would be deaf to SIGTERM and the host would go straight to SIGKILL. The
    # plain signal.signal() fallback exists for that case alone.
    if not can_handle_signals():
        return

    loop = asyncio.get_running_loop()
    wanted = (signal.SIGTERM, signal.SIGINT)
    installed = 0
    for sig in wanted:
        try:
            loop.add_signal_handler(sig, _on_stop_signal, sig)
            installed += 1
        except (NotImplementedError, RuntimeError):
            logger.debug("Could not take signal %s through the loop.", sig)
    if installed:
        return
    for sig in wanted:
        try:
            signal.signal(sig, lambda number, frame: loop.call_soon_threadsafe(_on_stop_signal, number))
        except (ValueError, OSError):
            logger.warning("Nothing could take signal %s -- shutdown will not be graceful.", sig)


# Register as the *first* thing in each bot's post_stop -- before
# flush_on_shutdown(), which closes the connection pool these writes go
# through.
#
# python-telegram-bot flushes persistence itself a moment later, during
# shutdown(). Doing it here as well is what makes the ordering explicit
# instead of load-bearing: by the time the pool closes, the state is
# already written.
async def on_stop(application) -> None:
    if application.persistence is not None:
        try:
            await application.update_persistence()
            await application.persistence.flush()
            logger.info("In-progress state saved -- the next start picks it up.")
        except Exception:
            logger.warning("Could not save in-progress state on the way out.", exc_info=True)


RETIRED_TABLES = ("poll_lease", "update_waitlist")


# The tables of the poll lease and of /pause's waitlist, and /pause's flags, removed after 3.0.0. The
# waitlist held sealed ids of people turned away during an update, so it must not be left behind with
# nothing pruning it. Five services start at once: whichever gets here first does it, and a short lock
# timeout keeps a start from ever waiting on it. A rollback to 3.0.0 makes both tables again, empty.
def drop_retired_tables() -> None:
    import family_link

    with db.pooled() as conn:
        conn.execute("SET LOCAL lock_timeout = '5s'")
        for table in RETIRED_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {family_link.FAMILY_SCHEMA}.{table}")
        if conn.execute("SELECT to_regclass(%s)", (f"{family_link.FAMILY_SCHEMA}.settings",)).fetchone()[0]:
            conn.execute(f"DELETE FROM {family_link.FAMILY_SCHEMA}.settings WHERE key LIKE %s", ("maintenance:%",))
        conn.commit()


# --- Soft stop -------------------------------------------------------------------------------------
# The only way a service is meant to go down: ManagerBot's /shutdown (exit 0, it stays down) or
# /restart (exit 1, the host starts it again). It first closes the door -- every bot in the process
# declines new slow work, with no await in between -- then looks for anybody using any of them, and
# reopens and refuses if it finds one. "In use", for one bot (usage_here):
#   - slow work in progress: a busy() stretch (StickerBot, DownloaderBot) or a registered work source
#     (ConvertBot's conversions, queued or running);
#   - updates received and not yet handled;
#   - somebody other than the admins sent it anything -- a message, a button, a payment -- in the
#     last QUIET_MINUTES;
#   - somebody other than the admins is part-way through a conversation (a pack being built, a reply
#     being written) and took a step in the last CONVERSATION_MINUTES;
# and, for the process, a bus command still running on any of its bots (a broadcast, a gift, a dump).
# A stop signal from the host (a deploy, Railway's Restart/Remove) cannot be refused; it waits up to
# SIGTERM_WAIT_SECONDS for work in progress instead, inside the host's draining window.
QUIET_MINUTES = float(os.environ.get("SOFTSTOP_QUIET_MINUTES", "5"))
CONVERSATION_MINUTES = float(os.environ.get("SOFTSTOP_CONVERSATION_MINUTES", "20"))
STOP_REQUEST_MAX_AGE_SECONDS = 300
STOP_DELAY_SECONDS = 3.0
SIGTERM_WAIT_SECONDS = float(os.environ.get("DEPLOY_SIGTERM_WAIT_SECONDS", "60"))
STOPPED_NOTE_PREFIX = "stopped:"

_closing = False
_admins: frozenset = frozenset()
_work_sources: dict = {}
_stop_requested = False


# `count()` -> how many pieces of slow work of this kind are queued or running now.
def add_work_source(name: str, count) -> None:
    _work_sources[name] = count


def _work_counts() -> "dict[str, int]":
    counts = {}
    if _in_flight:
        counts["slow work"] = len(_in_flight)
    for name, count in _work_sources.items():
        try:
            n = int(count() or 0)
        except Exception:
            logger.debug("Work source %s could not be counted", name, exc_info=True)
            n = 0
        if n:
            counts[name] = n
    return counts


# Until nothing slow is in progress here, or `limit` seconds.
async def _wait_for_work(limit: float) -> None:
    deadline = time.monotonic() + max(0.0, limit)
    announced = False
    while _work_counts() and time.monotonic() < deadline:
        if not announced:
            announced = True
            logger.info("Waiting up to %.0fs for work in progress: %s", limit, _work_counts())
        await asyncio.sleep(1.0)


def _minutes(seconds: float) -> str:
    seconds = max(0.0, seconds)
    return f"{seconds:.0f}s" if seconds < 90 else f"{seconds / 60:.0f}m"


# The keys of every open conversation of every ConversationHandler in the app.
def _conversation_users(app) -> "list[tuple]":
    from telegram.ext import ConversationHandler
    keys = []
    for handlers in getattr(app, "handlers", {}).values():
        for handler in handlers:
            if isinstance(handler, ConversationHandler):
                keys.extend(tuple(key) if isinstance(key, (tuple, list)) else (key,)
                            for key in getattr(handler, "_conversations", {}) or {})
    return keys


# Why this bot counts as in use right now, as short phrases about how many and how long ago, never who; empty when it does not.
def usage_here() -> "list[str]":
    reasons = []
    now = time.monotonic()
    for name, n in _work_counts().items():
        reasons.append(f"{n} {name} in progress")
    if _in_flight_since:
        reasons.append(f"the oldest started {_minutes(now - min(_in_flight_since.values()))} ago")
    app = _app
    if app is None:
        return reasons
    queue = getattr(app, "update_queue", None)
    if queue is not None and queue.qsize():
        reasons.append(f"{queue.qsize()} update(s) waiting to be handled")
    wall = time.time()
    seen = {}
    for user_id, data in list(getattr(app, "user_data", {}).items()):
        if user_id in _admins or not isinstance(data, dict):
            continue
        last = data.get("_last_seen")
        if isinstance(last, (int, float)):
            seen[user_id] = last
    recent = [wall - last for last in seen.values() if wall - last < QUIET_MINUTES * 60]
    if recent:
        reasons.append(f"{len(recent)} person(s) active in the last {QUIET_MINUTES:g}m "
                       f"(latest {_minutes(min(recent))} ago)")
    try:
        open_steps = []
        for key in _conversation_users(app):
            ids = [part for part in key if isinstance(part, int) and part not in _admins]
            if not ids or any(part in _admins for part in key if isinstance(part, int)):
                continue
            last = max((seen.get(part, 0) for part in ids), default=0)
            if last and wall - last < CONVERSATION_MINUTES * 60:
                open_steps.append(wall - last)
        if open_steps:
            reasons.append(f"{len(open_steps)} conversation(s) part-way through "
                           f"(last step {_minutes(min(open_steps))} ago)")
    except Exception:
        logger.debug("Could not read the open conversations", exc_info=True)
    return reasons


# The lifecycle of every bot still running in this process (each bot has its own copy of this module); a bot stopped on its own is no longer one of them.
def _peers() -> list:
    found = [module for name, module in list(sys.modules.items())
             if (name == "lifecycle" or name.endswith(".lifecycle"))
             and getattr(module, "_app", None) is not None and hasattr(module, "usage_here")
             and getattr(module._app, "running", True) is not False]
    me = sys.modules.get(__name__)
    if me is not None and me not in found:
        found.append(me)
    return found


def _set_note(key: str, value: str) -> None:
    import family_link

    with db.pooled() as conn:
        conn.execute(
            f"""
            INSERT INTO {family_link.FAMILY_SCHEMA}.settings (key, value) VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        conn.commit()


# (bot, command, seconds running) for family commands still running on these bots, apart from stops and restarts (the one asking among them).
def _running_bus_commands(bot_ids: list) -> "list[tuple[str, str, float]]":
    import family_link

    with db.pooled() as conn:
        cur = conn.execute(
            f"""
            SELECT target_bot, command, EXTRACT(EPOCH FROM now() - claimed_at)
            FROM {family_link.FAMILY_SCHEMA}.commands
            WHERE status = 'running' AND target_bot = ANY(%s)
              AND command NOT IN ('softstop', 'softstopbot', 'restart')
              AND claimed_at > now() - interval '1 hour'
            """,
            (list(bot_ids),),
        )
        return [(row[0], row[1], float(row[2] or 0)) for row in cur.fetchall()]


def _issued_too_long_ago(issued: "str | None") -> "str | None":
    if issued is None:
        return None
    try:
        age = time.time() - float(issued)
    except ValueError:
        return None
    if age > STOP_REQUEST_MAX_AGE_SECONDS:
        return (f"Not stopping: that request is {_minutes(age)} old (it waited while this service was "
                f"down, or the bus was slow). Send it again if it still stands.")
    return None


# Stop this whole process -- every bot in it -- if nobody is using any of them; otherwise say why not. exit_code 0: stay down; 1: the host restarts it.
async def soft_stop(exit_code: int, issued: "str | None" = None) -> str:
    stale = _issued_too_long_ago(issued)
    if stale:
        return stale
    peers = _peers()
    names = sorted(str(getattr(p, "_bot_id", "?")) for p in peers)
    if any(str(getattr(p, "_bot_id", "")).startswith("manager") for p in peers):
        return ("Not stopping: ManagerBot runs in this same process, and nothing would be left to "
                "report or to bring it back. Stop this service from the host instead.")
    if any(getattr(p, "_stop_requested", False) or getattr(p, "_draining", False) for p in peers):
        return "Already stopping."

    for p in peers:
        p._closing = True
    try:
        found = {str(p._bot_id): p.usage_here() for p in peers}
        running = await asyncio.to_thread(_running_bus_commands, names)
    except Exception as exc:
        for p in peers:
            p._closing = False
        return f"Not stopping: could not check whether anybody is using it ({type(exc).__name__}: {exc})."
    for bot_id, command, seconds in running:
        found.setdefault(bot_id, []).append(f"the bus command '{command}' running for {_minutes(seconds)}")
    busy = {bot_id: reasons for bot_id, reasons in found.items() if reasons}
    if busy:
        for p in peers:
            p._closing = False
        lines = [f"Not stopping -- in use. Everything stays open. ({', '.join(names)})"]
        lines += [f"- {bot_id}: " + "; ".join(reasons) for bot_id, reasons in sorted(busy.items())]
        lines.append("Ask again once it is quiet; /idle shows the quiet hours.")
        return "\n".join(lines)

    for p in peers:
        p._stop_requested = True
    process = sys.modules.get("family_process")
    if process is not None:
        process.exit_code = exit_code
    if exit_code == 0:
        stamp = datetime.now(timezone.utc).isoformat()
        for p in peers:
            try:
                await asyncio.to_thread(_set_note, STOPPED_NOTE_PREFIX + str(p._bot_id), stamp)
            except Exception:
                logger.debug("Could not leave the stopped-on-purpose note", exc_info=True)
    logger.warning("Soft %s: nobody is using %s -- stopping in %.0fs.",
                   "restart" if exit_code else "stop", ", ".join(names), STOP_DELAY_SECONDS)
    asyncio.get_running_loop().call_later(STOP_DELAY_SECONDS, os.kill, os.getpid(), signal.SIGTERM)
    if exit_code:
        return (f"Nobody is using it. Restarting {', '.join(names)} (one service) in "
                f"{STOP_DELAY_SECONDS:.0f}s; the host starts it again.")
    return (f"Nobody is using it. Stopping {', '.join(names)} (one service) in {STOP_DELAY_SECONDS:.0f}s. "
            f"It stays down until the host starts it again (a deploy, or Redeploy on the host).")


# Stop only this bot, if nobody is using it; the other bots of its process carry on. It comes back when the process next starts.
async def soft_stop_bot(issued: "str | None" = None) -> str:
    global _closing, _stop_requested
    stale = _issued_too_long_ago(issued)
    if stale:
        return stale
    name = str(_bot_id)
    if _app is None:
        return f"Not stopping {name}: it is not running yet."
    if _stop_requested or _draining:
        return "Already stopping."
    _closing = True
    try:
        reasons = usage_here()
        running = await asyncio.to_thread(_running_bus_commands, [name])
    except Exception as exc:
        _closing = False
        return f"Not stopping {name}: could not check whether anybody is using it ({type(exc).__name__}: {exc})."
    reasons += [f"the bus command '{command}' running for {_minutes(seconds)}" for _, command, seconds in running]
    if reasons:
        _closing = False
        return (f"Not stopping {name} -- in use: " + "; ".join(reasons)
                + ". It stays open. Ask again once it is quiet.")
    _stop_requested = True
    try:
        await asyncio.to_thread(_set_note, STOPPED_NOTE_PREFIX + name, datetime.now(timezone.utc).isoformat())
    except Exception:
        logger.debug("Could not leave the stopped-on-purpose note", exc_info=True)
    others = sorted(str(p._bot_id) for p in _peers() if p is not sys.modules.get(__name__))
    logger.warning("Soft stop of %s alone: nobody is using it -- stopping in %.0fs.", name, STOP_DELAY_SECONDS)
    asyncio.get_running_loop().call_later(STOP_DELAY_SECONDS, _stop_this_bot)
    carry_on = f"; {', '.join(others)} carry on" if others else ""
    return (f"Nobody is using {name}. Stopping it alone in {STOP_DELAY_SECONDS:.0f}s{carry_on}. "
            f"It comes back when its service next starts (a /restart, a deploy, or Redeploy on the host).")


def _stop_this_bot() -> None:
    app = _app
    if app is None:
        return
    try:
        app.stop_running()
    except RuntimeError:
        logger.warning("Could not stop %s alone: it had not finished starting.", _bot_id)
