# `lifecycle.py`

[↑ shared](README.md) · [code](lifecycle.py)

## 2. State that outlives the process

One table in the bot's own schema (search_path is already pointed there by
db.py, so this needs no qualification and cannot collide with a sibling's).

JSONB rather than pickle, on purpose. It is readable from ManagerBot's /sql,
it can be pruned by age with plain SQL, and it cannot execute anything on
the way back in. The price is that values which are not JSON -- notably
whole telegram.Message objects -- are dropped instead of stored; every
caller in this family already treats those as in-memory-only, and the one
place that keeps one (AnonBot's held message) has said "expired" when it is
missing since the day it was written.

_At `STATE_PURPOSE = "lifecycle.state"`:_

What the table's rows are sealed under (shared/security/vault.py).

_At `def _pseudo_key(kind: str, key: str) -> str:`:_

```text
Sealed since 2.1.2CHL. user_data holds a person's language, a half-built
pack's name, an AnonBot inbox token; a conversation's key says who is in
which chat. So a row keeps neither in the clear:
  key    the same shape as before, each id replaced by its pseudonym, so the
         primary key still finds a person's row and /deletemydata can still
         delete it (forget_user);
  value  {"sealed": <base64>}, which opens to {"key": <the original key>,
         "data": <the original value>}.
Reading opens every row and hands back the original key and value, so
nothing above this block ever sees a pseudonym. A row that does not open,
or whose sealed key is not the one it sits under, is skipped with a warning
(the table and the kind, never a key or a value).
```

### `_pseudo_key()`

The key a row is stored under. ValueError when `key` is not one this
table knows how to hide (a part that is not a number, a part that already
is a pseudonym, a kind not stored here) -- never a plain key by default.

### `_seal_state()`

(the key to store, the value to store) for one row.

### `unseal_state()`

(the original key, the original value) of a stored row. VaultError when
the row is not sealed, does not open, or has been moved to another key.

- `except ValueError:` — it opened, but is not the JSON that was sealed

### `_json_safe()`

`value` if it survives a JSON round trip unchanged, else None.

Tuples are the one thing deliberately \*not\* accommodated: JSON has no
tuple, so one would come back as a list and quietly change type under
code that unpacked it. Nothing in this family keeps a tuple in user_data
that has to survive a restart, so refusing them is safer than converting
them.

### `_delete_state()`

- `continue` — never saved under a key that could be hidden, so there is nothing to delete

### `_read_state()`

Everything of one kind that is still young enough to mean something,
deleting the rest on the way past -- the only pruning this table needs,
and it happens once per process start. (key, value) as they were saved,
the ids real again; a row that does not open is skipped.

### `PostgresPersistence`

user_data and conversation states, in the bot's own Postgres schema.

Written at shutdown (python-telegram-bot calls flush() there) and every
PERSIST_SECONDS in between, not on every update: the point is to survive
a restart, and a restart gives ample warning. Conversation states are the
exception -- they are single small rows, they change rarely, and being
one state behind is the difference between picking a conversation up and
dropping it, so those are written as they happen.

#### `PostgresPersistence.__init__()`

- At `update_interval=max(PERSIST_SECONDS * 10, 600),`:
  python-telegram-bot's own timer only \*collects\* changes (it
  calls update_user_data and stops there); the writing is driven
  from install()'s job below, so PTB's pass is pushed far out
  rather than doing the same deep copies twice a period.

- At `async def get_user_data(self) -> dict[int, dict]:`:
  ---- loading, once, at startup ----

#### `PostgresPersistence.get_conversations()`

- At `conv_key = tuple(int(part) for part in pair.split(":"))`:
  Rebuilt with the same arity it was stored with: a
  ConversationHandler's key is (chat, user) by default but
  (user,) with per_chat=False, and handing back the wrong
  shape would silently match nothing.

- At `async def update_user_data(self, user_id: int, data: dict) -> None:`:
  ---- collecting changes ----
- At `async def flush(self) -> None:`:
  ---- writing them out ----

#### `PostgresPersistence.flush()`

- At `deletes.append(("user", str(user_id)))`:
  Their state emptied out -- a /cancel, a /done, or nothing
  worth keeping in the first place. Without this the row
  would be restored as an empty dict forever.
- At `self._dirty_users |= dirty - self._dropped_users`:
  Nothing that was in this pass is known to be saved, so it is all
  still to do: kept for the next pass rather than forgotten until
  the person next does something. Anyone who changed, or was
  dropped, while the write was failing is as they now are, not as
  they were.

## 3. Work that is in flight when the platform says stop

python-telegram-bot already waits for running handlers before it shuts down,
so short work finishes on its own. The problem is the long kind: a video
encode or a download can outlast whatever grace period the platform allows
before SIGKILL, and the user is left watching a "converting..." that will
never change.

There is no way to make that work survive. There is a way to make sure the
user hears about it, which is all busy() does: it keeps a note of who is
waiting on what, and the stop handler answers all of them at once.

_At `_in_flight: dict[int, tuple[int, str]] = {}`:_

chat id -> the message to send there if this work does not survive. The
message rather than a label, because this file is byte-identical in five
bots and four of them are trilingual: the caller has the user's language in
hand and this file has no business importing i18n to go and find it.

_At `_in_flight_since: dict[int, float] = {}`:_

When each stretch began, so a soft stop that finds one can say how long it has run.

### `is_draining()`

