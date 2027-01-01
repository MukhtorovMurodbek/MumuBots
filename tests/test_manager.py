# ManagerBot.
import asyncio
import base64
import json
import os
import shutil
import subprocess
import time
import types
import zipfile
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from telegram import InlineKeyboardMarkup
from telegram.error import TimedOut
from telegram.ext import ApplicationHandlerStop

from conftest import DATABASE_URL, connect, load


# ── an alert when Telegram cannot be reached ──

def test_an_alert_goes_again_only_when_it_never_left(monkeypatch):
    manager = load("manager", "bot")
    monkeypatch.setattr(manager, "ADMIN_IDS", [1, 2])
    monkeypatch.setattr(manager, "ALERT_RETRY_WAITS", (0, 0, 0))
    sent, failures = [], {}

    async def send_message(chat_id, text, **_):
        if failures.get(chat_id):
            raise TimedOut() from failures[chat_id].pop()
        sent.append((chat_id, text))
    context = SimpleNamespace(bot=SimpleNamespace(send_message=send_message))

    failures[1] = [httpx.ConnectTimeout("")]
    assert asyncio.run(manager.notify_owner(context, "report"))
    assert sent == [(2, "report"), (1, "report\n\n<i>Sent after the 2nd try.</i>")]
    sent.clear()
    failures[1] = [httpx.ReadTimeout("")]  # it may have arrived: never sent twice
    assert asyncio.run(manager.notify_owner(context, "report")) and sent == [(2, "report")]
    sent.clear()
    failures.update({1: [httpx.ConnectError("")] * 9, 2: [httpx.ConnectError("")] * 9})
    assert not asyncio.run(manager.notify_owner(context, "report")) and len(failures[1]) == 5


# ── the contact bot ──

contact = load("manager", "contact")
i18n = load("manager", "i18n")


class Bot:
    def __init__(self, fail_for=()):
        self.copies = []
        self.fail_for = set(fail_for)

    async def copy_message(self, chat_id, from_chat_id, message_id, reply_markup=None):
        if chat_id in self.fail_for:
            raise RuntimeError("chat not found")
        self.copies.append((chat_id, from_chat_id, message_id, reply_markup))


class Message:
    def __init__(self, text="hello", message_id=5, chat_id=7, reply_to=None, reaction_ok=True):
        self.text = text
        self.message_id = message_id
        self.chat_id = chat_id
        self.reply_to_message = reply_to
        self.replies = []
        self.reactions = []
        self.reaction_ok = reaction_ok

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)

    async def set_reaction(self, reaction):
        if not self.reaction_ok:
            raise RuntimeError("reactions are off here")
        self.reactions.append(reaction)


def stranger(language="en", **kwargs):
    return SimpleNamespace(id=7, first_name="Ali", last_name=None, username="ali", language_code=language, **kwargs)


def update_for(message, user=None, chat_type="private"):
    return SimpleNamespace(callback_query=None, message=message, effective_user=user or stranger(),
                           effective_chat=SimpleNamespace(id=7, type=chat_type))


@pytest.fixture
def fresh_limits():
    contact._recent.clear()
    contact._told_too_fast.clear()


@pytest.mark.usefixtures("fresh_limits")
def test_a_message_reaches_every_operator_with_its_sender_button():
    bot, message = Bot(), Message()
    asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1, 2}, "@a"))
    assert [copy[0] for copy in bot.copies] == [1, 2]
    button = bot.copies[0][3].inline_keyboard[0][0]
    assert button.callback_data == "ct:7" and "Ali" in button.text and "@ali" in button.text
    assert message.reactions and not message.replies


@pytest.mark.usefixtures("fresh_limits")
def test_a_reaction_that_cannot_be_set_becomes_a_short_text():
    bot, message = Bot(), Message(reaction_ok=False)
    asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1}, "@a"))
    assert message.replies == [i18n.t("en", "contact_delivered")]


@pytest.mark.usefixtures("fresh_limits")
def test_nothing_delivered_is_said():
    bot, message = Bot(fail_for={1}), Message()
    asyncio.run(contact.from_stranger(update_for(message, stranger("ru")), SimpleNamespace(bot=bot), {1}, "@a"))
    assert message.replies == [i18n.t("ru", "contact_not_delivered")]


@pytest.mark.usefixtures("fresh_limits")
def test_a_pin_by_the_bot_itself_is_not_passed_on():
    bot, message = Bot(fail_for={1}), Message(text=None)
    message.pinned_message = Message()
    me = SimpleNamespace(id=99, first_name="Manager", last_name=None, username="some_manager_bot",
                         language_code=None, is_bot=True)
    asyncio.run(contact.from_stranger(update_for(message, me), SimpleNamespace(bot=bot), {1}, "@a"))
    asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1}, "@a"))
    assert not bot.copies and not message.replies


@pytest.mark.usefixtures("fresh_limits")
@pytest.mark.parametrize("text, key", [("/start", "contact_welcome"), ("/help", "contact_welcome"),
                                       ("/sql select 1", "contact_welcome"), ("/privacy", "contact_privacy")])
def test_commands_are_answered_and_never_passed_on(text, key):
    bot, message = Bot(), Message(text=text)
    asyncio.run(contact.from_stranger(update_for(message, stranger("uz")), SimpleNamespace(bot=bot), {1}, "@a"))
    assert not bot.copies
    assert message.replies[0].startswith(i18n.t("uz", key, bots="@a")[:20])


