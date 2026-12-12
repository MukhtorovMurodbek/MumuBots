"""3.0.0: what reaches the global error handler is sorted by whose side the fault is on. Production
(2.2.2) raised "🔥 crash" for a file over 20 MB sent to StickerBot (2026-12-12); a person's file, a person
who blocked a bot or a Telegram timeout is not a bug, and only a bug is a crash. The crash alert names
the line of our code it came from and what kind of update it was, never what was in it."""
import asyncio
from datetime import datetime, timezone

from telegram import CallbackQuery, Chat, Message, Update, User, Video
from telegram.error import BadRequest, Forbidden, RetryAfter, TimedOut

from conftest import load

sf = load("sticker_bot", "shared_features")

PERSON = User(id=77, first_name="P", is_bot=False)
PRIVATE = Chat(id=77, type="private")


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})


class Context:
    def __init__(self, error):
        self.error = error
        self.bot = FakeBot()
        self.user_data, self.chat_data, self.bot_data = {}, {}, {}


def message(**kwargs):
    msg = Message(message_id=1, date=datetime.now(timezone.utc), chat=PRIVATE, from_user=PERSON, **kwargs)
    msg.set_bot(None)
    return msg


def raised_here(exc):
    try:
        raise exc
    except Exception as caught:
        return caught


def handle(error, update):
    events = []
    sf.set_event_hook(lambda level, kind, msg, details, keep=False: events.append((level, kind, msg)))
    ctx = Context(error)
    try:
        asyncio.run(sf.error_handler(update, ctx))
    finally:
        sf.set_event_hook(None)
    return events, ctx.bot.sent


def test_whose_side_each_refusal_is_on():
    assert sf.fault_side(BadRequest("File is too big")) == sf.PERSON_SIDE
    assert sf.fault_side(Forbidden("Forbidden: bot was blocked by the user")) == sf.PERSON_SIDE
    assert sf.fault_side(BadRequest("Not enough rights to send photos to the chat")) == sf.PERSON_SIDE
    assert sf.fault_side(BadRequest("Message is not modified: specified new message content ...")) == sf.HARMLESS
    assert sf.fault_side(BadRequest("Query is too old and response timeout expired")) == sf.HARMLESS
    assert sf.fault_side(TimedOut()) == sf.TELEGRAM_SIDE
    assert sf.fault_side(RetryAfter(5)) == sf.TELEGRAM_SIDE
    assert sf.fault_side(BadRequest("Can't parse entities")) == sf.CRASH  # our text, our bug
    assert sf.fault_side(KeyError("x")) == sf.CRASH


def test_a_file_too_big_is_explained_to_the_person_and_raises_no_alert():
    update = Update(update_id=1, message=message(video=Video("f", "u", 1, 1, 1)))
    events, sent = handle(raised_here(BadRequest("File is too big")), update)
    assert events == []
    assert len(sent) == 1 and "20 MB" in sent[0]["text"] and sent[0]["chat_id"] == 77


def test_a_harmless_refusal_says_nothing_to_anyone():
    update = Update(update_id=1, message=message(text="hi"))
    assert handle(raised_here(BadRequest("Message is not modified")), update) == ([], [])


def test_a_person_who_blocked_the_bot_is_not_a_crash():
    update = Update(update_id=1, message=message(text="hi"))
    events, _ = handle(raised_here(Forbidden("Forbidden: bot was blocked by the user")), update)
    assert events == []


def test_a_telegram_timeout_asks_for_a_retry_and_is_not_a_crash():
    update = Update(update_id=1, message=message(text="hi"))
    events, sent = handle(raised_here(TimedOut()), update)
    assert all(kind != "crash" for _, kind, _ in events)
    assert len(sent) == 1 and "try again" in sent[0]["text"].lower()


def test_a_crash_alert_names_our_line_and_the_kind_of_update_but_not_its_text():
    update = Update(update_id=1, message=message(text="/start secret-payload"))
    events, sent = handle(raised_here(KeyError("pack")), update)
    crash = [msg for level, kind, msg in events if kind == "crash"]
    assert len(crash) == 1 and level_of(events) == "error"
    assert "tests/test_fault_levels.py:" in crash[0] and "in raised_here" in crash[0]
    assert "private · command /start" in crash[0] and "secret-payload" not in crash[0]
    assert len(sent) == 1  # the person is told, with the report button, as before


def test_a_button_is_named_by_its_prefix_only():
    query = CallbackQuery(id="q", from_user=PERSON, chat_instance="c", data="pack:12345:edit",
                          message=message(text="x"))
    assert sf.update_kind(Update(update_id=1, callback_query=query)) == "private · button pack"


def level_of(events):
    return next(level for level, kind, _ in events if kind == "crash")
