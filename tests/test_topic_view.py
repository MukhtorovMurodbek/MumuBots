"""3.0.1: AnonBot's topic view. It follows the topic-mode switch in @BotFather. On, every conversation
gets a topic in each side's chat, and anything typed inside a topic goes to that conversation; off,
everything runs exactly as before. A message typed inside a topic arrives as a reply to the topic's own
"topic created" message (seen on TestBot, 2026-11-26), which must not be taken for a stale reply. A
person sees a short note once per stretch of topic view."""
import asyncio
from types import SimpleNamespace

import pytest
from telegram.error import BadRequest

from conftest import load

anon = load("anon_bot", "bot")
db = load("anon_bot", "db")
i18n = load("anon_bot", "i18n")

HOLDER, WRITER, OTHER = 7101, 7102, 7103


def run(coro):
    return asyncio.run(coro)


class FakeBot:
    def __init__(self, topics=True):
        self.calls = []
        self.topics_enabled = topics
        self.refused_threads = set()
        self._ids = 1000
        self._threads = 50

    def _next(self):
        self._ids += 1
        return self._ids

    async def get_me(self):
        return SimpleNamespace(has_topics_enabled=self.topics_enabled)

    async def create_forum_topic(self, chat_id, name):
        self._threads += 1
        self.calls.append(("topic", chat_id, name, self._threads))
        return SimpleNamespace(message_thread_id=self._threads)

    async def send_message(self, chat_id, text, message_thread_id=None, **kwargs):
        if message_thread_id in self.refused_threads:
            raise BadRequest("Message thread not found")
        self.calls.append(("send", chat_id, message_thread_id, text))
        return SimpleNamespace(message_id=self._next(), chat_id=chat_id)

    async def copy_message(self, chat_id, from_chat_id, message_id, message_thread_id=None, **kwargs):
        if message_thread_id in self.refused_threads:
            raise BadRequest("Message thread not found")
        self.calls.append(("copy", chat_id, message_thread_id, message_id))
        return SimpleNamespace(message_id=self._next(), chat_id=chat_id)

    async def edit_message_reply_markup(self, *args, **kwargs):
        return True

    def topics(self):
        return [call for call in self.calls if call[0] == "topic"]

    def sends(self, chat_id):
        return [call for call in self.calls if call[0] in ("send", "copy") and call[1] == chat_id]


class Message(SimpleNamespace):
    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        return SimpleNamespace(message_id=9999, chat_id=self.chat_id)


def message(chat_id, text, message_id, thread=None, reply_to=None):
    return Message(text=text, caption=None, chat_id=chat_id, message_id=message_id, media_group_id=None,
                   is_topic_message=thread is not None, message_thread_id=thread,
                   reply_to_message=reply_to, replies=[])


def topic_start(thread):
    return SimpleNamespace(message_id=thread, forum_topic_created=SimpleNamespace(name="t"),
                           is_topic_message=True, message_thread_id=thread)


def update(user, msg, update_id=1):
    return SimpleNamespace(message=msg, effective_message=msg, callback_query=None, update_id=update_id,
                           effective_user=SimpleNamespace(id=user, is_bot=False),
                           effective_chat=SimpleNamespace(id=user, type="private"))


def context(bot):
    return SimpleNamespace(bot=bot, user_data={}, chat_data={}, bot_data={})


def _cleanup():
    people = [db.vault.pseudonym(person) for person in (HOLDER, WRITER, OTHER)]
    with db.pooled() as conn:
        conversations = [row[0] for row in conn.execute(
            "SELECT id FROM anon_conversations WHERE owner_user_id = ANY(%s) OR follower_user_id = ANY(%s)",
            (people, people)).fetchall()]
        conn.execute("DELETE FROM anon_topics WHERE conversation_id = ANY(%s) OR chat_id = ANY(%s)",
                     (conversations, people))
        conn.execute("DELETE FROM anon_relay WHERE conversation_id = ANY(%s)", (conversations,))
        conn.execute("DELETE FROM anon_conversations WHERE id = ANY(%s)", (conversations,))
        conn.execute("DELETE FROM anon_follower_state WHERE follower_user_id = ANY(%s)", (people,))
        conn.execute("DELETE FROM anon_links WHERE owner_user_id = ANY(%s)", (people,))
        conn.execute("DELETE FROM promo_seen WHERE user_id = ANY(%s)", (people,))
        conn.commit()


@pytest.fixture(scope="module", autouse=True)
def database():
    db.init_db()
    _cleanup()
    yield
    _cleanup()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    _cleanup()
    saved = dict(anon._topics)

    async def english(user_id, context):
        return "en"

    async def nothing(*args, **kwargs):
        return None

    async def not_updating(*args):
        return False

    monkeypatch.setattr(anon.i18n, "get_lang", english)
    monkeypatch.setattr(anon, "message_allowed", lambda user: 0)
    monkeypatch.setattr(anon, "new_conversation_allowed", lambda user: 0)
    monkeypatch.setattr(anon, "refuse_new_work", nothing)
    monkeypatch.setattr(anon, "maybe_donation_nudge", nothing)
    monkeypatch.setattr(anon, "_refuse_if_updating", not_updating)
    monkeypatch.setattr(anon, "note_stat", lambda *args: None)
    monkeypatch.setattr(anon.live_message, "bump", lambda *args: None)
    settings = {}
    monkeypatch.setattr(anon.family_link, "get_setting", lambda key, default=None: settings.get(key, default))
    monkeypatch.setattr(anon.family_link, "set_setting", lambda key, value: settings.__setitem__(key, value))
    yield settings
    anon._topics.clear()
    anon._topics.update(saved)