@pytest.mark.usefixtures("fresh_limits")
def test_groups_and_edits_are_ignored():
    bot = Bot()
    message = Message()
    asyncio.run(contact.from_stranger(update_for(message, chat_type="group"), SimpleNamespace(bot=bot), {1}, "@a"))
    asyncio.run(contact.from_stranger(update_for(None), SimpleNamespace(bot=bot), {1}, "@a"))
    assert not bot.copies and not message.replies


@pytest.mark.usefixtures("fresh_limits")
def test_a_flood_is_cut_and_said_once():
    bot = Bot()
    messages = [Message(message_id=n) for n in range(contact.PER_MINUTE + 3)]
    for message in messages:
        asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1}, "@a"))
    assert len(bot.copies) == contact.PER_MINUTE
    told = [m for m in messages if m.replies]
    assert len(told) == 1 and told[0].replies == [i18n.t("en", "contact_too_fast")]


@pytest.mark.usefixtures("fresh_limits")
def test_the_limit_lets_go_after_a_minute_and_an_hour():
    for n in range(contact.PER_MINUTE):
        assert contact.allowed(9, now=1000.0 + n)
    assert not contact.allowed(9, now=1010.0)
    assert contact.allowed(9, now=1070.0)
    for n in range(contact.PER_HOUR):
        contact.allowed(10, now=2000.0 + n * 61)
    assert not contact.allowed(10, now=2000.0 + contact.PER_HOUR * 61)
    assert contact.allowed(10, now=2000.0 + 3600 + 61 * 2)


def copied(user_id=7):
    return SimpleNamespace(reply_markup=contact.sender_keyboard(stranger()) if user_id == 7 else
                           InlineKeyboardMarkup([]))


@pytest.mark.usefixtures("fresh_limits")
def test_an_operator_reply_goes_back_to_the_sender_and_stops():
    bot = Bot()
    reply = Message(text="thanks", message_id=50, chat_id=1, reply_to=copied())
    update = SimpleNamespace(message=reply)
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(contact.operator_reply(update, SimpleNamespace(bot=bot)))
    assert bot.copies == [(7, 1, 50, None)]


@pytest.mark.usefixtures("fresh_limits")
def test_replies_to_anything_else_and_commands_go_on():
    bot = Bot()
    for message in (Message(text="hm", chat_id=1, reply_to=copied(0)),
                    Message(text="/status", chat_id=1, reply_to=copied())):
        assert asyncio.run(contact.operator_reply(SimpleNamespace(message=message), SimpleNamespace(bot=bot))) is None
    assert not bot.copies


@pytest.mark.usefixtures("fresh_limits")
def test_the_texts_exist_in_every_language_and_fit_telegram():
    for lang in i18n.SUPPORTED_LANGUAGES:
        assert set(i18n.STRINGS[lang]) == set(i18n.STRINGS["en"])
        assert len(i18n.t(lang, "short_description")) <= 120
        assert len(i18n.t(lang, "description", bots="@some_sticker_bot, @some_convert_bot, "
                                                     "@some_download_bot, @some_anon_bot")) <= 512
    assert i18n.language_of(SimpleNamespace(language_code="ru-RU")) == "ru"
    assert i18n.language_of(SimpleNamespace(language_code=None)) == "en"


# ── /shutdown and /restart ──

manager = load("manager", "bot")

PUBLIC_HOST, MANAGER_HOST = "public-1", "manager-1"


class Message_stop:
    def __init__(self):
        self.sent = []
        self.markups = []
        self.text = ""

    async def reply_text(self, text, **kwargs):
        self.sent.append(text)
        self.markups.append(kwargs.get("reply_markup"))


def beat(bot_id, host, seconds_ago=5, version="2.1.6"):
    return {"bot_id": bot_id, "host": host, "seconds_ago": seconds_ago, "version": version,
            "commands": None, "started_at": datetime.now(timezone.utc)}


class FakeDb:
    def __init__(self, beats, notes=None, known=None):
        self.beats = {row["bot_id"]: row for row in beats}
        self.notes = dict(notes or {})
        self.known = dict(known or {})
        self.queued = []
        self.known_set = []

    def all_heartbeats(self):
        return list(self.beats.values())

    def heartbeat_of(self, bot_id):
        return self.beats.get(bot_id)

    def queue_command(self, bot_id, command, args, user_id, chat_id):
        self.queued.append((bot_id, command, args))
        return len(self.queued)

    def get_setting(self, key):
        return self.notes.get(key)

    def set_setting(self, key, value):
        self.notes[key] = value

    def get_known_state(self):
        return dict(self.known)

    def set_known_state(self, bot_id, up):
        self.known_set.append((bot_id, up))

    def expire_stale_commands(self, seconds):
        return 0


@pytest.fixture()
def fakes(monkeypatch):
    told = []

    async def guard(update, context):
        return True

    async def notify_owner(context, text, **kwargs):
        told.append(text)

    async def alerts_on():
        return True
    monkeypatch.setattr(manager, "guard", guard)
    monkeypatch.setattr(manager, "notify_owner", notify_owner)
    monkeypatch.setattr(manager, "_alerts_on", alerts_on)

    async def edit_in_place(message, bot, text, **kwargs):
        message.sent.append(text)
    monkeypatch.setattr(manager, "edit_in_place", edit_in_place)
    manager._SERVICE_ASKS.clear()
    return told


