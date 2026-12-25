"""AnonBot's reports and bars (2026-12-11): a message, or its whole conversation, is reported
to the operator with both accounts; every account has a count of reports against it; the
operator can bar an account from the bot; own messages cannot be reported."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from conftest import connect, load

ANON = "anon_bot"
HOLDER, GUEST, OTHER_GUEST, OPERATOR = 5101, 5202, 5303, 5909


@pytest.fixture
def anon(monkeypatch):
    db = load(ANON, "db")
    db.init_db()
    with connect() as conn:
        for table in ("anon_reports", "anon_report_counts", "anon_bans"):
            conn.execute(f"DELETE FROM {db.DB_SCHEMA}.{table}")
        conn.commit()
    bot = load(ANON, "bot")
    monkeypatch.setattr(bot, "ADMIN_IDS", {OPERATOR})
    monkeypatch.setattr(bot, "_bars", {"at": float("-inf"), "ids": frozenset()})
    events = []
    monkeypatch.setattr(bot.family_link, "report_event_soon", lambda *args, **kwargs: events.append(args))
    return SimpleNamespace(db=db, bot=bot, events=events)


def _conversation(db, holder=HOLDER, guest=GUEST, guest_ids=(11, 12), holder_ids=(21, 22)):
    conv = db.start_new_anon_conversation(holder, guest)
    db.record_anon_relays(guest, list(guest_ids), conv["id"])
    db.record_anon_relays(holder, list(holder_ids), conv["id"])
    return conv


# ── the database ──────────────────────────────────────────────────────────────

def test_a_report_is_stored_counted_and_taken_once(anon):
    db = anon.db
    conv = _conversation(db)
    saved = db.save_report(HOLDER, GUEST, conv["id"], 21, {"kind": "text", "text": "go away"}, False)
    assert saved["times_reported"] == 1 and saved["reporters"] == 1 and saved["filed"] == 1
    assert db.save_report(HOLDER, GUEST, conv["id"], 21, {"kind": "text", "text": "again"}, False) == "already"
    with connect() as conn:
        raw = conn.execute("SELECT reporter_user_id, reported_user_id, content "
                           f"FROM {db.DB_SCHEMA}.anon_reports").fetchall()
    assert raw == [(HOLDER, GUEST, {"kind": "text", "text": "go away"})]
    report = db.get_report(saved["id"])
    assert (report["reporter"], report["reported"], report["content"]["text"]) == (HOLDER, GUEST, "go away")
    assert [r["id"] for r in db.list_reports()] == [saved["id"]]


def test_the_count_and_the_patterns_follow_every_report(anon):
    db = anon.db
    first = _conversation(db)
    second = _conversation(db, holder=OTHER_GUEST, guest=GUEST, guest_ids=(31,), holder_ids=(41,))
    db.save_report(HOLDER, GUEST, first["id"], 21, {"kind": "text", "text": "a"}, False)
    saved = db.save_report(OTHER_GUEST, GUEST, second["id"], 41, {"kind": "text", "text": "b"}, True)
    assert saved["times_reported"] == 2 and saved["reporters"] == 2
    assert saved["filed"] == 1 and saved["filed_against"] == 1 and saved["reporter_times_reported"] == 0


def test_a_reporter_is_held_to_the_daily_limit(anon, monkeypatch):
    db = anon.db
    monkeypatch.setattr(db, "REPORTS_PER_DAY", 2)
    conv = _conversation(db, holder_ids=(21, 22, 23))
    for message_id in (21, 22):
        assert isinstance(db.save_report(HOLDER, GUEST, conv["id"], message_id, {}, False), dict)
    assert db.save_report(HOLDER, GUEST, conv["id"], 23, {}, False) == "limit"


def test_reports_go_after_ninety_days_and_the_count_stays(anon):
    db = anon.db
    conv = _conversation(db)
    saved = db.save_report(HOLDER, GUEST, conv["id"], 21, {"kind": "text", "text": "old"}, False)
    old = (datetime.now(timezone.utc) - timedelta(days=db.REPORT_RETENTION_DAYS + 1)).isoformat()
    with connect() as conn:
        conn.execute(f"UPDATE {db.DB_SCHEMA}.anon_reports SET reported_at = %s WHERE id = %s",
                     (old, saved["id"]))
        conn.commit()
    db.prune_old_data()
    assert db.get_report(saved["id"]) is None
    assert db.report_patterns(HOLDER, GUEST)["times_reported"] == 1


def test_erasing_takes_reports_and_the_count_but_not_a_bar(anon):
    db = anon.db
    conv = _conversation(db)
    saved = db.save_report(HOLDER, GUEST, conv["id"], 21, {"kind": "text", "text": "x"}, False)
    assert db.set_banned(GUEST, True, saved["id"]) is True
    db.erase_user(GUEST)
    assert db.get_report(saved["id"]) is None
    assert db.report_patterns(HOLDER, GUEST)["times_reported"] == 0
    assert [ban["user_id"] for ban in db.list_bans()] == [GUEST]


def test_a_barred_inbox_takes_no_new_conversation_and_no_message(anon):
    db = anon.db
    token, _ = db.get_or_create_anon_link(HOLDER)
    assert db.get_link_view(token, GUEST)[0] == HOLDER
    assert db.get_delivery_context(HOLDER, GUEST)[1] is True
    db.set_banned(HOLDER, True)
    assert db.get_link_view(token, GUEST)[0] is None
    assert db.get_delivery_context(HOLDER, GUEST)[1] is False
    assert db.set_banned(HOLDER, False) is True
    assert db.get_link_view(token, GUEST)[0] == HOLDER


# ── the bot ───────────────────────────────────────────────────────────────────

class _Bot:
    def __init__(self):
        self.calls = []

    async def send_message(self, chat_id, text, **kwargs):
        self.calls.append(("send", chat_id, text, kwargs))
        return SimpleNamespace(message_id=900, chat_id=chat_id)

    async def copy_message(self, chat_id, from_chat_id, message_id, **kwargs):
        self.calls.append(("copy", chat_id, from_chat_id, message_id))

    async def forward_messages(self, chat_id, from_chat_id, message_ids, **kwargs):
        self.calls.append(("forward", chat_id, from_chat_id, list(message_ids)))


def _message(chat_id, message_id, sender, text="hey", reply_to=None):
    return SimpleNamespace(chat_id=chat_id, chat=SimpleNamespace(id=chat_id), message_id=message_id,
                           from_user=SimpleNamespace(id=sender),
                           text=text, caption=None, reply_to_message=reply_to, photo=None,
                           **{kind: None for kind in ("video", "animation", "voice", "video_note", "audio",
                                                       "document", "sticker")})


class _Query:
    def __init__(self, data, message):
        self.data, self.message, self.answers, self.edits = data, message, [], []

    async def answer(self, *args, **kwargs):
        self.answers.append(args[0] if args else None)

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)


def _tap(anon, data, user_id, message):
    bot, query = _Bot(), _Query(data, message)
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=user_id), message=None)
    handler = {"aq_rep:": anon.bot.report_button_callback, "aq_repok": anon.bot.report_choice_callback,
               "aq_repno": anon.bot.report_cancel_callback}[data[:7] if data.startswith("aq_rep:") else data[:8]]
    asyncio.run(handler(update, SimpleNamespace(bot=bot, user_data={})))
    return bot, query


def test_every_relayed_message_carries_a_report_button(anon):
    bot = anon.bot
    owner_side = [b.callback_data for row in bot._incoming_keyboard(7, "en").inline_keyboard for b in row]
    guest_side = [b.callback_data for row in bot._follower_keyboard(7, "en").inline_keyboard for b in row]
    assert "aq_rep:7" in owner_side and "aq_rep:7" in guest_side


def test_the_button_asks_first_and_the_report_reaches_the_operator(anon):
    conv = _conversation(anon.db)
    relayed = _message(HOLDER, 21, sender=999000, text="go away")
    bot, query = _tap(anon, f"aq_rep:{conv['id']}", HOLDER, relayed)
    kind, chat, notice, kwargs = bot.calls[0]
    assert (kind, chat, kwargs["reply_to_message_id"]) == ("send", HOLDER, 21)
    assert "stored for 90 days together with the account that sent it" in notice
    choices = [b.callback_data for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert choices == ["aq_repok:0", "aq_repok:1", "aq_repno"]

    bot, query = _tap(anon, "aq_repok:1", HOLDER, _message(HOLDER, 30, 999000, "notice", reply_to=relayed))
    assert query.edits == ["✅ The report has been sent to the operator."]
    card = [call for call in bot.calls if call[0] == "send"][0]
    assert card[1] == OPERATOR and f"tg://user?id={GUEST}" in card[2] and f"tg://user?id={HOLDER}" in card[2]
    assert "go away" in card[2] and "2 message(s)" in card[2]
    assert ("copy", OPERATOR, HOLDER, 21) in bot.calls
    assert ("forward", OPERATOR, HOLDER, [21, 22]) in bot.calls
    assert anon.events and "report #" in anon.events[0][2] and str(GUEST) not in anon.events[0][2]

    _, again = _tap(anon, "aq_repok:0", HOLDER, _message(HOLDER, 31, 999000, "notice", reply_to=relayed))
    assert again.edits == ["That message has been reported already."]


def test_own_messages_and_strangers_messages_are_not_reported(anon):
    conv = _conversation(anon.db)
    own = _message(HOLDER, 22, sender=HOLDER)
    _, query = _tap(anon, "aq_repok:0", HOLDER, _message(HOLDER, 40, 999000, "notice", reply_to=own))
    assert query.edits == ["Own messages cannot be reported."]
    elsewhere = _message(HOLDER, 777, sender=999000)
    bot, query = _tap(anon, f"aq_rep:{conv['id']}", HOLDER, elsewhere)
    assert bot.calls == [] and "no longer part of a conversation" in query.answers[0]
    _, query = _tap(anon, "aq_repno", HOLDER, _message(HOLDER, 41, 999000, "notice", reply_to=elsewhere))
    assert query.edits == ["Not reported."]


def test_report_without_a_reply_says_how(anon):
    replies = []

    async def reply_text(text, **kwargs):
        replies.append(text)

    how = "To report a message, reply to it with /report, or press ⚠️ Report under it."
    message = SimpleNamespace(reply_to_message=None, reply_text=reply_text)
    update = SimpleNamespace(message=message, effective_user=SimpleNamespace(id=HOLDER))
    asyncio.run(anon.bot.report_command(update, SimpleNamespace(bot=_Bot(), user_data={})))
    assert replies == [how]

    # In a chat shown as topics, a message is a reply to its topic's first message without anybody
    # replying (TestBot, 2026-12-11): that is no reply.
    root = _message(HOLDER, 60, sender=HOLDER)
    message = SimpleNamespace(reply_to_message=root, reply_text=reply_text, is_topic_message=True,
                              message_thread_id=60)
    update = SimpleNamespace(message=message, effective_user=SimpleNamespace(id=HOLDER))
    asyncio.run(anon.bot.report_command(update, SimpleNamespace(bot=_Bot(), user_data={})))
    assert replies == [how, how]


def test_a_barred_account_is_stopped_except_for_privacy_terms_erasure_and_payments(anon):
    from telegram.ext import ApplicationHandlerStop
    anon.db.set_banned(GUEST, True)
    replies = []

    async def reply_text(text, **kwargs):
        replies.append(text)

    def update(text="", paid=None, data=None, user=GUEST):
        message = None if data else SimpleNamespace(text=text, successful_payment=paid, reply_text=reply_text)
        query = SimpleNamespace(data=data, answer=reply_text) if data else None
        return SimpleNamespace(effective_user=SimpleNamespace(id=user), message=message, callback_query=query,
                               pre_checkout_query=None)

    context = SimpleNamespace(user_data={})
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(anon.bot.bar_gate(update("hello"), context))
    assert replies[-1].startswith("This account has been barred from AnonBot.")
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(anon.bot.bar_gate(update(data="aq_reply:1"), context))
    for allowed in (update("/privacy"), update("/deletemydata@AnonBot"), update(paid=object()),
                    update(data=anon.bot.ERASE_PREFIX + "yes"), update("hello", user=HOLDER)):
        assert asyncio.run(anon.bot.bar_gate(allowed, context)) is None


def test_the_operator_bars_from_the_card_and_lifts_it_again(anon):
    conv = _conversation(anon.db)
    saved = anon.db.save_report(HOLDER, GUEST, conv["id"], 21, {"kind": "text", "text": "x"}, False)

    def press(data, user=OPERATOR):
        query = _Query(data, None)
        query.edited = []

        async def edit_message_reply_markup(reply_markup=None, **kwargs):
            query.edited.append([b.callback_data for row in reply_markup.inline_keyboard for b in row])

        query.edit_message_reply_markup = edit_message_reply_markup
        update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=user))
        asyncio.run(anon.bot.bar_callback(update, SimpleNamespace(bot=_Bot(), user_data={})))
        return query

    assert press(f"aq_ban:{saved['id']}:d", user=HOLDER).answers == [None]       # not the operator
    assert anon.db.list_bans() == []
    query = press(f"aq_ban:{saved['id']}:d")
    assert [ban["user_id"] for ban in anon.db.list_bans()] == [GUEST]
    assert query.edited == [[f"aq_unban:{saved['id']}:d", f"aq_ban:{saved['id']}:r"]]
    press(f"aq_unban:{saved['id']}:d")
    assert anon.db.list_bans() == []


def test_the_bar_check_has_a_group_of_its_own_and_runs_first_in_it(anon, monkeypatch):
    bot = anon.bot
    added = []

    class App:
        def add_handler(self, handler, group=0):
            added.append((group, handler))

        def add_error_handler(self, *args, **kwargs):
            pass

        def run_polling(self, **kwargs):
            pass

    class Builder:
        def __getattr__(self, name):
            return lambda *args, **kwargs: App() if name == "build" else self

    monkeypatch.setattr(bot, "BOT_TOKEN", "1:test")
    monkeypatch.setattr(bot, "BOT_USERNAME", "test_bot")
    monkeypatch.setattr(bot, "ApplicationBuilder", Builder)
    for name in ("attach_problem_reports", "attach_maintenance"):
        monkeypatch.setattr(bot, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(bot.lifecycle, "install", lambda *args, **kwargs: None)
    monkeypatch.setattr(bot.lifecycle, "persistence", lambda: None)
    monkeypatch.setattr(bot.family_link, "attach", lambda *args, **kwargs: None)
    bot.main()
    groups = {}
    for group, handler in added:
        groups.setdefault(group, []).append(handler)
    gate_group = next(group for group, handler in added if getattr(handler, "callback", None) is bot.bar_gate)
    assert groups[gate_group][0].callback is bot.bar_gate
    early = sorted(group for group in groups if group < gate_group)
    assert [groups[group][0].callback.__name__ for group in early] == ["track_activity", "_gate"]
    # Telegram's own notices (a topic made, a message pinned) are nobody's message: found on TestBot, where
    # "topic created" was taken for the first question and the real one refused.
    from telegram import Chat, ForumTopicCreated, Message, Update
    relayed = next(handler for _, handler in added if getattr(handler, "callback", None) is bot.handle_message)
    now, chat = datetime.now(timezone.utc), Chat(1, "private")
    notice = Message(1, now, chat, forum_topic_created=ForumTopicCreated("New Chat", 1))
    for message, wanted in ((notice, False), (Message(2, now, chat, pinned_message=notice), False),
                            (Message(3, now, chat, text="hello"), True)):
        assert bool(relayed.check_update(Update(1, message=message))) is wanted


def test_a_button_under_a_message_telegram_calls_inaccessible_still_asks(anon):
    conv = _conversation(anon.db)
    old = SimpleNamespace(chat=SimpleNamespace(id=HOLDER), message_id=22, date=0)     # no sender, no text
    bot, query = _tap(anon, f"aq_rep:{conv['id']}", HOLDER, old)
    assert bot.calls[0][0] == "send" and bot.calls[0][3]["reply_to_message_id"] == 22 and query.answers == [None]


def test_a_card_that_cannot_be_sent_whole_still_raises_the_alert(anon, monkeypatch):
    from telegram.error import TimedOut
    _conversation(anon.db)

    class Slow(_Bot):
        async def copy_message(self, *args, **kwargs):
            raise TimedOut("Timed out")

    relayed = _message(HOLDER, 21, sender=999000, text="go away")
    query = _Query("aq_repok:1", _message(HOLDER, 50, 999000, "notice", reply_to=relayed))
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=HOLDER), message=None)
    asyncio.run(anon.bot.report_choice_callback(update, SimpleNamespace(bot=Slow(), user_data={})))
    assert query.edits == ["✅ The report has been sent to the operator."]
    assert anon.events and anon.db.list_reports()