def _open_link(bot, ctx):
    token, _ = db.get_or_create_anon_link(HOLDER)
    run(anon.start_follow_link(update(WRITER, message(WRITER, "/start", 1)), ctx, token, "en"))
    return db.get_active_conversation_for_follower(WRITER)


# ── topic mode off: exactly as before ───────────────────────────────────────────────────────────

def test_off_nothing_changes_and_no_topic_is_looked_up(monkeypatch):
    run(anon._apply_topic_mode(False))
    bot, ctx = FakeBot(topics=False), context(FakeBot(topics=False))
    ctx.bot = bot

    def never(*args):
        raise AssertionError("topic table read while topic view is off")
    monkeypatch.setattr(anon, "get_topic_thread", never)
    conversation = _open_link(bot, ctx)
    first = message(WRITER, "hello", 2)
    run(anon.handle_message(update(WRITER, first), ctx))
    assert bot.topics() == []
    assert [call[2] for call in bot.calls if call[0] in ("send", "copy")] == [None, None]
    assert bot.sends(WRITER)[0][3] == i18n.t("en", "follow_link_started")
    assert len(bot.sends(HOLDER)) == 1 and first.replies == [i18n.t("en", "sent_confirmation")]
    assert conversation is not None


# ── topic mode on ───────────────────────────────────────────────────────────────────────────────

def test_on_each_side_gets_one_topic_per_conversation():
    run(anon._apply_topic_mode(True))
    bot = FakeBot()
    ctx = context(bot)
    conversation = _open_link(bot, ctx)
    (_, chat, name, writer_thread), = bot.topics()
    assert chat == WRITER and name.startswith("✉️ ")
    assert bot.sends(WRITER) == [("send", WRITER, writer_thread, i18n.t("en", "follow_link_started_topic"))]

    for number in (2, 3):
        typed = message(WRITER, f"hi {number}", number, thread=writer_thread, reply_to=topic_start(writer_thread))
        run(anon.handle_message(update(WRITER, typed, number), ctx))
        assert typed.replies == [i18n.t("en", "sent_confirmation")], "not taken for a stale reply"
    holder_topics = [call for call in bot.topics() if call[1] == HOLDER]
    assert len(holder_topics) == 1, "the inbox holder's topic is made once"
    holder_thread = holder_topics[0][3]
    assert holder_topics[0][2] == i18n.t("en", "topic_name_holder", n=conversation["conv_number"])
    assert [call[2] for call in bot.sends(HOLDER)] == [holder_thread, holder_thread]

    answer = message(HOLDER, "who is this?", 40, thread=holder_thread, reply_to=topic_start(holder_thread))
    run(anon.handle_message(update(HOLDER, answer, 4), ctx))
    assert answer.replies == [i18n.t("en", "delivered_confirmation")]
    assert bot.sends(WRITER)[-1][2] == writer_thread
    assert len(bot.topics()) == 2


def test_a_topic_that_is_not_a_conversation_sends_nothing():
    run(anon._apply_topic_mode(True))
    bot = FakeBot()
    ctx = context(bot)
    stray = message(OTHER, "hello?", 5, thread=999, reply_to=topic_start(999))
    run(anon.handle_message(update(OTHER, stray), ctx))
    assert stray.replies == [i18n.t("en", "topic_not_a_conversation")]
    assert [call for call in bot.calls if call[0] != "topic"] == []


def test_a_deleted_topic_is_made_again():
    run(anon._apply_topic_mode(True))
    bot = FakeBot()
    ctx = context(bot)
    _open_link(bot, ctx)
    writer_thread = bot.topics()[0][3]
    run(anon.handle_message(update(WRITER, message(WRITER, "one", 2, thread=writer_thread,
                                                   reply_to=topic_start(writer_thread))), ctx))
    old = [call for call in bot.topics() if call[1] == HOLDER][0][3]
    bot.refused_threads.add(old)
    run(anon.handle_message(update(WRITER, message(WRITER, "two", 3, thread=writer_thread,
                                                   reply_to=topic_start(writer_thread)), 2), ctx))
    fresh = [call for call in bot.topics() if call[1] == HOLDER]
    assert len(fresh) == 2 and bot.sends(HOLDER)[-1][2] == fresh[-1][3] != old