def ask(command, args, db, monkeypatch, message=None):
    monkeypatch.setattr(manager, "db", db)
    message = message or Message_stop()
    update = types.SimpleNamespace(message=message, effective_message=message,
                                   effective_user=types.SimpleNamespace(id=1),
                                   effective_chat=types.SimpleNamespace(id=1))
    asyncio.run(command(update, types.SimpleNamespace(args=list(args), bot=None)))
    return message.sent


def buttons(message):
    markup = message.markups[-1]
    return {button.text: button.callback_data for row in markup.inline_keyboard for button in row}


def tap(data, db, monkeypatch, message):
    monkeypatch.setattr(manager, "db", db)

    async def answer(*args, **kwargs):
        return None
    query = types.SimpleNamespace(data=data, message=message, answer=answer)
    update = types.SimpleNamespace(callback_query=query, message=None, effective_message=message,
                                   effective_user=types.SimpleNamespace(id=1),
                                   effective_chat=types.SimpleNamespace(id=1))
    asyncio.run(manager.service_button(update, types.SimpleNamespace(args=[], bot=None)))
    return message.sent


def a_service(**changes):
    rows = [beat(name, PUBLIC_HOST) for name in ("stickerbot", "convertbot", "downloaderbot", "anonbot")]
    rows.append(beat("managerbot", MANAGER_HOST))
    for row in rows:
        row.update(changes.get(row["bot_id"], {}))
    return rows


def test_shutdown_asks_before_it_queues_anything(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.shutdown_command, ["anon"], db, monkeypatch, message)
    assert db.queued == []
    assert "shares one service" in message.sent[0] and "StickerBot" in message.sent[0]
    assert set(buttons(message)) == {"Stop only AnonBot", "Stop all 4", "Cancel"}


def test_stop_all_queues_one_service_stop_with_its_time(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.shutdown_command, ["anon"], db, monkeypatch, message)
    tap(buttons(message)["Stop all 4"], db, monkeypatch, message)
    assert len(db.queued) == 1
    bot_id, command, args = db.queued[0]
    assert (bot_id, command) == ("anonbot", "softstop") and abs(float(args) - time.time()) < 5


def test_stop_only_one_bot(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.shutdown_command, ["anon"], db, monkeypatch, message)
    tap(buttons(message)["Stop only AnonBot"], db, monkeypatch, message)
    assert [(b, c) for b, c, _ in db.queued] == [("anonbot", "softstopbot")]


def test_cancel_and_a_second_tap_queue_nothing(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.shutdown_command, ["anon"], db, monkeypatch, message)
    choices = buttons(message)
    tap(choices["Cancel"], db, monkeypatch, message)
    tap(choices["Stop all 4"], db, monkeypatch, message)
    assert db.queued == [] and "Cancelled" in message.sent[-2] and "expired" in message.sent[-1]


def test_an_old_question_has_expired(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.shutdown_command, ["anon"], db, monkeypatch, message)
    for entry in manager._SERVICE_ASKS.values():
        entry["at"] -= manager.SERVICE_ASK_SECONDS + 1
    tap(buttons(message)["Stop all 4"], db, monkeypatch, message)
    assert db.queued == [] and "expired" in message.sent[-1]


def test_a_bot_alone_in_its_service_has_no_only_button(fakes, monkeypatch):
    rows = [beat("convertbot", "convert-1"), beat("managerbot", MANAGER_HOST)]
    db, message = FakeDb(rows), Message_stop()
    ask(manager.shutdown_command, ["convert"], db, monkeypatch, message)
    assert set(buttons(message)) == {"Stop ConvertBot", "Cancel"}


def test_shutdown_of_a_bot_that_is_down_asks_nothing(fakes, monkeypatch):
    db = FakeDb(a_service(convertbot={"seconds_ago": 999}))
    sent = ask(manager.shutdown_command, ["convert"], db, monkeypatch)
    assert db.queued == [] and "not running" in sent[0]


def test_shutdown_never_stops_the_managers_own_service(fakes, monkeypatch):
    db = FakeDb(a_service(convertbot={"host": MANAGER_HOST}))
    sent = ask(manager.shutdown_command, ["convert"], db, monkeypatch)
    assert db.queued == [] and "take ManagerBot down too" in sent[0]


def test_shutdown_of_the_manager_itself_is_refused(fakes, monkeypatch):
    db = FakeDb(a_service())
    sent = ask(manager.shutdown_command, ["managerbot"], db, monkeypatch)
    assert db.queued == [] and "ManagerBot itself" in sent[0]


def test_shutdown_needs_one_bot(fakes, monkeypatch):
    db = FakeDb(a_service())
    sent = ask(manager.shutdown_command, [], db, monkeypatch)
    assert db.queued == [] and sent[0].startswith("Usage")
    sent = ask(manager.shutdown_command, ["all"], db, monkeypatch)
    assert db.queued == []