True once a stop signal has arrived. Check it before starting
anything slow -- see the guard in each bot's media handlers.

### `busy()`

Mark a stretch of slow work, so a redeploy in the middle of it ends
with an explanation rather than with silence.

```text
async with lifecycle.busy(chat_id, i18n.t(lang, "restarting_send_again")):
    ...
```

`if_interrupted` is the finished, translated message to send if a stop
signal arrives while this is running -- and nothing at all otherwise.

### `_tell_the_interrupted()`

One message each, to everyone who was mid-something. Best-effort and
strictly time-boxed: this runs inside the platform's shutdown grace
period, and holding that up to retry a send helps nobody.

## 4. A deploy is not a crash

ManagerBot calls a bot down when its heartbeat goes stale, which is exactly
what a redeploy does to it. Leaving a note in the shared settings table
lets the watchdog tell "this was on purpose" from "something is wrong"
-- see ManagerBot's watchdog.

### `in_flight()`

Who is mid-something right now, as (chat_id, the message they would
get if it were interrupted) -- one entry per stretch of slow work. The
same registry the shutdown path reads; the data-key recheck waits for it
to empty before it restarts the bot.

## Wiring

### `persistence()`

Pass to ApplicationBuilder().persistence(). None when deploy safety is
off, in which case every ConversationHandler must also drop
persistent=True -- which is what persistent() below is for.

### `persistent()`

For ConversationHandler(persistent=..., name=...). Adding a persistent
handler to an Application that has no persistence is an error, so the two
have to agree.

### `_drain_and_stop()`

- At `if _bot_id:`:
  Off the event loop: this is a database write, and the signal handler
  that led here runs \*in\* the loop -- blocking it would hold up the
  very shutdown it is announcing.
- At `logger.info("Stopped before startup finished; exiting.")`:
  A stop signal that arrived before run_polling() had finished
  starting. Nothing is serving anyone yet, so there is nothing to
  drain gracefully -- just go.

### `polling_kwargs()`

Wrap each bot's run_polling() arguments.

Where the stop signals can be taken here, they are, because
python-telegram-bot's own handler goes straight to shutdown and there is
no way to get a word in before it -- and the word is the whole point:
an update interrupted the work, send it again. Where they cannot (Windows has
no loop.add_signal_handler), the key is simply left out and PTB's own
default handling stands.

### `_persist_job()`

Collect what changed and write it out. Both halves are needed: PTB's
update_persistence() is what copies live user_data into the persistence
object, and flush() is what puts it in Postgres.

### `install()`

One line in each bot's main(), next to family_link.attach().

Everything it wires is best-effort: a bot whose database is unreachable
keeps running exactly as it did before any of this existed. `admin_ids`
are the operator's accounts, whose own messages do not count as somebody using the bot
when a soft stop asks.

### `on_start()`

Register as (part of) each bot's post_init, before it starts polling:
it takes the stop signals so a redeploy can say goodbye properly.

### `on_stop()`

Register as the \*first\* thing in each bot's post_stop -- before
flush_on_shutdown(), which closes the connection pool these writes go
through.

python-telegram-bot flushes persistence itself a moment later, during
shutdown(). Doing it here as well is what makes the ordering explicit
instead of load-bearing: by the time the pool closes, the state is
already written.

_At `QUIET_MINUTES = float(os.environ.get("SOFTSTOP_QUIET_MINUTES", "5"))`:_

```text
--- Soft stop -------------------------------------------------------------------------------------
The only way a service is meant to go down: ManagerBot's /shutdown (exit 0, it stays down) or
/restart (exit 1, the host starts it again). It first closes the door -- every bot in the process
declines new slow work, with no await in between -- then looks for anybody using any of them, and
reopens and refuses if it finds one. "In use", for one bot (usage_here):
  - slow work in progress: a busy() stretch (StickerBot, DownloaderBot) or a registered work source
    (ConvertBot's conversions, queued or running);
  - updates received and not yet handled;
  - somebody other than the admins sent it anything -- a message, a button, a payment -- in the
    last QUIET_MINUTES;
  - somebody other than the admins is part-way through a conversation (a pack being built, a reply
    being written) and took a step in the last CONVERSATION_MINUTES;
and, for the process, a bus command still running on any of its bots (a broadcast, a gift, a dump).
A stop signal from the host (a deploy, Railway's Restart/Remove) cannot be refused; it waits up to
SIGTERM_WAIT_SECONDS for work in progress instead, inside the host's draining window.
```

### `add_work_source()`

`count()` -> how many pieces of slow work of this kind are queued or running now.

### `_wait_for_work()`

Until nothing slow is in progress here, or `limit` seconds.

### `_conversation_users()`

The keys of every open conversation of every ConversationHandler in the app.

### `usage_here()`

Why this bot counts as in use right now, as short phrases about how many and how long ago, never who; empty when it does not.

### `_peers()`

The lifecycle of every bot still running in this process (each bot has its own copy of this module); a bot stopped on its own is no longer one of them.

### `_running_bus_commands()`

(bot, command, seconds running) for family commands still running on these bots, apart from stops and restarts (the one asking among them).

### `soft_stop()`

Stop this whole process -- every bot in it -- if nobody is using any of them; otherwise say why not. exit_code 0: stay down; 1: the host restarts it.

### `soft_stop_bot()`

Stop only this bot, if nobody is using it; the other bots of its process carry on. It comes back when the process next starts.
