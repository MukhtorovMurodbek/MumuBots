# What a restart would otherwise lose: conversations (saved in the bot's schema) and work in flight (waited for, then
# announced). At the end, the soft stop behind ManagerBot's /shutdown and /restart.
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import db

logger = logging.getLogger(__name__)

ENABLED = os.environ.get("DEPLOY_SAFETY", "on").lower() not in ("off", "0", "false", "no")

# Saved state older than this is not loaded at startup, and is deleted when noticed.
STATE_TTL_HOURS = int(os.environ.get("DEPLOY_STATE_TTL_HOURS", "12"))

# How often in-memory state is written out besides at shutdown.
PERSIST_SECONDS = float(os.environ.get("DEPLOY_PERSIST_SECONDS", "180"))

_app = None
_draining = False
_drain_started: float | None = None
_bot_id: str | None = None


STATE_TABLE = "runtime_state"

# ---- State that outlives the process ----
# JSONB, not pickle: readable with SQL, and it cannot execute anything.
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


# `value` if it survives a JSON round trip unchanged, else None. Nothing in this family keeps a tuple in user_data that
# has to survive a restart, so refusing them is safer than converting them.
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

    stored = [(kind, key, Jsonb(value)) for kind, key, value in rows]
    with db.pooled() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                f"""
                INSERT INTO {STATE_TABLE} (kind, key, value, updated_at)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (kind, key) DO UPDATE
                SET value = excluded.value, updated_at = excluded.updated_at
                """,
                stored,
            )
        conn.commit()


def _delete_state(rows: list[tuple[str, str]]) -> None:
    stored = list(rows)
    if not stored:
        return
    with db.pooled() as conn:
        with conn.cursor() as cur:
            cur.executemany(f"DELETE FROM {STATE_TABLE} WHERE kind = %s AND key = %s", stored)
        conn.commit()


# Everything of one kind that is still young enough to mean something, deleting the rest on the way past.
def _read_state(kind: str) -> list[tuple[str, dict]]:
    with db.pooled() as conn:
        conn.execute(
            f"DELETE FROM {STATE_TABLE} WHERE updated_at < now() - make_interval(hours => %s)",
            (STATE_TTL_HOURS,),
        )
        cur = conn.execute(f"SELECT key, value FROM {STATE_TABLE} WHERE kind = %s", (kind,))
        rows = cur.fetchall()
        conn.commit()
    return rows


def forget_user(user_id: int) -> int:
    who = int(user_id)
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
class PostgresPersistence(BasePersistence):
    def __init__(self):
        super().__init__(
            store_data=PersistenceInput(
                bot_data=False, chat_data=False, user_data=True, callback_data=False
            ),
            # python-telegram-bot's own timer does not write anything.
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
                    # Rebuilt with the same arity it was stored with.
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
            # Nothing that was in this pass is known to be saved, so it is all still to do.
            self._dirty_users |= dirty - self._dropped_users
            self._dropped_users |= dropped - self._dirty_users


# ---- Work that is in flight when the platform says stop ----
# python-telegram-bot already waits for running handlers before it shuts down, so short work finishes on its own.
_in_flight: dict[int, tuple[int, str]] = {}
# When each stretch began, so a soft stop that finds one can say how long it has run.
_in_flight_since: dict[int, float] = {}
_next_ticket = 0


# True once a stop signal has arrived.
def is_draining() -> bool:
    return _draining


# Mark a stretch of slow work, so a redeploy in the middle of it ends with an explanation rather than with silence.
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


# One message each, to everyone who was mid-something.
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


# True when nothing slow should be *started*.
def is_paused() -> bool:
    return _draining or _closing


# ---- A deploy is not a crash ----
def in_flight() -> "list[tuple[int, str]]":
    return list(_in_flight.values())


# ---- Wiring ----
def persistence():
    if not ENABLED:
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


# For ConversationHandler(persistent=..., name=...).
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
    # Stop taking updates first, before waiting for the work in flight.
    try:
        if app.updater is not None and app.updater.running:
            await app.updater.stop()
    except Exception:
        logger.debug("Could not stop polling ahead of the drain", exc_info=True)
    # Off the event loop: this is a database write, and the signal handler that led here runs *in* the loop.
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
        # A stop signal that arrived before run_polling() had finished starting.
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
def polling_kwargs(**extra) -> dict:
    if ENABLED and can_handle_signals():
        extra["stop_signals"] = ()
    return extra


# Collect what changed and write it out.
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


# Register as (part of) each bot's post_init, before it starts polling.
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

    # Without a handler here SIGTERM would go unheard: polling_kwargs() turns the library's own off.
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


# Register as the *first* thing in each bot's post_stop.
async def on_stop(application) -> None:
    if application.persistence is not None:
        try:
            await application.update_persistence()
            await application.persistence.flush()
            logger.info("In-progress state saved -- the next start picks it up.")
        except Exception:
            logger.warning("Could not save in-progress state on the way out.", exc_info=True)


# ---- Soft stop ----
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


# Why this bot counts as in use right now, as short phrases about how many and how long ago, never who.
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


# (bot, command, seconds running) for family commands still running on these bots.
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


# Stop this whole process if nobody is using any of them; otherwise say why not. exit_code 0: stay down.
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


# Stop only this bot, if nobody is using it; the other bots of its process carry on.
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