def test_a_bot_too_old_for_it_is_told_so(fakes, monkeypatch):
    db, message = FakeDb(a_service(convertbot={"version": "2.1.5"})), Message_stop()
    ask(manager.shutdown_command, ["convert"], db, monkeypatch, message)
    tap(buttons(message)["Stop all 4"], db, monkeypatch, message)
    assert db.queued == []


def test_restart_force_restarts_that_bot_alone_and_keeps_force(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.restart_command, ["sticker", "force"], db, monkeypatch, message)
    assert db.queued == [] and "at once" in message.sent[0] and "alone" in message.sent[0]
    tap(buttons(message)["Restart StickerBot now"], db, monkeypatch, message)
    bot_id, command, args = db.queued[0]
    words = args.split()
    assert (bot_id, command) == ("stickerbot", "restart") and words[0] == "force"
    assert abs(float(words[1]) - time.time()) < 5


def test_restart_without_force(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.restart_command, ["sticker"], db, monkeypatch, message)
    tap(buttons(message)["Restart all 4"], db, monkeypatch, message)
    assert db.queued[0][2].split()[0] != "force"


def test_watchdog_reports_a_soft_stop_once_as_stopped(fakes, monkeypatch):
    stamp = datetime.now(timezone.utc).isoformat()
    db = FakeDb(a_service(stickerbot={"seconds_ago": 999}),
                notes={"stopped:stickerbot": stamp},
                known={"stickerbot": True, "convertbot": True, "downloaderbot": True, "anonbot": True})
    monkeypatch.setattr(manager, "db", db)
    asyncio.run(manager.watchdog(types.SimpleNamespace()))
    assert db.known_set == [("stickerbot", False)]
    assert len(fakes) == 1 and "stopped as asked" in fakes[0] and "gone down" not in fakes[0]


def test_watchdog_still_reports_a_bot_that_died(fakes, monkeypatch):
    db = FakeDb(a_service(stickerbot={"seconds_ago": 999}),
                known={"stickerbot": True, "convertbot": True, "downloaderbot": True, "anonbot": True})
    monkeypatch.setattr(manager, "db", db)
    asyncio.run(manager.watchdog(types.SimpleNamespace()))
    assert len(fakes) == 1 and "gone down" in fakes[0]


def test_shutdown_is_in_the_menu_and_help():
    menus = [value for value in vars(manager).values()
             if isinstance(value, list) and value and all(hasattr(c, "command") for c in value)]
    assert any(c.command == "shutdown" for menu in menus for c in menu)
    assert "/shutdown" in manager.HELP


def test_restart_without_force_names_everyone(fakes, monkeypatch):
    db, message = FakeDb(a_service()), Message_stop()
    ask(manager.restart_command, ["sticker"], db, monkeypatch, message)
    assert "AnonBot" in message.sent[0] and "once nobody is using it" in message.sent[0]


# ── the offline key ──

RAGE = shutil.which("rage")
needs_rage = pytest.mark.skipif(RAGE is None, reason="rage (or age) is not installed")


@pytest.fixture()
def ok():
    return load("manager", "offline_key")


@pytest.mark.parametrize("size", [0, 1, 1000, 64 * 1024 - 1, 64 * 1024, 64 * 1024 + 1, 3 * 64 * 1024, 200_000])
def test_round_trip(ok, size):
    identity, public = ok.new_identity()
    data = os.urandom(size)
    blob = ok.encrypt(data, public)
    assert ok.is_encrypted(blob)
    assert ok.decrypt(blob, identity) == data


def test_keys_look_like_ages_and_belong_together(ok):
    identity, public = ok.new_identity()
    assert identity.startswith("AGE-SECRET-KEY-1") and len(identity) == 74
    assert public.startswith("age1") and len(public) == 62
    assert ok.recipient_of(identity) == public
    assert ok.recipient_of(f"# created: today\n# public key: {public}\n{identity}\n") == public


def test_wrong_key_altered_file_and_typos_are_refused(ok):
    identity, public = ok.new_identity()
    other, _ = ok.new_identity()
    blob = ok.encrypt(b"hello", public)
    with pytest.raises(ok.OfflineKeyError):
        ok.decrypt(blob, other)
    for position in (len(blob) - 1, len(blob) - 20, blob.index(b"---") + 6):
        broken = bytearray(blob)
        broken[position] ^= 1
        with pytest.raises(ok.OfflineKeyError):
            ok.decrypt(bytes(broken), identity)
    with pytest.raises(ok.OfflineKeyError):
        ok.decrypt(blob[:-1], identity)
    typo = public[:10] + ("q" if public[10] != "q" else "p") + public[11:]
    with pytest.raises(ok.OfflineKeyError):
        ok.parse_recipient(typo)


def test_the_setting_refuses_a_private_key(ok, monkeypatch):
    identity, public = ok.new_identity()
    monkeypatch.setenv(ok.RECIPIENT_VARIABLE, public)
    assert ok.recipient() == public
    monkeypatch.setenv(ok.RECIPIENT_VARIABLE, identity)
    with pytest.raises(ok.OfflineKeyError, match="PRIVATE"):
        ok.recipient()
    monkeypatch.delenv(ok.RECIPIENT_VARIABLE)
    assert ok.recipient() is None
    with pytest.raises(ok.OfflineKeyError):
        ok.encrypt(b"x")