def test_topic_mode_switched_off_meanwhile_falls_back_to_the_plain_chat():
    run(anon._apply_topic_mode(True))
    bot = FakeBot()
    ctx = context(bot)
    _open_link(bot, ctx)
    writer_thread = bot.topics()[0][3]
    run(anon.handle_message(update(WRITER, message(WRITER, "one", 2, thread=writer_thread,
                                                   reply_to=topic_start(writer_thread))), ctx))
    holder_thread = [call for call in bot.topics() if call[1] == HOLDER][0][3]
    bot.refused_threads.add(holder_thread)
    bot.topics_enabled = False
    run(anon.handle_message(update(WRITER, message(WRITER, "two", 3, thread=writer_thread,
                                                   reply_to=topic_start(writer_thread)), 2), ctx))
    assert bot.sends(HOLDER)[-1][2] is None
    assert anon._topics["on"] is False
    conversation = db.get_active_conversation_for_follower(WRITER)
    assert db.get_topic_thread(HOLDER, conversation["id"]) == holder_thread, "kept for the next stretch"


# ── following the switch, and the note ─────────────────────────────────────────────────────────

def test_the_switch_is_followed_both_ways(quiet):
    settings = quiet
    run(anon._apply_topic_mode(False))
    bot = FakeBot(topics=True)
    run(anon._check_topic_mode(context(bot)))
    assert anon._topics["on"] and settings[anon.TOPICS_SETTING] == anon._topics["since"] != ""
    bot.topics_enabled = False
    run(anon._check_topic_mode(context(bot)))
    assert not anon._topics["on"] and settings[anon.TOPICS_SETTING] == ""


def test_the_note_is_shown_once_per_stretch_of_topic_view(quiet):
    run(anon._apply_topic_mode(True))
    ctx = context(FakeBot())
    first = message(OTHER, "hi", 1)
    run(anon.topics_note(update(OTHER, first, 1), ctx))
    assert first.replies == [i18n.t("en", "topics_note")]
    again = message(OTHER, "hi", 2)
    run(anon.topics_note(update(OTHER, again, 2), context(FakeBot())))
    assert again.replies == [], "seen already, even after a restart"
    anon._topics["since"] = "2099-01-01"
    later = message(OTHER, "hi", 3)
    run(anon.topics_note(update(OTHER, later, 3), context(FakeBot())))
    assert later.replies == [i18n.t("en", "topics_note")], "a new stretch shows it again"
    run(anon._apply_topic_mode(False))
    off = message(OTHER, "hi", 4)
    run(anon.topics_note(update(OTHER, off, 4), context(FakeBot())))
    assert off.replies == []


# ── what is kept, and for how long ──────────────────────────────────────────────────────────────

def test_topic_rows_go_with_the_conversation():
    token, _ = db.get_or_create_anon_link(HOLDER)
    conversation = db.start_new_anon_conversation(HOLDER, WRITER)
    db.set_topic_thread(HOLDER, conversation["id"], 61)
    db.set_topic_thread(WRITER, conversation["id"], 62)
    assert db.get_topic_conversation(HOLDER, 61) == conversation["id"]
    assert db.cancel_unopened_conversation(conversation["id"], WRITER)
    assert db.get_topic_thread(HOLDER, conversation["id"]) is None

    conversation = db.start_new_anon_conversation(HOLDER, WRITER)
    db.set_topic_thread(HOLDER, conversation["id"], 63)
    db.erase_user(WRITER)
    assert db.get_topic_thread(HOLDER, conversation["id"]) is None


def test_old_topic_rows_are_pruned_with_the_relay_rows():
    conversation = db.start_new_anon_conversation(HOLDER, WRITER)
    db.set_topic_thread(HOLDER, conversation["id"], 64)
    with db.pooled() as conn:
        conn.execute("UPDATE anon_conversations SET last_activity_at = '2000-01-01T00:00:00' WHERE id = %s",
                     (conversation["id"],))
        conn.commit()
    db.prune_old_data()
    assert db.get_topic_thread(HOLDER, conversation["id"]) is None


def test_the_texts_are_complete_and_impersonal():
    for lang in ("en", "uz", "ru"):
        for key in ("follow_link_started_topic", "topic_not_a_conversation", "topics_note"):
            assert i18n.t(lang, key) != key
        assert len(i18n.t(lang, "topic_name_writer", date="31.12")) <= 128
    english = " ".join(i18n.t("en", key) for key in ("follow_link_started_topic", "topic_not_a_conversation",
                                                     "topics_note")).lower()
    for word in (" you", " your", " i ", " we ", "owner"):
        assert word not in english
    assert "topic" in i18n.t("en", "privacy_stored")


def test_renaming_or_closing_a_topic_sends_nothing():
    run(anon._apply_topic_mode(True))
    bot = FakeBot()
    service = message(WRITER, None, 7, thread=55)
    service.forum_topic_edited = SimpleNamespace(name="renamed")
    run(anon.handle_message(update(WRITER, service), context(bot)))
    assert bot.calls == [] and service.replies == []


def test_no_note_right_after_deletemydata():
    run(anon._apply_topic_mode(True))
    erased = message(OTHER, "/deletemydata", 1)
    run(anon.topics_note(update(OTHER, erased), context(FakeBot())))
    assert erased.replies == []