@needs_rage
@pytest.mark.parametrize("size", [0, 5, 64 * 1024, 150_000])
def test_rage_opens_what_we_write(ok, tmp_path, size):
    identity, public = ok.new_identity()
    key_file = tmp_path / "key.txt"
    key_file.write_text(identity + "\n")
    data = os.urandom(size)
    (tmp_path / "copy.age").write_bytes(ok.encrypt(data, public))
    out = subprocess.run([RAGE, "-d", "-i", str(key_file), str(tmp_path / "copy.age")],
                         capture_output=True, check=True).stdout
    assert out == data


@needs_rage
@pytest.mark.parametrize("size", [0, 5, 64 * 1024, 150_000])
def test_we_open_what_rage_writes(ok, tmp_path, size):
    keygen = shutil.which("rage-keygen") or shutil.which("age-keygen")
    key_text = subprocess.run([keygen], capture_output=True, text=True, check=True).stdout
    public = ok.recipient_of(key_text)
    assert public in key_text, "the public key for rage's private key is the one rage printed"
    data = os.urandom(size)
    (tmp_path / "plain").write_bytes(data)
    blob = subprocess.run([RAGE, "-e", "-r", public, str(tmp_path / "plain")],
                          capture_output=True, check=True).stdout
    assert ok.decrypt(blob, key_text) == data


# ── reserve copies and restoring one ──

STICKER = "sticker"
MANAGER = "manager"


@pytest.fixture(scope="module")
def family():
    load(STICKER, "db").init_db()
    load(MANAGER, "db").init_db()
    link = load(STICKER, "family_link")
    link.init_family_schema()
    return link


@pytest.fixture
def offline(monkeypatch):
    identity, public = load(MANAGER, "offline_key").new_identity()
    monkeypatch.setenv("BACKUP_PUBLIC_KEY", public)
    return identity


@pytest.fixture
def volume(tmp_path, monkeypatch, offline):
    for folder in (STICKER, MANAGER):
        monkeypatch.setattr(load(folder, "reserve"), "RESERVE_DIR", str(tmp_path))
    return tmp_path


def _person(user_id: int, when: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO sticker_bot.user_settings (user_id) VALUES (%s) ON CONFLICT DO NOTHING", (user_id,))
        conn.execute("INSERT INTO sticker_bot.activity_events (user_id, occurred_at) VALUES (%s, %s)", (user_id, when))


def _rows(table: str, user_id: int) -> int:
    with connect() as conn:
        return conn.execute(f"SELECT count(*) FROM sticker_bot.{table} WHERE user_id = %s", (user_id,)).fetchone()[0]


def _erase(user_id: int) -> None:
    load(STICKER, "db").erase_user(user_id)
    assert load(STICKER, "reserve").note_erasure(user_id)


def _emergency() -> None:
    with connect() as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables WHERE schemaname IN ('sticker_bot', 'manager_bot', 'family')"
        ).fetchall()
        conn.execute("TRUNCATE " + ", ".join(f'"{s}"."{t}"' for s, t in tables))


def test_an_erasure_is_noted_for_the_offline_key_in_the_table_and_the_journal(family, volume, offline):
    reserve = load(STICKER, "reserve")
    offline_key = load(STICKER, "offline_key")
    assert reserve.note_erasure(7001)
    with connect() as conn:
        bot, schema, sealed = conn.execute(
            "SELECT bot, db_schema, sealed_user FROM family.erasures ORDER BY id DESC LIMIT 1").fetchone()
    assert (bot, schema) == (STICKER, "sticker_bot")
    assert b"7001" not in bytes(sealed)
    assert offline_key.decrypt(bytes(sealed), offline) == b"7001"
    line = json.loads((volume / "erasures.jsonl").read_text().splitlines()[-1])
    assert line["bot"] == STICKER and "7001" not in json.dumps(line)
    assert offline_key.decrypt(base64.b64decode(line["user"]), offline) == b"7001"


def test_without_the_offline_key_a_note_keeps_the_plain_id(family, monkeypatch, volume):
    reserve = load(STICKER, "reserve")
    monkeypatch.delenv("BACKUP_PUBLIC_KEY", raising=False)
    assert reserve.note_erasure(7003)
    with connect() as conn:
        row = conn.execute("SELECT sealed_user, user_id FROM family.erasures ORDER BY id DESC LIMIT 1").fetchone()
    assert row == (None, 7003)
    assert json.loads((volume / "erasures.jsonl").read_text().splitlines()[-1])["user_id"] == 7003


def test_without_a_volume_the_note_still_goes_in_the_table(family, monkeypatch, tmp_path):
    reserve = load(STICKER, "reserve")
    monkeypatch.setattr(reserve, "RESERVE_DIR", "")
    assert reserve.journal_path() is None
    assert reserve.note_erasure(7002)


def test_a_copy_opens_only_with_the_offline_key_and_its_label_cannot_be_changed(family, offline, monkeypatch):
    copies = load(MANAGER, "reserve_copies")
    offline_key = load(MANAGER, "offline_key")
    when = datetime(2026, 11, 3, 13, 0, tzinfo=timezone.utc)
    blob = copies.seal_archive(b"PK archive", "latest", when)
    assert copies.read_header(blob)["kind"] == "latest"
    assert copies.open_archive(blob, offline) == b"PK archive"
    assert b"PK archive" not in blob
    relabelled = blob.replace(b'"latest"', b'"nightly"')
    with pytest.raises(offline_key.OfflineKeyError, match="label"):
        copies.open_archive(relabelled, offline)
    with pytest.raises(offline_key.OfflineKeyError):
        copies.open_archive(blob, offline_key.new_identity()[0])
    assert copies.read_header(b"PK\x03\x04 a plain zip") is None
    monkeypatch.delenv("BACKUP_PUBLIC_KEY")
    with pytest.raises(offline_key.OfflineKeyError):
        copies.seal_archive(b"PK archive", "latest", when)


def test_no_volume_copy_without_the_offline_key(family, tmp_path, monkeypatch):
    copies = load(MANAGER, "reserve_copies")
    monkeypatch.setattr(load(MANAGER, "reserve"), "RESERVE_DIR", str(tmp_path))
    monkeypatch.delenv("BACKUP_PUBLIC_KEY", raising=False)
    assert "BACKUP_PUBLIC_KEY" in copies.volume_problem()
    monkeypatch.setenv("BACKUP_PUBLIC_KEY", "AGE-SECRET-KEY-1" + "Q" * 58)
    assert "PRIVATE" in copies.volume_problem() or "not an age" in copies.volume_problem()
    bot = load(MANAGER, "bot")
    monkeypatch.setattr(bot, "_RESERVE", {"mark": None, "written_at": None, "tried_at": None, "problem": None})
    telegram = _Telegram()
    monkeypatch.setattr(bot, "ADMIN_IDS", {42})
    monkeypatch.delenv("BACKUP_PUBLIC_KEY")
    asyncio.run(bot.keep_reserve_current(type("Context", (), {"bot": telegram})()))
    assert not (tmp_path / "latest.reserve").exists()
    assert "BACKUP_PUBLIC_KEY" in (bot._RESERVE["problem"] or "")


def test_latest_leaves_out_the_logs_and_keeps_what_matters(family, volume, offline):
    copies = load(MANAGER, "reserve_copies")
    _person(7100, datetime.now(timezone.utc))
    copies.write_latest(DATABASE_URL)
    archive = copies.open_archive((volume / "latest.reserve").read_bytes(), offline)
    with zipfile.ZipFile(BytesIO(archive)) as opened:
        names = {f"{t['schema']}.{t['table']}" for t in json.loads(opened.read("MANIFEST.json"))["tables"]}
    assert "sticker_bot.user_settings" in names and "family.erasures" in names
    assert "sticker_bot.activity_events" not in names and "family.usage_samples" not in names


def test_the_change_mark_moves_when_something_that_matters_changes(family):
    copies = load(MANAGER, "reserve_copies")
    before = copies.change_mark(DATABASE_URL)
    with connect() as conn:
        conn.execute("INSERT INTO sticker_bot.user_settings (user_id) VALUES (7200)")
    deadline = time.monotonic() + 5
    while copies.change_mark(DATABASE_URL) == before:
        assert time.monotonic() < deadline, "the counts never moved"
        time.sleep(0.2)


def test_old_erasure_notes_are_dropped_from_the_table_and_the_journal(family, volume):
    copies = load(MANAGER, "reserve_copies")
    reserve = load(STICKER, "reserve")
    assert reserve.note_erasure(7300)
    later = datetime.now(timezone.utc) + timedelta(days=reserve.KEEP_DAYS + 1)
    assert copies.prune_erasures(DATABASE_URL, later) >= 2
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM family.erasures").fetchone()[0] == 0
    assert (volume / "erasures.jsonl").read_text() == ""


def test_a_restore_erases_again_whoever_erased_after_the_copy(family, volume, tmp_path, offline):
    copies = load(MANAGER, "reserve_copies")
    restore = load(MANAGER, "restore")
    now = datetime.now(timezone.utc)
    _person(8001, now)
    _person(8002, now)
    nightly = tmp_path / "botfamily.zip"
    nightly.write_bytes(copies.build_archive(DATABASE_URL))

    _erase(8001)
    _person(8003, now)
    copies.write_latest(DATABASE_URL)
    _emergency()

    restore.restore(DATABASE_URL, nightly, volume / "latest.reserve", volume / "erasures.jsonl",
                    say=lambda *_: None, identity=offline)
    assert _rows("user_settings", 8001) == 0
    assert _rows("activity_events", 8001) == 0
    assert _rows("user_settings", 8002) == 1 and _rows("activity_events", 8002) == 1
    assert _rows("user_settings", 8003) == 1


def test_a_note_only_in_the_journal_still_erases(family, volume, tmp_path, offline):
    copies = load(MANAGER, "reserve_copies")
    restore = load(MANAGER, "restore")
    _person(8101, datetime.now(timezone.utc))
    nightly = tmp_path / "nightly.reserve"
    copies.write_nightly(copies.build_archive(DATABASE_URL), datetime.now(timezone.utc))
    (volume / "nightly.reserve").replace(nightly)
    copies.write_latest(DATABASE_URL)
    _erase(8101)
    _emergency()

    with pytest.raises(restore.Refusal, match="backup-key-file"):
        restore.restore(DATABASE_URL, nightly, volume / "latest.reserve", volume / "erasures.jsonl",
                        say=lambda *_: None)
    restore.restore(DATABASE_URL, nightly, volume / "latest.reserve", volume / "erasures.jsonl",
                    say=lambda *_: None, identity=offline)
    assert _rows("user_settings", 8101) == 0
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM family.erasures").fetchone()[0] >= 1


def test_a_copy_older_than_the_promise_is_refused(family, tmp_path, offline):
    copies = load(MANAGER, "reserve_copies")
    restore = load(MANAGER, "restore")
    old = tmp_path / "old.reserve"
    old.write_bytes(copies.seal_archive(copies.build_archive(DATABASE_URL), "nightly",
                                        datetime.now(timezone.utc) - timedelta(days=31)))
    with pytest.raises(restore.Refusal, match="more than 30 days"):
        restore.restore(DATABASE_URL, old, None, None, say=lambda *_: None, identity=offline)


def test_the_address_is_never_an_argument():
    assert load(MANAGER, "restore").main(["--database-url-env", "postgresql://x", "--copy", "c"]) == 2


class _Telegram:
    def __init__(self, pinned_name=None):
        self.sent, self.pinned, self.said, self.replied_to = [], [], [], []
        self.pinned_name = pinned_name

    async def send_document(self, chat_id, document, filename, caption, reply_parameters=None, **_):
        self.sent.append((chat_id, filename, caption, document.getvalue()))
        self.replied_to.append(reply_parameters.message_id if reply_parameters else None)
        return type("Sent", (), {"message_id": 100 + len(self.sent)})()

    async def get_chat(self, chat_id):
        if self.pinned_name is None:
            return type("Chat", (), {"pinned_message": None})()
        document = type("Document", (), {"file_name": self.pinned_name})()
        return type("Chat", (), {"pinned_message": type("Message", (), {"message_id": 7, "document": document})()})()

    async def pin_chat_message(self, chat_id, message_id, **_):
        self.pinned.append((chat_id, message_id))

    async def send_message(self, chat_id, text, **_):
        self.said.append(text)


def test_the_nightly_copy_is_sent_encrypted_kept_on_the_volume_and_answers_the_night_before(
        family, volume, monkeypatch, offline, tmp_path):
    bot = load(MANAGER, "bot")
    load(MANAGER, "db").set_setting("backup_chain:nightly:42", "")
    monkeypatch.setattr(bot, "ADMIN_IDS", {42})
    telegram = _Telegram(pinned_name="botfamily_2026-12-17_1300.zip.age")
    context = type("Context", (), {"bot": telegram})()
    asyncio.run(bot._nightly_reserve_copy(context))
    (chat, name, caption, data), = telegram.sent
    assert chat == 42 and name.startswith("botfamily_") and name.endswith(".zip.age")
    assert "Nightly reserve copy" in caption and "Encrypted to the offline key" in caption
    assert "Volume: encrypted copy kept" in caption
    # Not pinned: the first copy since then answers the last pinned one, and every later one the copy before it.
    assert telegram.pinned == [] and telegram.replied_to == [7]
    asyncio.run(bot._nightly_reserve_copy(context))
    assert telegram.pinned == [] and telegram.replied_to == [7, 101]
    load(MANAGER, "db").set_setting("backup_chain:nightly:42", "")
    with zipfile.ZipFile(BytesIO(load(MANAGER, "offline_key").decrypt(data, offline))) as opened:
        assert "sticker_bot/user_settings.csv" in opened.namelist()
    copies = load(MANAGER, "reserve_copies")
    assert copies.read_header((volume / "nightly.reserve").read_bytes())["kind"] == "nightly"
    copy = tmp_path / name
    copy.write_bytes(data)
    archive, _, kind = load(MANAGER, "restore").read_copy(copy, offline)
    assert kind == "encrypted" and archive.startswith(b"PK")


def test_without_the_offline_key_the_telegram_copy_is_plain_and_says_so(family, monkeypatch):
    bot = load(MANAGER, "bot")
    monkeypatch.delenv("BACKUP_PUBLIC_KEY", raising=False)
    monkeypatch.setattr(load(MANAGER, "reserve"), "RESERVE_DIR", "")
    monkeypatch.setattr(bot, "ADMIN_IDS", {42})
    telegram = _Telegram()
    asyncio.run(bot._nightly_reserve_copy(type("Context", (), {"bot": telegram})()))
    (chat, name, caption, data), = telegram.sent
    assert name.endswith(".zip") and "Not encrypted" in caption and data.startswith(b"PK")


def test_the_volume_copy_is_written_on_change_and_not_otherwise(family, volume, monkeypatch):
    bot = load(MANAGER, "bot")
    monkeypatch.setattr(bot, "_RESERVE", {"mark": None, "written_at": None, "tried_at": None, "problem": None})
    monkeypatch.setattr(load(MANAGER, "reserve_copies"), "MIN_SECONDS", 0)
    context = type("Context", (), {"bot": _Telegram()})()
    latest = volume / "latest.reserve"
    asyncio.run(bot.keep_reserve_current(context))
    first = latest.read_bytes()
    asyncio.run(bot.keep_reserve_current(context))
    assert latest.read_bytes() == first
    with connect() as conn:
        conn.execute("INSERT INTO sticker_bot.user_settings (user_id) VALUES (9001)")
    deadline = time.monotonic() + 5
    while latest.read_bytes() == first:
        assert time.monotonic() < deadline, "the change was never copied"
        time.sleep(0.3)
        asyncio.run(bot.keep_reserve_current(context))
    assert bot._RESERVE["problem"] is None


class _Jobs:
    def __init__(self):
        self.queued = []

    def run_once(self, callback, when, **_):
        self.queued.append((callback, when))


@pytest.fixture
def stopped_notes(family):
    manager_db = load(MANAGER, "db")
    lifecycle = load(MANAGER, "lifecycle")
    keys = [lifecycle.STOPPED_NOTE_PREFIX + bot_id for bot_id in ("stickerbot", "convertbot", "anonbot")]

    def stop(bot_id, when):
        manager_db.set_setting(lifecycle.STOPPED_NOTE_PREFIX + bot_id, when.isoformat())

    yield stop
    for key in keys:
        manager_db.set_setting(key, "")


def _stop_result(command, target, created_at):
    return {"id": 7, "command": command, "status": "done", "ok": True, "target_bot": target,
            "created_at": created_at, "output": "Nobody is using it."}


def test_an_accepted_shutdown_sends_a_whole_copy_once_the_bots_are_down(family, volume, monkeypatch, offline,
                                                                        stopped_notes):
    bot = load(MANAGER, "bot")
    copies = load(MANAGER, "reserve_copies")
    monkeypatch.setattr(bot, "ADMIN_IDS", {42})
    monkeypatch.setattr(bot, "_SHUTDOWN_COPY", {"bots": set(), "queued": False})
    monkeypatch.setattr(bot, "_RESERVE", {"mark": None, "written_at": None, "tried_at": None, "problem": None})
    telegram, jobs = _Telegram(), _Jobs()
    context = type("Context", (), {"bot": telegram, "job_queue": jobs})()
    now = datetime.now(timezone.utc)
    stopped_notes("stickerbot", now)
    stopped_notes("convertbot", now)
    stopped_notes("anonbot", now - timedelta(hours=3))

    asyncio.run(bot._after_a_stop(context, _stop_result("softstop", "stickerbot", now)))
    asyncio.run(bot._after_a_stop(context, _stop_result("softstopbot", "convertbot", now)))
    assert jobs.queued == [(bot.shutdown_copy, bot.SHUTDOWN_COPY_SECONDS)]
    assert bot._SHUTDOWN_COPY["bots"] == {"stickerbot", "convertbot"}

    asyncio.run(bot.shutdown_copy(context))
    (chat, name, caption, data), = telegram.sent
    assert chat == 42 and name.startswith("botfamily_") and name.endswith(".zip.age")
    assert "Copy at shutdown — taken after ConvertBot, StickerBot stopped" in caption
    assert "Encrypted to the offline key" in caption and "Volume: the current copy written again" in caption
    assert telegram.pinned == [(42, 101)] and telegram.replied_to == [None]
    assert bot._SHUTDOWN_COPY == {"bots": set(), "queued": False}
    with zipfile.ZipFile(BytesIO(load(MANAGER, "offline_key").decrypt(data, offline))) as opened:
        sent = set(opened.namelist())
    latest = copies.read_header((volume / "latest.reserve").read_bytes())
    assert latest["kind"] == "latest" and bot._RESERVE["written_at"] is not None
    with zipfile.ZipFile(BytesIO(copies.open_archive((volume / "latest.reserve").read_bytes(), offline))) as opened:
        kept = {entry for entry in opened.namelist() if entry.endswith(".csv")}
    assert kept and kept <= sent, sorted(kept - sent)


def test_a_refused_or_failed_shutdown_sends_nothing(family, monkeypatch, stopped_notes):
    bot = load(MANAGER, "bot")
    monkeypatch.setattr(bot, "_SHUTDOWN_COPY", {"bots": set(), "queued": False})
    jobs = _Jobs()
    context = type("Context", (), {"bot": _Telegram(), "job_queue": jobs})()
    now = datetime.now(timezone.utc)
    stopped_notes("anonbot", now - timedelta(hours=3))
    stopped_notes("stickerbot", now)
    asyncio.run(bot._after_a_stop(context, _stop_result("softstop", "anonbot", now)))
    asyncio.run(bot._after_a_stop(context, _stop_result("softstopbot", "convertbot", now)))
    asyncio.run(bot._after_a_stop(context, dict(_stop_result("softstop", "stickerbot", now), status="failed")))
    asyncio.run(bot._after_a_stop(context, _stop_result("restart", "stickerbot", now)))
    assert jobs.queued == [] and bot._SHUTDOWN_COPY["bots"] == set()


def test_every_copy_sent_to_telegram_holds_all_the_volume_copy_keeps(family):
    copies = load(MANAGER, "reserve_copies")
    with zipfile.ZipFile(BytesIO(copies.build_archive(DATABASE_URL))) as opened:
        whole = set(opened.namelist())
    with zipfile.ZipFile(BytesIO(copies.build_archive(DATABASE_URL, copies.LEAVE_OUT))) as opened:
        kept = {entry for entry in opened.namelist() if entry.endswith(".csv")}
    assert kept and kept <= whole
