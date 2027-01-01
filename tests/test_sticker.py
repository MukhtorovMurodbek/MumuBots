# StickerBot.
import asyncio
import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from telegram import Animation, CallbackQuery, Chat, Document, Message, PhotoSize, Update, User
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import ConversationHandler

from conftest import connect, load, unadvertised


# ── replies, groups, co-editing links ──

SITE, SHORT, MEDIA = unadvertised()

STICKER = "sticker"
DOWNLOAD = "download"
MANAGER = "manager"
ANON = "anon"
MB = 1024 * 1024


# ── the problem note ─────────────────────────────────────────────────────────

def test_problem_note_is_three_short_lines_and_keeps_its_code():
    features = load(STICKER, "shared_features")
    problems = load(STICKER, "problems")
    text = features._with_logged_note("Couldn't download that file: Timed out", "FM-CRASH", "en")
    # The wording; still three short lines.
    assert text == "Couldn't download that file: Timed out\nAnonymous technical report saved.\n🆔 FM-CRASH"
    # The Report button and the problem log find a code on its own line too.
    assert problems.find_code(text) == "FM-CRASH"
    assert problems.strip_code(text) == "Couldn't download that file: Timed out\nAnonymous technical report saved."
    # Applied twice, it does not grow.
    assert features._with_logged_note(text, "FM-CRASH", "en") == text
    # Under a details button the line says so.
    offered = features._with_logged_note(text, "FM-CRASH", "en", offered=True)
    assert offered.endswith("\nAnonymous technical report saved. More details can be sent, by choice.\n🆔 FM-CRASH")
    assert offered.count("Anonymous technical report saved.") == 1


# ── DownloaderBot: the quality picker ────────────────────────────────────────

def test_a_chosen_height_travels_on_the_link():
    bot = load(DOWNLOAD, "bot")
    link = f"https://{SHORT}/abc"
    assert bot._split_height(link) == (link, None, False)
    assert bot._split_height(bot._with_height(link, 720)) == (link, 720, True)
    assert bot._split_height(bot._with_height(link, 480, exact=False)) == (link, 480, False)
    # Two qualities of one video are two different keys.
    assert bot._with_height(link, 720) != bot._with_height(link, 1080) != link


def test_the_last_download_is_kept_for_ten_minutes_by_default():
    # The test run sets neither DBOT_CACHE_PER_USER nor DBOT_CACHE_SECONDS.
    cache = load(DOWNLOAD, "delivery_cache")
    assert cache.PER_USER == 1
    assert cache.LIFE_SECONDS == 600


# ── DownloaderBot: group chats ───────────────────────────────────────────────

def test_group_settings_default_to_the_named_sites_as_video():
    groups = load(DOWNLOAD, "groups")
    settings = groups.normalize(None)
    assert settings["on"] and not settings["as_file"]
    platforms = load(DOWNLOAD, "platforms")
    assert set(settings["platforms"]) == set(groups.PLATFORMS) - {platforms.UNADVERTISED}
    # A group that had saved the full list keeps it; a channel still starts with every site.
    assert set(groups.normalize({"platforms": list(groups.PLATFORMS)})["platforms"]) == set(groups.PLATFORMS)
    assert set(load(DOWNLOAD, "channels").normalize(None)["platforms"]) == set(groups.PLATFORMS)
    # Something stored by a later version, or broken, still reads.
    odd = groups.normalize({"quality": 999, "platforms": ["tiktok", "myspace"], "as_file": "yes", "new": 1})
    assert odd["quality"] == 0 and odd["platforms"] == ["tiktok"] and odd["as_file"] is False
    assert "new" not in odd


def test_group_settings_taps():
    groups = load(DOWNLOAD, "groups")
    settings = groups.normalize(None)
    off = groups.apply(settings, "p", "tiktok")
    assert "tiktok" not in off["platforms"] and "tiktok" in settings["platforms"]
    back = groups.apply(off, "p", "tiktok")
    assert back["platforms"] == settings["platforms"]
    assert groups.apply(settings, "q", "480")["quality"] == 480
    assert groups.apply(settings, "q", "123") is None
    assert groups.apply(settings, "as_file")["as_file"] is True
    assert groups.apply(settings, "nonsense") is None
    assert groups.parse("gs:p:tiktok") == ("p", "tiktok") and groups.parse("redo:x") is None


def test_group_settings_are_kept_and_forgotten():
    db = load(DOWNLOAD, "db")
    db.init_db()
    groups = load(DOWNLOAD, "groups")
    assert db.get_group_settings(-100123) is None
    db.set_group_settings(-100123, groups.apply(groups.normalize(None), "q", "360"))
    assert groups.normalize(db.get_group_settings(-100123))["quality"] == 360
    db.forget_group(-100123)
    assert db.get_group_settings(-100123) is None


def test_group_commands_for_this_bot_only():
    bot = load(DOWNLOAD, "bot")
    message = lambda text: SimpleNamespace(text=text)
    assert bot._group_command(message("/settings")) == "settings"
    assert bot._group_command(message(f"/settings@{bot.BOT_USERNAME or 'x'}")) == (
        "settings" if bot.BOT_USERNAME else "")
    assert bot._group_command(message("/settings@SomebodyElseBot")) == ""
    assert bot._group_command(message("look https://vt.tiktok.com/x")) is None


# ── StickerBot: which message stands for which sticker ───────────────────────

def _message(chat_id=1, message_id=1, **parts):
    fields = {"photo": [], "animation": None, "video": None, "document": None, "sticker": None}
    fields.update(parts)
    return SimpleNamespace(chat_id=chat_id, message_id=message_id, **fields)


def test_a_reply_finds_its_sticker():
    ops = load(STICKER, "sticker_ops")
    sticker = SimpleNamespace(set_name="pack_by_bot", file_id="STICKER", is_animated=False, is_video=False)
    assert ops.sticker_of(_message(sticker=sticker)) == ("pack_by_bot", "STICKER")
    photo_message = _message(chat_id=5, message_id=42, photo=[SimpleNamespace(file_id="P")])
    assert ops.sticker_of(photo_message) is None
    ops.remember(5, 42, "pack_by_bot", "NEW")
    assert ops.sticker_of(photo_message) == ("pack_by_bot", "NEW")
    assert ops.sticker_of(None) is None


def test_what_can_become_a_sticker():
    ops = load(STICKER, "sticker_ops")
    assert ops.media_of(_message(photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id="big")])) == (
        "static", "big")
    assert ops.media_of(_message(animation=SimpleNamespace(file_id="gif"))) == ("video", "gif")
    assert ops.media_of(_message(document=SimpleNamespace(file_id="d", mime_type="image/png"))) == ("static", "d")
    assert ops.media_of(_message(document=SimpleNamespace(file_id="d", mime_type="application/pdf"))) is None
    lottie = SimpleNamespace(set_name=None, file_id="t", is_animated=True, is_video=False)
    assert ops.media_of(_message(sticker=lottie)) is None


# ── StickerBot: public packs and groups ──────────────────────────────────────

OWNER, EDITOR, STRANGER, GROUP = 9001, 9002, 9003, -100777


@pytest.fixture(scope="module")
def packs():
    db = load(STICKER, "db")
    db.init_db()
    link = load(STICKER, "family_link")
    link.init_family_schema()
    db.add_pack(OWNER, "open_by_bot", "Open")
    db.add_pack(OWNER, "closed_by_bot", "Closed")
    db.add_editor("closed_by_bot", EDITOR)
    db.set_pack_public("open_by_bot", True)
    return db


def test_packs_are_private_by_default(packs):
    assert not packs.is_pack_public("closed_by_bot")
    assert packs.is_pack_public("open_by_bot")
    assert packs.pack_access("nope_by_bot", OWNER) is None


def test_who_may_add_where(packs):
    # Creator and co-editor: anywhere.
    assert packs.pack_access("closed_by_bot", OWNER)["allowed"]
    assert packs.pack_access("closed_by_bot", EDITOR, GROUP)["allowed"]
    assert not packs.pack_access("closed_by_bot", STRANGER, GROUP)["allowed"]
    assert not packs.pack_access("open_by_bot", STRANGER, GROUP)["allowed"]
    assert packs.group_packs(GROUP) == []

    packs.note_group_member(GROUP, OWNER)
    assert packs.pack_access("open_by_bot", STRANGER, GROUP)["allowed"]
    assert not packs.pack_access("open_by_bot", STRANGER)["allowed"]        # a private chat
    assert not packs.pack_access("closed_by_bot", STRANGER, GROUP)["allowed"]
    assert packs.group_packs(GROUP) == [("open_by_bot", "Open")]

    packs.forget_group_member(GROUP, OWNER)
    assert packs.group_packs(GROUP) == []


def test_a_co_editor_brings_a_public_pack_into_their_group(packs):
    packs.set_pack_public("closed_by_bot", True)
    try:
        packs.note_group_member(GROUP, EDITOR)
        assert packs.group_packs(GROUP) == [("closed_by_bot", "Closed")]
        assert packs.pack_access("closed_by_bot", STRANGER, GROUP)["allowed"]
    finally:
        packs.set_pack_public("closed_by_bot", False)
        packs.forget_group(GROUP)
    assert packs.group_packs(GROUP) == []


def test_erasing_a_person_forgets_their_groups(packs):
    packs.note_group_member(GROUP, STRANGER)
    packs.erase_user(STRANGER)
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM sticker_bot.group_members WHERE user_id = %s",
                            (STRANGER,)).fetchone()[0] == 0


def test_sticker_group_commands():
    group_mode = load(STICKER, "group_mode")
    message = lambda text: SimpleNamespace(text=text)
    assert group_mode._command(message("/add 2"), "StickerBot") == ("add", ["2"])
    assert group_mode._command(message("/add@stickerbot https://t.me/addstickers/x"), "StickerBot") == (
        "add", ["https://t.me/addstickers/x"])
    assert group_mode._command(message("/add@OtherBot 2"), "StickerBot") == ("", [])
    assert group_mode._command(message("hello"), "StickerBot") is None
    topic_root = SimpleNamespace(forum_topic_created=object())
    assert group_mode._target(SimpleNamespace(reply_to_message=topic_root)) is None
    picture = SimpleNamespace(forum_topic_created=None)
    assert group_mode._target(SimpleNamespace(reply_to_message=picture)) is picture


# ── ManagerBot: the nightly report ───────────────────────────────────────────

def test_nightly_report_is_named_nightly_and_counts_people():
    bot = load(MANAGER, "bot")
    people = bot.people_section(120, 14, True, (110, 20))
    assert people[1].endswith("120 (+10 since the last report)")
    assert people[2].endswith("14 (-6 since the last report)")
    first = bot.people_section(5, 2, True, None)
    assert first[1].endswith(": 5") and first[2].endswith(": 2")
    assert "(incomplete)" in bot.people_section(5, 2, False, None)[2]
    report = bot.build_problem_report([], 24, people=people, now=0)
    assert report.startswith("🌙 <b>Nightly report, last 24h</b>")
    assert "Unique users" in report
    assert "nightly" in bot.HELP_PAGES and bot.HELP_ALIASES["problems"] == "nightly"


def test_people_in_the_last_day_counts_each_person_once():
    db = load(MANAGER, "db")
    load(STICKER, "db").init_db()
    load(STICKER, "family_link").init_family_schema()
    now = datetime.now(timezone.utc)
    with connect() as conn:
        conn.execute("DELETE FROM sticker_bot.activity_events")
        conn.execute("INSERT INTO sticker_bot.activity_events (user_id, occurred_at) "
                     "SELECT unnest(%s::bigint[]), %s", ([501, 502, 502, 777000], now - timedelta(hours=2)))
        conn.execute("INSERT INTO sticker_bot.activity_events (user_id, occurred_at) VALUES (503, %s)",
                     (now - timedelta(hours=30),))
    count, complete = db.people_since(["sticker_bot"], now - timedelta(hours=24))
    assert (count, complete) == (2, True)


# ── StickerBot: co-edit link limits and invitations ──────────────────────────

FRIEND, OTHER = 9101, 9102


def test_a_link_lets_in_at_most_its_limit_until_it_expires(packs):
    packs.add_pack(OWNER, "linked_by_bot", "Linked")
    view = packs.get_coedit_view("linked_by_bot")
    assert view["max_editors"] == 10 and view["valid_days"] == 7 and view["editors"] == 0
    assert timedelta(days=6, hours=23) < view["expires_at"] - datetime.now(timezone.utc) <= timedelta(days=7, minutes=1)
    token = view["token"]
    assert packs.join_by_token("nope", FRIEND) == ("invalid", None)
    assert packs.join_by_token(token, OWNER) == ("own", "linked_by_bot")

    packs.set_max_editors("linked_by_bot", 1)
    assert packs.join_by_token(token, FRIEND) == ("joined", "linked_by_bot")
    assert packs.join_by_token(token, FRIEND) == ("already", "linked_by_bot")
    assert packs.join_by_token(token, OTHER) == ("full", "linked_by_bot")

    packs.set_max_editors("linked_by_bot", 10)
    with connect() as conn:
        conn.execute("UPDATE sticker_bot.pack_share_tokens SET expires_at = now() - interval '1 minute' "
                     "WHERE pack_name = 'linked_by_bot'")
    assert packs.join_by_token(token, OTHER) == ("expired", "linked_by_bot")
    # Somebody already in is never turned away by an expired link.
    assert packs.join_by_token(token, FRIEND) == ("already", "linked_by_bot")
    # A new link works again, for the same period, and the old one stops.
    new_token = packs.reset_share_token("linked_by_bot")
    assert packs.join_by_token(token, OTHER) == ("invalid", None)
    assert packs.join_by_token(new_token, OTHER) == ("joined", "linked_by_bot")

    packs.set_link_valid_days("linked_by_bot", None)
    assert packs.get_coedit_view("linked_by_bot")["expires_at"] is None
    packs.remove_editor("linked_by_bot", OTHER)
    assert packs.pack_editors("linked_by_bot") == [FRIEND]
    assert not packs.pack_access("linked_by_bot", OTHER)["allowed"]
    assert packs.shared_packs(FRIEND) == [("linked_by_bot", "Linked")]


def test_invitations_by_username(packs):
    packs.add_pack(OWNER, "invited_by_bot", "Invited")
    packs.set_max_editors("invited_by_bot", 3)
    invited, full = packs.add_invites("invited_by_bot", ["Alice_one", "bob_two", "carol_3", "dave_four"])
    assert invited == ["Alice_one", "bob_two", "carol_3"] and full == ["dave_four"]
    assert [name for _, name in packs.pack_invites("invited_by_bot")] == ["Alice_one", "bob_two", "carol_3"]
    # Invitations count against the link's limit too.
    assert packs.join_by_token(packs.get_coedit_view("invited_by_bot")["token"], OTHER)[0] == "full"
    # Stored as typed, and found by the lower-case name.
    with connect() as conn:
        rows = conn.execute("SELECT username_mark, username FROM sticker_bot.pack_invites "
                            "WHERE pack_name = 'invited_by_bot' ORDER BY added_at").fetchall()
    assert rows == [("alice_one", "Alice_one"), ("bob_two", "bob_two"), ("carol_3", "carol_3")]

    assert packs.claim_invites(FRIEND, "@ALICE_ONE") == [("invited_by_bot", "Invited")]
    assert packs.pack_access("invited_by_bot", FRIEND)["allowed"]
    assert packs.claim_invites(FRIEND, "alice_one") == []
    assert packs.claim_invites(OTHER, None) == []
    mark = packs.pack_invites("invited_by_bot")[0][0]
    packs.remove_invite("invited_by_bot", mark)
    assert [name for _, name in packs.pack_invites("invited_by_bot")] == ["carol_3"]


def test_links_made_before_the_limits_get_the_defaults(packs):
    with connect() as conn:
        conn.execute("ALTER TABLE sticker_bot.pack_share_tokens DROP COLUMN max_editors, "
                     "DROP COLUMN valid_days, DROP COLUMN expires_at, DROP COLUMN editors_delete")
        conn.execute("INSERT INTO sticker_bot.pack_share_tokens (pack_name, token) VALUES ('old_by_bot', 'oldtoken')")
    packs.add_pack(OWNER, "old_by_bot", "Old")
    packs.init_db()
    view = packs.get_coedit_view("old_by_bot")
    assert view["token"] == "oldtoken" and view["max_editors"] == 10 and view["valid_days"] == 7
    assert timedelta(days=6) < view["expires_at"] - datetime.now(timezone.utc) <= timedelta(days=7, minutes=1)
    # And its co-editors do not delete until the creator says so.
    assert view["editors_delete"] is False


def test_group_pack_list_sends_without_a_preview(packs):
    import asyncio
    group_mode = load(STICKER, "group_mode")
    sent = {}

    async def reply_text(text, **kwargs):
        sent.update(kwargs, text=text)

    user = SimpleNamespace(id=OWNER, username=None)
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=GROUP), effective_user=user,
                             effective_message=SimpleNamespace(reply_text=reply_text))
    context = SimpleNamespace(user_data={"lang": "en"}, chat_data={})
    asyncio.run(group_mode.packs_command(update, context))
    assert "link_preview_options" in sent and "Packs open for adding here" in sent["text"]
    packs.forget_group(GROUP)


# ── group chats as the bots really see them ────────

class _Bot:
    """Just enough of a Bot for the handlers below; keeps what they did."""
    id, username = 777, "StickerBot"

    def __init__(self):
        self.edited, self.retagged = [], []

    async def get_chat(self, user_id):
        return SimpleNamespace(username=None, full_name=f"Person {user_id}")

    async def edit_message_text(self, **kwargs):
        self.edited.append(kwargs)

    async def set_sticker_emoji_list(self, sticker, emoji_list):
        self.retagged.append((sticker, emoji_list))


def _update(chat_type, user_id, replies, text="", reply_to=None, chat_id=GROUP):
    async def reply_text(said, **kwargs):
        replies.append(said)
        return SimpleNamespace(chat_id=chat_id, message_id=5000 + len(replies))
    message = SimpleNamespace(chat_id=chat_id, message_id=4000, text=text, caption=None,
                              reply_to_message=reply_to, left_chat_member=None,
                              migrate_from_chat_id=None, reply_text=reply_text)
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
                           effective_user=SimpleNamespace(id=user_id, username=None),
                           effective_message=message, message=message, edited_message=None,
                           callback_query=None)


def test_group_chatter_counts_nobody_and_is_never_throttled():
    import asyncio
    features = load(DOWNLOAD, "shared_features")
    live = load(DOWNLOAD, "live_message")
    replies = []
    chatter = _update("supergroup", 4242, replies, "lol", chat_id=-100555)
    context = SimpleNamespace(user_data={}, application=None)
    asyncio.run(features.track_activity(chatter, context))
    # DownloaderBot reads a whole group: chatting there is not using the bot...
    assert 4242 not in features._activity_buffer and "_last_seen" not in context.user_data
    # ...and does not bury a progress message, which is edited where it is.
    assert -100555 not in live._last_incoming
    # Whoever the bot serves there is counted, by the handler that serves them.
    features.note_active(context, chatter.effective_user)
    assert 4242 in features._activity_buffer and "_last_seen" in context.user_data
    # A private chat counts as it always did.
    private = _update("private", 4343, replies, "hi", chat_id=4343)
    asyncio.run(features.track_activity(private, SimpleNamespace(user_data={}, application=None)))
    assert 4343 in features._activity_buffer and 4343 in live._last_incoming

    # However much somebody says in a group, the flood gate neither counts it nor answers it.
    gate = []
    features.attach_flood_gate(SimpleNamespace(add_handler=lambda handler, group: gate.append(handler)))
    for _ in range(features.FLOOD_UPDATES_PER_MINUTE):
        features.flood_wait_seconds(4242)
    assert features.flood_wait_seconds(4242) > 0
    asyncio.run(gate[0].callback(chatter, context))   # no ApplicationHandlerStop
    assert replies == []


def test_emoji_means_symbols_not_words():
    emoji = load(STICKER, "emoji_utils")
    for text in ("😎", "❤️", "🇺🇿", "👍🏽", "‼️", " 😭😎 "):
        assert emoji.looks_like_emoji_message(text), text
    # Words in any script and punctuation are not: a reply "ок" to the bot's message in a group is not a retag.
    for text in ("ok", "ок", "да", "rahmat", "?", "...", ":)", "😎 ok", ""):
        assert not emoji.looks_like_emoji_message(text), text


def test_emoji_in_a_group(packs):
    import asyncio
    from telegram.ext import ApplicationHandlerStop
    group_mode = load(STICKER, "group_mode")
    ops = load(STICKER, "sticker_ops")
    bot, errors, replies = _Bot(), [], []
    context = SimpleNamespace(bot=bot, user_data={"lang": "en"}, chat_data={},
                              application=SimpleNamespace(create_task=lambda coro, update=None: errors.append(coro)))

    def route(update):
        with pytest.raises(ApplicationHandlerStop):
            asyncio.run(group_mode.group_router(update, context))

    def message(message_id, sender, sticker=None):
        return SimpleNamespace(chat_id=GROUP, message_id=message_id, sticker=sticker,
                               from_user=SimpleNamespace(id=sender), forum_topic_created=None)

    open_sticker = SimpleNamespace(set_name="open_by_bot", file_id="STK", is_animated=False, is_video=False)
    posted = message(10, OWNER, open_sticker)
    # An emoji under a member's sticker is a reaction: nothing happens (the bot sees it only as an admin of the group).
    route(_update("supergroup", OWNER, replies, "😎", posted))
    assert replies == [] and bot.retagged == []

    route(_update("supergroup", OWNER, replies, "/emoji", posted))
    assert replies == ["Reply to this message with the new emoji for that sticker."]
    prompt = message(5001, bot.id)
    assert ops.sticker_of(prompt) == ("open_by_bot", "STK")
    # The emoji, as a reply to that question: the sticker is retagged.
    route(_update("supergroup", OWNER, replies, "😎", prompt))
    assert bot.retagged == [("STK", ["😎"])] and replies[-1] == "Retagged as 😎."

    # Somebody without access to a private pack is told so, and nothing is asked.
    closed = message(11, OWNER, SimpleNamespace(set_name="closed_by_bot", file_id="C", is_animated=False,
                                                is_video=False))
    route(_update("supergroup", STRANGER, replies, "/emoji", closed))
    assert "No access to" in replies[-1] and ops.sticker_of(message(5000 + len(replies), bot.id)) is None
    assert errors == []
    packs.forget_group(GROUP)


def test_a_group_that_becomes_a_supergroup_keeps_its_members_and_settings(packs):
    packs.note_group_member(-500, OWNER)
    packs.move_group(-500, -100500)
    assert packs.group_packs(-100500) == [("open_by_bot", "Open")] and packs.group_packs(-500) == []
    packs.forget_group(-100500)
    db = load(DOWNLOAD, "db")
    db.init_db()
    db.set_group_settings(-501, {"quality": 360})
    db.move_group_settings(-501, -100501)
    assert db.get_group_settings(-501) is None and db.get_group_settings(-100501) == {"quality": 360}
    db.forget_group(-100501)


def test_a_group_download_is_not_remembered_for_buttons():
    bot = load(DOWNLOAD, "bot")
    context = SimpleNamespace(user_data={})
    token = bot._GROUP.set({"as_file": False})
    try:
        assert bot._remember_delivery(context, "tiktok", "https://vt.tiktok.com/x", False) is None
    finally:
        bot._GROUP.reset(token)
    assert context.user_data == {}
    assert bot._remember_delivery(context, "tiktok", "https://vt.tiktok.com/x", False) in context.user_data["redeliver"]


def test_a_kept_page_read_is_handed_out_as_a_copy():
    video = load(DOWNLOAD, "video")
    video._remember_read(f"https://{SHORT}/copy", {"formats": [{"format_id": "18"}]})
    first = video._recall_read(f"https://{SHORT}/copy")
    first["formats"].append({"format_id": "22"})
    assert video._recall_read(f"https://{SHORT}/copy") == {"formats": [{"format_id": "18"}]}


def test_people_since_counts_each_person_once_across_bots():
    db = load(MANAGER, "db")
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    with connect() as conn:
        for schema in ("review_anon", "review_other"):
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            conn.execute(f"CREATE TABLE IF NOT EXISTS {schema}.activity_events (user_id BIGINT, "
                         f"occurred_at TIMESTAMPTZ)")
        conn.execute("INSERT INTO review_anon.activity_events VALUES (12345, now()), (67890, now())")
        conn.execute("INSERT INTO review_other.activity_events VALUES (12345, now())")
    try:
        assert db.people_since(["review_anon", "review_other"], since) == (2, True)
    finally:
        with connect() as conn:
            conn.execute("DROP SCHEMA review_anon CASCADE")
            conn.execute("DROP SCHEMA review_other CASCADE")


def test_a_picture_sent_during_a_question_goes_into_the_open_pack(monkeypatch):
    import asyncio
    bot = load(STICKER, "bot")
    calls, held = [], []

    async def receive(update, context):
        calls.append(update)
        return bot.EDITING

    async def hold(context, lang, item):
        held.append(item["file_id"])

    async def lang_of(*_):
        return "en"
    monkeypatch.setattr(bot, "_hold_item", hold)
    monkeypatch.setattr(bot.i18n, "get_lang", lang_of)
    behind = bot._behind_question(receive)
    open_pack = SimpleNamespace(user_data={bot.STATUS_KEY: {"chat_id": 1, "message_id": 2}})
    # Added, and the question (None: the state it is in) keeps waiting.
    assert asyncio.run(behind("picture", open_pack)) is None and calls == ["picture"]
    # With no pack open, the picture is held and the person asked which pack; the question still waits.
    picture = SimpleNamespace(chat_id=1, message_id=3, sticker=None, photo=[SimpleNamespace(file_id="P")],
                              animation=None, video=None, document=None)
    update = SimpleNamespace(message=picture, effective_chat=SimpleNamespace(type="private"),
                             effective_user=SimpleNamespace(id=1))
    assert asyncio.run(behind(update, SimpleNamespace(user_data={}))) is None
    assert calls == ["picture"] and held == ["P"]


def test_the_co_edit_list_removes_the_invitation_its_button_shows(packs):
    import asyncio
    bot_module = load(STICKER, "bot")
    packs.add_pack(OWNER, "listed_by_bot", "Listed")
    packs.add_editor("listed_by_bot", FRIEND)
    packs.add_invites("listed_by_bot", ["first_one", "second_two"])
    pid = packs.get_coedit_view("listed_by_bot")["pack_id"]
    fake = _Bot()

    async def answer(text=None, **kwargs):
        pass

    def tap(data):
        query = SimpleNamespace(data=data, answer=answer, message=SimpleNamespace(chat_id=OWNER, message_id=99))
        update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=OWNER, username=None),
                                 effective_chat=SimpleNamespace(id=OWNER, type="private"))
        asyncio.run(bot_module.coedit_button(update, SimpleNamespace(bot=fake, user_data={"lang": "en"})))
        return fake.edited[-1]

    shown = tap(f"co:list:{pid}")
    assert "Person 9101" in shown["text"] and "first_one" in shown["text"]
    second = next(button.callback_data for row in shown["reply_markup"].inline_keyboard for button in row
                  if "second_two" in button.text)
    # An invitation taken up between drawing the list and the tap: the button still means the one it showed.
    packs.claim_invites(OTHER, "first_one")
    tap(second)
    assert packs.pack_invites("listed_by_bot") == []
    assert packs.pack_editors("listed_by_bot") == [FRIEND, OTHER]


# ── StickerBot: a sticker that is already in the pack ────

class _PackBot:
    """A Bot holding one pack's stickers: what was deleted from it and added to it."""
    id, username = 777, "StickerBot"

    def __init__(self, stickers):
        self.stickers = [SimpleNamespace(file_unique_id=unique, file_id=file_id) for unique, file_id in stickers]
        self.deleted, self.added = [], []

    async def get_sticker_set(self, name):
        return SimpleNamespace(stickers=list(self.stickers))

    async def delete_sticker_from_set(self, sticker):
        self.deleted.append(sticker)

    async def get_file(self, file_id):
        import io
        from PIL import Image
        picture = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(picture, "PNG")

        async def download_as_bytearray():
            return bytearray(picture.getvalue())
        return SimpleNamespace(download_as_bytearray=download_as_bytearray)

    async def add_sticker_to_set(self, user_id, name, sticker, **kwargs):
        self.added.append((user_id, name))
        n = len(self.stickers) + 1
        self.stickers.append(SimpleNamespace(file_unique_id=f"U{n}", file_id=f"S{n}"))


class _Said:
    """One of the bot's own messages, as it was last edited."""

    def __init__(self, chat_id, message_id, text, kwargs):
        self.chat_id, self.message_id, self.text, self.kwargs = chat_id, message_id, text, kwargs

    async def edit_text(self, text, **kwargs):
        self.text, self.kwargs = text, kwargs


IN_CLOSED = SimpleNamespace(set_name="closed_by_bot", file_unique_id="U1", file_id="S1", is_video=False,
                            is_animated=False)


def _sent(user_id, chat_id, said, sticker=None, reply_to=None, text=None):
    async def reply_text(text, **kwargs):
        said.append(_Said(chat_id, 6000 + len(said), text, kwargs))
        return said[-1]
    message = SimpleNamespace(chat_id=chat_id, message_id=10, sticker=sticker, photo=[], animation=None, video=None,
                              document=None, text=text, reply_to_message=reply_to, reply_text=reply_text)
    return SimpleNamespace(message=message, effective_message=message, callback_query=None,
                           effective_user=SimpleNamespace(id=user_id, username=None),
                           effective_chat=SimpleNamespace(id=chat_id, type="private" if chat_id > 0 else "supergroup"))


def _tap(bot_module, data, user_id, message, context, state=None):
    """Taps a button of the "already in the pack" question; the alerts it answered with."""
    import asyncio
    alerts = []

    async def answer(text=None, **kwargs):
        alerts.append(text)
    query = SimpleNamespace(data=data, message=message, answer=answer)
    returned = asyncio.run(bot_module.already_in_pack_chosen(SimpleNamespace(
        callback_query=query, effective_user=SimpleNamespace(id=user_id, username=None),
        effective_chat=SimpleNamespace(id=message.chat_id, type="private")), context))
    if state is not None:
        state.append(returned)
    return alerts


def _buttons(said):
    return [(button.text, button.callback_data) for button in said.kwargs["reply_markup"].inline_keyboard[0]]


def _filling_closed(bot_module, fake, user_id):
    return SimpleNamespace(bot=fake, chat_data={}, user_data={
        "lang": "en", "target_pack": "closed_by_bot", "owner_id": OWNER, "title": "Closed", "pack_created": True,
        bot_module.STATUS_KEY: {"chat_id": user_id, "message_id": 1}})


def test_only_the_owner_deletes_unless_they_allow_it(packs):
    assert packs.pack_access("closed_by_bot", OWNER)["can_delete"]
    assert not packs.pack_access("closed_by_bot", EDITOR)["can_delete"]
    packs.set_editors_delete("closed_by_bot", True)
    try:
        assert packs.get_coedit_view("closed_by_bot")["editors_delete"] is True
        assert packs.pack_access("closed_by_bot", EDITOR)["can_delete"]
        assert not packs.pack_access("closed_by_bot", STRANGER)["can_delete"]
        # Somebody let in by a public pack, in a group, never deletes.
        packs.note_group_member(GROUP, OWNER)
        assert packs.pack_access("open_by_bot", STRANGER, GROUP)["allowed"]
        assert not packs.pack_access("open_by_bot", STRANGER, GROUP)["can_delete"]
    finally:
        packs.set_editors_delete("closed_by_bot", False)
        packs.forget_group(GROUP)


def test_a_sticker_already_in_someone_elses_pack_is_offered_again(packs):
    import asyncio
    bot_module = load(STICKER, "bot")
    fake, said = _PackBot([("U1", "S1"), ("U2", "S2")]), []
    context = _filling_closed(bot_module, fake, EDITOR)
    assert asyncio.run(bot_module.receive_media(_sent(EDITOR, EDITOR, said, IN_CLOSED), context)) == bot_module.EDITING
    assert fake.deleted == []
    assert said[-1].text == "This sticker is already in “Closed”. Add it again?"
    (yes_text, yes), (no_text, no) = _buttons(said[-1])
    assert (yes_text, no_text) == ("➕ Add again", "✖ Don't add")
    # Only whoever was asked answers, and only once.
    assert _tap(bot_module, yes, STRANGER, said[-1], context) == ["Only the person who sent it can answer."]
    assert _tap(bot_module, yes, EDITOR, said[-1], context) == [None]
    assert fake.added == [(OWNER, "closed_by_bot")] and fake.deleted == []
    assert said[-1].text.startswith("✅ Added to “Closed” as #3") and context.user_data["last_sticker_id"] == "S3"
    assert _tap(bot_module, no, EDITOR, said[-1], context) == ["That question has expired. Send the sticker again."]


def test_whoever_may_delete_is_asked_to_add_it_again_or_remove_it(packs):
    import asyncio
    bot_module = load(STICKER, "bot")

    def send(user_id, stickers, pack="closed_by_bot", title="Closed"):
        fake, said = _PackBot(stickers), []
        context = _filling_closed(bot_module, fake, user_id)
        context.user_data.update(target_pack=pack, title=title)
        sticker = SimpleNamespace(set_name=pack, file_unique_id="U1", file_id="S1", is_video=False, is_animated=False)
        asyncio.run(bot_module.receive_media(_sent(user_id, user_id, said, sticker), context))
        assert fake.deleted == []           # nothing happens before a button is tapped
        return fake, said[-1], context

    two, one = [("U1", "S1"), ("U2", "S2")], [("U1", "S1")]
    # The creator: both choices, and "Remove it" takes the sticker out.
    fake, question, context = send(OWNER, two)
    assert question.text == "This sticker is already in “Closed”. Add it again, or remove it from the pack?"
    (_, add), (remove_text, remove) = _buttons(question)
    assert remove_text == "🗑 Remove it"
    assert _tap(bot_module, remove, OWNER, question, context) == [None]
    assert fake.deleted == ["S1"] and question.text == "🗑️ Removed from the pack."

    # A co-editor: "Remove it" only once the creator allows it, and never for the last sticker.
    fake, question, context = send(EDITOR, two)
    assert [text for text, _ in _buttons(question)] == ["➕ Add again", "✖ Don't add"]
    packs.set_editors_delete("closed_by_bot", True)
    try:
        fake, question, context = send(EDITOR, two)
        _tap(bot_module, _buttons(question)[1][1], EDITOR, question, context)
        assert fake.deleted == ["S1"]
        fake, question, context = send(EDITOR, one)
        _tap(bot_module, _buttons(question)[1][1], EDITOR, question, context)
        assert fake.deleted == [] and question.text.startswith("That's the last sticker.")
        # Switched off again between the question and the tap: not removed.
        fake, question, context = send(EDITOR, two)
        packs.set_editors_delete("closed_by_bot", False)
        _tap(bot_module, _buttons(question)[1][1], EDITOR, question, context)
        assert fake.deleted == [] and question.text == "Only the pack's creator can delete its stickers."
    finally:
        packs.set_editors_delete("closed_by_bot", False)

    # The creator's last sticker: asked once more, since the whole pack goes with it.
    packs.add_pack(OWNER, "solo_by_bot", "Solo")
    fake, question, context = send(OWNER, one, pack="solo_by_bot", title="Solo")
    _tap(bot_module, _buttons(question)[1][1], OWNER, question, context)
    assert fake.deleted == [] and question.text.startswith("That's the last sticker — removing it")
    (sure_text, sure), (_, keep) = _buttons(question)
    assert sure_text == "🗑️ Yes, delete the pack"
    state = []
    _tap(bot_module, sure, OWNER, question, context, state)
    assert fake.deleted == ["S1"] and question.text == "🗑️ Pack deleted (it had no stickers left)."
    assert packs.pack_access("solo_by_bot", OWNER) is None
    assert state == [bot_module.ConversationHandler.END] and "target_pack" not in context.user_data


def test_nothing_is_deleted_in_a_group(packs):
    import asyncio
    group_mode = load(STICKER, "group_mode")
    fake, said = _PackBot([("U1", "S1"), ("U2", "S2")]), []
    posted = SimpleNamespace(chat_id=GROUP, message_id=20, sticker=IN_CLOSED, photo=[], animation=None, video=None,
                             document=None, from_user=SimpleNamespace(id=OWNER), forum_topic_created=None)
    link = "https://t.me/addstickers/closed_by_bot"
    context = SimpleNamespace(bot=fake, user_data={"lang": "en"}, chat_data={})
    # Even the creator: in a group a sticker already in the pack is only offered again.
    asyncio.run(group_mode.add_command(_sent(OWNER, GROUP, said, reply_to=posted, text=f"/add {link}"), context,
                                       [link]))
    assert fake.deleted == [] and fake.added == []
    assert said[-1].text == "This sticker is already in “Closed”. Add it again?"
    no = said[-1].kwargs["reply_markup"].inline_keyboard[0][1].callback_data
    assert [text for text, _ in _buttons(said[-1])] == ["➕ Add again", "✖ Don't add"]
    assert _tap(load(STICKER, "bot"), no, OWNER, said[-1], context) == [None] and said[-1].text == "OK, not added."
    assert fake.added == []
    packs.forget_group(GROUP)


# ── AnonBot: cancelling a link tap ───────────────────────────────────────────

GUEST, INBOX_OWNER = 4242, 4343


def _tapped_link(opening_line):
    db = load(ANON, "db")
    db.init_db()
    conv = db.start_new_anon_conversation(INBOX_OWNER, GUEST)
    db.record_anon_relays(GUEST, [opening_line], conv["id"])
    assert db.get_routing_context(GUEST, GUEST)["active"]["id"] == conv["id"]
    return db, conv["id"]


def test_a_cancelled_link_tap_leaves_nothing_to_send_into():
    db, conv = _tapped_link(10)
    assert db.cancel_unopened_conversation(conv, INBOX_OWNER) is False  # not their tap
    assert db.cancel_unopened_conversation(conv, GUEST) is True
    # The next plain message is not an opening one, and a reply to the "Cancelled" line reaches nobody.
    assert db.get_routing_context(GUEST, GUEST)["active"] is None
    assert db.get_relay_row(GUEST, 10) is None
    assert db.get_conversation(conv) is None
    assert db.cancel_unopened_conversation(conv, GUEST) is False


def test_cancel_is_too_late_once_the_first_message_went():
    db, conv = _tapped_link(20)
    # The first message returns the opening line, so its button can come off.
    assert db.mark_follower_opened(conv, GUEST) == 20
    assert db.mark_follower_opened(conv, GUEST) is None
    assert db.cancel_unopened_conversation(conv, GUEST) is False
    assert db.get_routing_context(GUEST, GUEST)["active"]["id"] == conv


def test_the_cancel_button_changes_the_line_and_undoes_itself_when_too_late():
    import asyncio
    bot = load(ANON, "bot")

    def tap(conv):
        edits = []

        class Query:
            data = f"aq_fcancel:{conv}"

            async def answer(self, *args, **kwargs):
                pass

            async def edit_message_text(self, text, **kwargs):
                edits.append(text)

        update = SimpleNamespace(callback_query=Query(), effective_user=SimpleNamespace(id=GUEST))
        asyncio.run(bot.follow_cancel_callback(update, SimpleNamespace(user_data={}, bot=None)))
        return edits

    db, conv = _tapped_link(30)
    assert tap(conv) == ["Cancelled."]
    assert db.get_conversation(conv) is None

    # A first message beat the tap: the line goes back to what it said.
    db, conv = _tapped_link(40)
    db.mark_follower_opened(conv, GUEST)
    assert tap(conv)[-1].startswith("This chat is anonymous")


# ── StickerBot: titles renamed outside the bot ───────────────────────────────

def test_mypacks_picks_up_titles_renamed_on_telegram(packs):
    import asyncio
    from telegram.error import BadRequest
    bot_module = load(STICKER, "bot")
    packs.add_pack(OWNER, "renamed_by_bot", "Mine")
    packs.add_pack(OWNER, "gone_by_bot", "Gone")

    class FakeBot:
        async def get_sticker_set(self, name):
            if name == "gone_by_bot":
                raise BadRequest("Stickerset_invalid")
            return SimpleNamespace(title={"renamed_by_bot": "Custom"}.get(name, packs.get_pack_title(name)))

    stored = [("renamed_by_bot", "Mine"), ("gone_by_bot", "Gone"), ("open_by_bot", "Open")]
    assert asyncio.run(bot_module._refresh_pack_titles(FakeBot(), stored)) == {"renamed_by_bot": "Custom"}
    assert packs.get_pack_title("renamed_by_bot") == "Custom"
    assert packs.get_pack_title("gone_by_bot") == "Gone"
    assert packs.get_pack_title("open_by_bot") == "Open"


def test_a_link_opened_by_someone_who_blocked_the_bot_at_once_leaves_no_conversation(monkeypatch):
    import asyncio
    from telegram.error import Forbidden
    bot = load(ANON, "bot")
    db = load(ANON, "db")
    db.init_db()
    guest = 4444

    async def nothing_to_refuse(*_args, **_kwargs):
        return None

    async def blocked(*_args, **_kwargs):
        raise Forbidden("Forbidden: bot was blocked by the user")

    monkeypatch.setattr(bot, "get_link_view", lambda token, follower: (INBOX_OWNER, False, False))
    monkeypatch.setattr(bot, "new_conversation_allowed", lambda user_id: 0)
    monkeypatch.setattr(bot, "refuse_new_work", nothing_to_refuse)
    update = SimpleNamespace(effective_user=SimpleNamespace(id=guest), effective_chat=SimpleNamespace(id=guest))
    context = SimpleNamespace(bot=SimpleNamespace(send_message=blocked), user_data={})
    asyncio.run(bot.start_follow_link(update, context, "token", "en"))
    assert db.get_routing_context(guest, guest)["active"] is None


# ── pack buttons, held pictures, speed ──

bot = load("sticker", "bot")
vs = load("sticker", "video_sticker")

CHAT = 10
PACKS = (("memes_by_bot", "Memes"), ("cats_by_bot", "Cats"), ("cats2_by_bot", "Cats"))


# ── Telegram, and the person ────────────────────────────────────────────────────────────────────

class FakeBot:
    def __init__(self, titles=None):
        self.sent, self.edits, self.retagged = [], [], []
        self._next = 1000
        self.titles = dict(titles or {})  # what Telegram says the packs are called

    async def send_message(self, chat_id, text, reply_markup=None, reply_parameters=None, **_):
        self._next += 1
        msg = Message(message_id=self._next, date=datetime.now(timezone.utc), chat=Chat(id=chat_id, type="private"),
                      text=text, from_user=User(id=1, first_name="Bot", is_bot=True))
        self.sent.append({"id": msg.message_id, "text": text, "markup": reply_markup,
                          "reply_to": getattr(reply_parameters, "message_id", None)})
        return msg

    async def edit_message_text(self, text=None, chat_id=None, message_id=None, reply_markup=None, **_):
        self.edits.append({"id": message_id, "text": text, "markup": reply_markup})
        return True

    async def answer_callback_query(self, *_a, **_k):
        return True

    async def set_sticker_emoji_list(self, sticker, emoji_list):
        self.retagged.append((sticker, list(emoji_list)))

    async def get_sticker_set(self, name, **_):
        if name in self.titles:
            return SimpleNamespace(title=self.titles[name], stickers=[SimpleNamespace(file_id="s", file_unique_id="u")])
        raise TelegramError("no network in tests")


class Context:
    def __init__(self, fake, **data):
        self.bot = fake
        self.user_data = {"_last_seen": time.time(), **data}
        self._chat_id = CHAT
        self.application = SimpleNamespace(update_queue=asyncio.Queue(), update_processor=None)


def editing(fake, title="Memes", pack="memes_by_bot"):
    return Context(fake, owner_id=CHAT, title=title, pack_created=True, target_pack=pack, sticker_count=0,
                   lang="en")


_ids = iter(range(1, 100000))


def _user():
    return User(id=CHAT, first_name="T", is_bot=False)


def message(fake, **content) -> Message:
    msg = Message(message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=CHAT, type="private"),
                  from_user=_user(), **content)
    msg.set_bot(fake)
    return msg


def update_of(msg) -> Update:
    update = Update(update_id=next(_ids), message=msg)
    update.set_bot(msg.get_bot())
    return update


def gif(fake):
    anim = Animation(file_id="a", file_unique_id="u", width=480, height=854, duration=6, mime_type="video/mp4")
    return update_of(message(fake, animation=anim,
                             document=Document(file_id="a", file_unique_id="u", mime_type="video/mp4")))


def photo(fake, file_id="p"):
    return update_of(message(fake, photo=[PhotoSize(file_id=file_id, file_unique_id=file_id + "u", width=9, height=9)]))


def text(fake, words, reply_to=None):
    return update_of(message(fake, text=words, reply_to_message=reply_to))


def tap(fake, data: str, on_id: int = 50) -> Update:
    on = Message(message_id=on_id, date=datetime.now(timezone.utc), chat=Chat(id=CHAT, type="private"), text="x",
                 from_user=User(id=1, first_name="Bot", is_bot=True))
    on.set_bot(fake)
    query = CallbackQuery(id="q", from_user=_user(), chat_instance="c", data=data, message=on)
    query.set_bot(fake)
    update = Update(update_id=next(_ids), callback_query=query)
    update.set_bot(fake)
    return update


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def packs_buttons(monkeypatch):
    """No database, no network: the packs above, every download gives b"raw"."""
    class Added(list):
        raw = b"raw"
    added = Added()
    store = [list(pack) for pack in PACKS]  # the bot's own record; renames land here

    async def english(*_a, **_k):
        return "en"

    async def nothing(*_a, **_k):
        return None

    async def fetched(*_a, **_k):
        return added.raw

    async def static(raw):
        return SimpleNamespace(format="static")

    async def add(context, user, sticker, *a, **k):
        if not context.user_data.get("pack_created"):
            context.user_data.update(target_pack="new_by_bot", pack_created=True)
        added.append(sticker)
        return f"sticker{len(added)}", len(added) + 10

    def set_title(name, title):
        for pack in store:
            if pack[0] == name:
                pack[1] = title

    def set_titles(changed):
        for name, title in changed.items():
            set_title(name, title)

    def access(name, user_id, *a):
        return ({"allowed": True, "owner_id": CHAT, "can_delete": True, "title": dict(map(tuple, store))[name]}
                if name in dict(map(tuple, store)) else None)

    monkeypatch.setattr(bot.i18n, "get_lang", english)
    monkeypatch.setattr(bot.sticker_ops, "download", fetched)
    monkeypatch.setattr(bot.sticker_ops, "static_sticker", static)
    monkeypatch.setattr(bot, "refuse_new_work", nothing)
    monkeypatch.setattr(bot, "record_error", lambda exc: None)
    monkeypatch.setattr(bot, "_add_input_sticker", add)
    monkeypatch.setattr(bot, "maybe_donation_nudge", nothing)
    monkeypatch.setattr(bot, "get_user_packs", lambda user_id: [tuple(pack) for pack in store])
    monkeypatch.setattr(bot, "shared_packs", lambda user_id: [])
    monkeypatch.setattr(bot, "get_pack_owner", lambda name: CHAT if name in dict(map(tuple, store)) else None)
    monkeypatch.setattr(bot, "get_pack_title", lambda name: dict(map(tuple, store)).get(name))
    monkeypatch.setattr(bot, "set_pack_title", set_title)
    monkeypatch.setattr(bot, "set_pack_titles", set_titles)
    monkeypatch.setattr(bot, "pack_access", access)
    monkeypatch.setattr(bot, "is_pack_public", lambda name: False)
    bot.sticker_ops._titles.clear()
    return added


def labels(markup):
    return [button.text for row in markup.keyboard for button in row] if hasattr(markup, "keyboard") else None


def answers_to_items(fake):
    return [s for s in fake.sent if s["text"].startswith("✅")]


# ── the pack buttons ────────────────────────────────────────────────────────────────────────────

def test_two_buttons_per_pack_and_a_repeated_title_is_numbered_oldest_first():
    kb = bot.pack_reply_keyboard(PACKS, "en")
    assert [[b.text for b in row] for row in kb.keyboard] == [
        ["✏️ Edit Memes", "👁 View Memes"],
        ["✏️ Edit Cats · 2", "👁 View Cats · 2"],
        ["✏️ Edit Cats", "👁 View Cats"],
        ["➕ New pack"],
    ]
    assert kb.is_persistent and kb.resize_keyboard
    newer = (("cats3_by_bot", "Cats"),) + PACKS  # a newer pack does not renumber the older ones
    names = {name: label for label, name in bot._pack_labels(newer)}
    assert names["cats2_by_bot"] == "Cats" and names["cats_by_bot"] == "Cats · 2"


def test_buttons_are_understood_in_every_language():
    assert bot._pack_button_action("✏️ Edit Cats · 2", PACKS) == ("edit", "cats_by_bot")
    assert bot._pack_button_action("👁 View Memes", PACKS) == ("view", "memes_by_bot")
    assert bot._pack_button_action("✏️ Изменить «Memes»", PACKS) == ("edit", "memes_by_bot")
    assert bot._pack_button_action("👁 Ko'rish: Cats", PACKS) == ("view", "cats2_by_bot")
    assert bot._pack_button_action("✏ Edit Memes", PACKS) == ("edit", "memes_by_bot")  # no variation selector
    assert bot._pack_button_action("✏️ Edit Dogs", PACKS) is None


def test_only_button_shaped_text_is_taken_for_a_button():
    looks = bot.PACK_BUTTON_TEXT.filter
    assert looks(SimpleNamespace(text="✏️ Edit Memes")) and looks(SimpleNamespace(text="👁 Открыть «Cats»"))
    for words in ("👁", "✏️", "✏️ Edit", "👁‍🗨 hello", "hello"):
        assert not looks(SimpleNamespace(text=words)), words


def test_a_pack_button_opens_that_pack(packs_buttons):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    assert run(bot.pack_button(text(fake, "✏️ Edit Cats · 2"), ctx)) == bot.EDITING
    assert ctx.user_data["target_pack"] == "cats_by_bot"
    status = fake.sent[-1]
    assert status["text"].startswith('📝 Editing "Cats"') and "/done" not in status["text"]
    assert labels(status["markup"])[:2] == ["✏️ Edit Memes", "👁 View Memes"]  # the buttons, up to date


def test_view_shows_the_pack_and_leaves_the_session_alone(packs_buttons):
    fake = FakeBot()
    ctx = editing(fake)
    assert run(bot.pack_button(text(fake, "👁 View Cats"), ctx)) is None
    assert fake.sent[-1]["text"] == "👁 “Cats”"
    assert fake.sent[-1]["markup"].inline_keyboard[0][0].url == "https://t.me/addstickers/cats2_by_bot"
    assert ctx.user_data["target_pack"] == "memes_by_bot"


def test_a_button_for_a_pack_that_is_gone(packs_buttons):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    assert run(bot.pack_button(text(fake, "✏️ Edit Deleted"), ctx)) is None
    assert fake.sent[-1]["text"] == bot.i18n.t("en", "pack_button_gone")
    assert labels(fake.sent[-1]["markup"])[0] == "✏️ Edit Memes"


def test_each_sticker_is_answered_as_a_reply_to_itself_with_the_buttons(packs_buttons):
    fake = FakeBot()
    ctx = editing(fake)
    first, second = photo(fake, "a"), photo(fake, "b")
    run(bot.receive_media(first, ctx))
    run(bot.receive_media(second, ctx))
    answers = answers_to_items(fake)
    assert [a["reply_to"] for a in answers] == [first.message.message_id, second.message.message_id]
    assert answers[1]["text"] == "✅ Added to “Memes” as #12 with 😭. Reply to this with an emoji to change it."
    assert labels(answers[1]["markup"])[0] == "✏️ Edit Memes"
    # A reply to either the picture or the answer stands for its sticker (sticker_ops), for retagging.
    assert bot.sticker_ops.sticker_of(SimpleNamespace(chat_id=CHAT, message_id=answers[0]["id"], sticker=None)) \
        == ("memes_by_bot", "sticker1")
    json.dumps(ctx.user_data)  # persistence can save the session


def test_reopening_the_open_pack_keeps_its_last_sticker(packs_buttons):
    fake = FakeBot()
    ctx = editing(fake)
    run(bot.receive_media(photo(fake), ctx))
    run(bot.pack_button(text(fake, "✏️ Edit Memes"), ctx))
    run(bot.maybe_emoji_override(text(fake, "🐶"), ctx))
    assert fake.retagged == [("sticker1", ["🐶"])]
    run(bot.pack_button(text(fake, "✏️ Edit Cats"), ctx))  # another pack: nothing to retag by plain emoji
    run(bot.maybe_emoji_override(text(fake, "🐱"), ctx))
    assert fake.sent[-1]["text"] == bot.i18n.t("en", "no_sticker_to_tag")


# ── held: sent with no pack open ────────────────────────────────────────────────────────────────

def test_pictures_with_no_pack_open_are_held_and_asked_about_once(packs_buttons):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    album = [photo(fake, f"p{i}") for i in range(3)]
    for item in album:
        run(bot.media_without_pack(item, ctx))
    questions = [s for s in fake.sent if "Which pack" in s["text"]]
    assert len(questions) == 1 and questions[0]["reply_to"] == album[0].message.message_id
    assert fake.edits[-1]["text"].startswith("Which pack should 3 item(s)")
    data = [b.callback_data for row in fake.edits[-1]["markup"].inline_keyboard for b in row]
    assert data[:3] == [f"hp:{bot.pack_ref(name)}" for name, _ in PACKS] and "hp-" in data
    json.dumps(ctx.user_data)

    state = run(bot.held_pack_chosen(tap(fake, f"hp:{bot.pack_ref('cats_by_bot')}"), ctx))
    assert state == bot.EDITING and len(packs_buttons) == 3 and bot.HELD_KEY not in ctx.user_data
    answers = [s for s in fake.sent if s["text"].startswith("✅ Added to “Cats”")]
    assert [a["reply_to"] for a in answers] == [m.message.message_id for m in album]


def test_held_too_long_is_not_added(packs_buttons):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    run(bot.media_without_pack(photo(fake), ctx))
    ctx.user_data[bot.HELD_KEY][0]["at"] = time.time() - bot.HOLD_SECONDS - 1
    run(bot.held_pack_chosen(tap(fake, "hp:memes_by_bot"), ctx))  # a full name still works
    assert not packs_buttons and fake.sent[-1]["text"] == bot.i18n.t("en", "held_expired")


def test_held_items_go_into_a_new_pack_once_it_is_named(packs_buttons):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    run(bot.media_without_pack(photo(fake), ctx))
    assert run(bot.held_new_pack(tap(fake, "hp+"), ctx)) == bot.TITLE
    assert bot.HELD_KEY in ctx.user_data
    assert run(bot.receive_title(text(fake, "Dogs"), ctx)) == bot.EDITING
    assert len(packs_buttons) == 1 and "✅ Added to “Dogs”" in fake.sent[-1]["text"]


def test_discard(packs_buttons, monkeypatch):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    run(bot.media_without_pack(photo(fake), ctx))
    run(bot.held_discard(tap(fake, "hp-"), ctx))
    assert bot.HELD_KEY not in ctx.user_data and not packs_buttons
    assert (fake.sent + fake.edits)[-1]["text"] == bot.i18n.t("en", "held_discarded")


def test_past_the_limit_an_item_is_refused_with_a_word(packs_buttons, monkeypatch):
    monkeypatch.setattr(bot, "HOLD_MAX", 2)
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    for name in ("a", "b", "c"):
        run(bot.media_without_pack(photo(fake, name), ctx))
    assert len(ctx.user_data[bot.HELD_KEY]) == 2
    assert fake.sent[-1]["text"] == bot.i18n.t("en", "held_full", n=2)


def test_a_held_sticker_already_in_the_pack_is_left_alone(packs_buttons, monkeypatch):
    async def in_it(*_a, **_k):
        return True
    monkeypatch.setattr(bot.sticker_ops, "in_pack", in_it)
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    ctx.user_data[bot.HELD_KEY] = [{"chat": CHAT, "msg": 5, "kind": "static", "file_id": "s", "set": "memes_by_bot",
                                    "uid": "u", "at": time.time()}]
    run(bot.held_pack_chosen(tap(fake, f"hp:{bot.pack_ref('memes_by_bot')}"), ctx))
    assert not packs_buttons and fake.sent[-1]["text"] == bot.i18n.t("en", "held_already_in_pack", title="Memes")


def test_a_held_item_that_fails_is_answered_and_the_rest_still_go_in(packs_buttons, monkeypatch):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    for name in ("good1", "bad", "good2"):
        run(bot.media_without_pack(photo(fake, name), ctx))
    real = bot._add_static_item

    async def picky(update, context, lang, item):
        if item["file_id"] == "bad":
            raise RuntimeError("Telegram hiccup")
        return await real(update, context, lang, item)
    monkeypatch.setattr(bot, "_add_static_item", picky)
    run(bot.held_pack_chosen(tap(fake, f"hp:{bot.pack_ref('memes_by_bot')}"), ctx))
    texts = [s["text"] for s in fake.sent]
    assert len(packs_buttons) == 2 and any("Not added" in t for t in texts)


def test_a_dropped_session_holds_the_picture_instead_of_failing(packs_buttons):
    """The conversation still in EDITING, its state pruned: a picture is held and asked about."""
    fake = FakeBot()
    ctx = Context(fake, lang="en")  # no owner_id: pruned
    assert run(bot._needs_session(bot.receive_media)(photo(fake), ctx)) == ConversationHandler.END
    assert len(ctx.user_data[bot.HELD_KEY]) == 1 and "Which pack" in fake.sent[-1]["text"]
    assert run(bot._needs_session(bot.maybe_emoji_override)(text(fake, "😀"), ctx)) == ConversationHandler.END
    assert fake.sent[-1]["text"] == bot.i18n.t("en", "session_lost")


def test_a_new_session_keeps_what_has_to_outlive_one():
    ctx = SimpleNamespace(user_data={"lang": "uz", "_last_seen": 5, bot.HELD_KEY: [1], bot.KB_TITLES: {"a": "A"},
                                     "target_pack": "x", "status": {}, "rename_pack": "y"})
    bot._fresh_session(ctx, {"mode": "new"})
    assert ctx.user_data == {"lang": "uz", "_last_seen": 5, bot.HELD_KEY: [1], bot.KB_TITLES: {"a": "A"},
                             "mode": "new"}


# ── the status message ──────────────────────────────────────────────────────────────────────────

def test_the_editing_line_is_sent_again_when_no_connection_was_made(packs_buttons, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(bot.asyncio, "sleep", lambda seconds: real_sleep(0))
    fake = FakeBot()
    real_send, failures = fake.send_message, [NetworkError("httpx.ConnectError: ")]

    async def flaky(chat_id, text, **kwargs):
        if failures:
            raise failures.pop()
        return await real_send(chat_id, text, **kwargs)
    fake.send_message = flaky
    ctx = Context(fake, lang="en")
    assert run(bot.pack_button(text(fake, "✏️ Edit Memes"), ctx)) == bot.EDITING
    assert fake.sent[-1]["text"].startswith('📝 Editing "Memes"') and bot.STATUS_KEY in ctx.user_data


def test_a_pack_that_cannot_be_opened_reaches_the_error_handler_instead_of_silence(packs_buttons):
    from telegram.error import BadRequest
    fake = FakeBot()

    async def refused(chat_id, text, **kwargs):
        raise BadRequest("Bad Request: something Telegram did not like")
    fake.send_message = refused
    ctx = Context(fake, lang="en")
    with pytest.raises(BadRequest):  # error_handler tells the person (FM-CRASH)
        run(bot.pack_button(text(fake, "✏️ Edit Memes"), ctx))


def test_cancel_while_editing_says_it_once(packs_buttons):
    fake = FakeBot()
    ctx = editing(fake)
    ctx.user_data[bot.STATUS_KEY] = {"chat_id": CHAT, "message_id": 5, "watermark": 0}
    before = len(fake.sent) + len(fake.edits)
    stopped, pack_stopped = run(bot._apply_cancel(text(fake, "/cancel"), ctx, "en", ["editing"]))
    assert pack_stopped and len(fake.sent) + len(fake.edits) == before  # finish_cancel's line is the only one


# ── renamed in Telegram; the buttons come back ──────────────────────────────────────────────────

def test_a_pack_renamed_in_telegram_is_called_by_its_new_name(packs_buttons):
    fake = FakeBot(titles={"memes_by_bot": "Renamed"})
    ctx = Context(fake, lang="en")
    ctx.user_data[bot.KB_TITLES] = {"memes_by_bot": "Memes"}  # the buttons on screen say Memes
    assert run(bot.pack_button(text(fake, "✏️ Edit Memes"), ctx)) == bot.EDITING
    status = fake.sent[-1]
    assert status["text"].startswith('📝 Editing "Renamed"')
    assert labels(status["markup"])[:2] == ["✏️ Edit Renamed", "👁 View Renamed"]
    run(bot.receive_media(photo(fake), ctx))
    assert "“Renamed”" in answers_to_items(fake)[-1]["text"]


def test_view_says_the_new_name(packs_buttons):
    fake = FakeBot(titles={"cats2_by_bot": "Kittens"})
    ctx = Context(fake, lang="en")
    ctx.user_data[bot.KB_TITLES] = {"cats2_by_bot": "Cats"}
    run(bot.pack_button(text(fake, "👁 View Cats"), ctx))
    assert fake.sent[-1]["text"] == "👁 “Kittens”"


def test_a_sticker_added_brings_the_name_telegram_has(packs_buttons):
    """The pack is read back after every sticker anyway (sticker_ops.last_sticker); its title comes along."""
    fake = FakeBot()
    ctx = editing(fake)
    bot.sticker_ops._note_title("memes_by_bot", "Renamed")
    run(bot.receive_media(photo(fake), ctx))
    assert ctx.user_data["title"] == "Renamed" and "“Renamed”" in answers_to_items(fake)[-1]["text"]
    assert dict(bot.get_user_packs(CHAT))["memes_by_bot"] == "Renamed"


def test_the_buttons_come_back_with_plain_answers(packs_buttons):
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    run(bot.unrecognized_message(text(fake, "j"), ctx))
    assert labels(fake.sent[-1]["markup"])[0] == "✏️ Edit Memes"
    run(bot.cancel_command(text(fake, "/cancel"), ctx))  # nothing pending: "Nothing to cancel"
    assert fake.sent[-1]["text"] == bot.i18n.t("en", "cancel_nothing")
    assert labels(fake.sent[-1]["markup"])[0] == "✏️ Edit Memes"  # not ReplyKeyboardRemove
    run(bot.unrecognized_message(text(fake, "😀"), ctx))  # emoji with no pack open: how to retag
    assert fake.sent[-1]["text"] == bot.i18n.t("en", "no_sticker_to_tag")


def test_done_is_off_the_menus_and_out_of_the_help():
    assert "done" not in [command.command for command in bot.BOT_COMMANDS]
    for lang in ("uz", "ru"):
        assert "done" not in bot.i18n.COMMAND_MENU[lang]
    for lang in ("en", "uz", "ru"):
        assert "/done" not in bot.i18n.t(lang, "help_text") and "/done" not in bot.i18n.t(lang, "help_brief")
        assert "✏️" in bot.i18n.t(lang, "help_text")


def test_every_language_has_the_new_words():
    keys = ("btn_kb_edit", "btn_kb_view", "pack_view", "packs_keyboard_note", "pack_button_gone", "held_offer",
            "btn_held_discard", "held_expired", "held_discarded", "held_full", "held_already_in_pack",
            "video_too_long", "video_too_long_no_speed", "video_too_heavy", "video_too_heavy_last",
            "video_too_long_trim", "video_too_long_only_trim", "video_too_heavy_last_trim", "btn_trim",
            *load("sticker", "trim_app").PAGE_TEXTS, "btn_speed_fit", "btn_speed", "btn_lower_res", "btn_lower_fps", "btn_skip_clip", "video_fit_expired",
            "video_fit_skipped", "fit_lower_res", "fit_lower_fps", "session_lost", "sticker_added_to_fit",
            "sticker_added_unnumbered_fit")
    for lang in ("en", "uz", "ru"):
        for key in keys:
            assert bot.i18n.t(lang, key, title="T", emoji="😭", how="2×", n=2, minutes=10, seconds="6.4",
                              limit=3, speed="2", longest="12", kb=256, fps=15) != key, (lang, key)


# ── within Telegram's 64 bytes ──────────────────────────────────────────────────────────────────

LONG = "a" * 30 + "_0123456789_by_Personal_Sticker_Creator_bot"  # longer than any real pack name


def _data(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


def test_every_pack_button_fits_64_bytes_even_for_the_longest_name(packs_buttons, monkeypatch):
    long_packs = [(LONG, "A long one")] + list(PACKS)
    monkeypatch.setattr(bot, "get_user_packs", lambda user_id: long_packs)
    monkeypatch.setattr(bot, "shared_packs", lambda user_id: [(LONG + "x", "Shared")])
    monkeypatch.setattr(bot, "get_pack_owner", lambda name: CHAT)
    monkeypatch.setattr(bot, "get_pack_title", lambda name: "A long one")
    markups = [bot.packs_keyboard(long_packs, "en", [(LONG + "x", "Shared")]), bot.pack_detail_keyboard(LONG, "en")]
    fake = FakeBot()
    ctx = Context(fake, lang="en")
    ref = bot.pack_ref(LONG)
    for data, handler in ((f"packdel:{ref}", bot.delete_pack_start), (f"packdelconfirm1:{ref}", bot.delete_pack_confirm1)):
        before = len(fake.sent) + len(fake.edits)
        run(handler(tap(fake, data), ctx))
        shown = (fake.sent + fake.edits)[before:]
        assert shown, f"{data}: nothing shown"
        markups += [s["markup"] for s in shown if s["markup"] is not None]
    run(bot.media_without_pack(photo(fake), ctx))
    markups.append(fake.sent[-1]["markup"])
    for markup in markups:
        for data in _data(markup):
            assert len(data.encode()) <= 64, data


def test_a_button_drawn_with_the_full_name_still_works(packs_buttons):
    assert run(bot._pack_of(CHAT, "cats_by_bot")) == "cats_by_bot"
    assert run(bot._pack_of(CHAT, bot.pack_ref("cats_by_bot"))) == "cats_by_bot"
    assert run(bot._pack_of(CHAT, bot.pack_ref("someone_elses_by_bot"))) is None
    fake = FakeBot()
    run(bot.pack_detail(tap(fake, "packopen:memes_by_bot"), Context(fake, lang="en")))
    assert (fake.sent + fake.edits)[-1]["text"]


# ── a clip that does not fit ────────────────────────────────────────────────────────────────────

def clip(seconds: float, noisy: bool = False, size: str = "480x854") -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "c.gif" if not noisy else "c.mp4")
        source = (f"nullsrc=s={size}:d={seconds},geq=random(1)*255:128:128" if noisy
                  else f"testsrc=s={size}:d={seconds}:r=15")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", source, "-r", "30", out], check=True)
        return Path(out).read_bytes()


def probe(webm: bytes) -> dict:
    with tempfile.NamedTemporaryFile(suffix=".webm") as f:
        f.write(webm)
        f.flush()
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "format=duration:stream=width,height,codec_name", "-of", "json", f.name],
                             capture_output=True, text=True).stdout
    data = json.loads(out)
    stream = data["streams"][0]
    return {"duration": float(data["format"]["duration"]), "w": stream["width"], "h": stream["height"],
            "codec": stream["codec_name"], "bytes": len(webm)}


def test_speeds():
    assert vs.speed_choices(3.0) == [] and vs.speed_choices(2.0) == []  # fits already
    assert vs.speed_choices(3.2) == [1.1, 1.5, 2.0]  # the least change first
    assert vs.speed_choices(6.4) == [2.2, 3.0, 4.0]
    assert vs.speed_choices(6.0) == [2.0, 3.0, 4.0]
    assert vs.speed_choices(4.4) == [1.5, 2.0, 3.0]  # 1.4666 -> 1.5, and 1.5 is not offered twice
    assert vs.speed_choices(11.9) == [4.0]
    assert vs.speed_choices(57.0) == []  # never 19x
    for d in (3.1, 4.4, 6.4, 7.77, 11.9):
        for speed in vs.speed_choices(d):
            assert d / speed <= vs.MAX_DURATION_S + 1e-9 and speed <= vs.MAX_SPEED


def test_a_long_gif_is_measured_and_sped_up_whole():
    raw = clip(6.4)
    assert vs.clip_duration(raw) == pytest.approx(6.4, abs=0.15)
    out = probe(vs.to_video_sticker_webm(raw, "en", speed=vs.fit_speed(vs.clip_duration(raw))))
    assert out["codec"] == "vp9" and max(out["w"], out["h"]) == 512 and out["bytes"] <= vs.MAX_BYTES
    assert 2.7 <= out["duration"] <= 3.05


def test_too_heavy_is_its_own_error():
    raw = clip(3, noisy=True, size="512x512")
    with pytest.raises(vs.TooBig):
        vs.to_video_sticker_webm(raw, "en")


def test_a_long_gif_is_offered_speeds_and_a_tap_adds_it(packs_buttons):
    packs_buttons.raw = clip(6.4)
    fake = FakeBot()
    ctx = editing(fake)
    update = gif(fake)
    run(bot.receive_video_media(update, ctx))
    assert not packs_buttons, "it was added cut short, as before"
    offer = fake.sent[-1]
    assert offer["reply_to"] == update.message.message_id and "6.4 s" in offer["text"] and "3 s" in offer["text"]
    data = _data(offer["markup"])
    assert [d.rsplit(":", 1)[1] for d in data] == ["s2.2", "s3", "s4", "x"]
    assert all(len(d.encode()) <= 64 for d in data)
    json.dumps(ctx.user_data)
    assert ctx.user_data["batch_failed"] == 0  # waiting is not failing

    run(bot.video_fit_chosen(tap(fake, data[0], on_id=offer["id"]), ctx))
    assert len(packs_buttons) == 1 and ctx.user_data["sticker_count"] == 1
    sticker = packs_buttons[0].sticker
    assert probe(getattr(sticker, "input_file_content", sticker))["duration"] <= 3.05
    assert fake.edits[-1]["id"] == offer["id"]
    assert fake.edits[-1]["text"] == bot.i18n.t("en", "sticker_added_to_fit", title="Memes", n=11, emoji="😭",
                                                how="2.2×")
    run(bot.video_fit_chosen(tap(fake, data[1], on_id=offer["id"]), ctx))  # the same offer again
    assert len(packs_buttons) == 1


def test_skip(packs_buttons):
    packs_buttons.raw = clip(6.4)
    fake = FakeBot()
    ctx = editing(fake)
    run(bot.receive_video_media(gif(fake), ctx))
    offer = fake.sent[-1]
    run(bot.video_fit_chosen(tap(fake, _data(offer["markup"])[-1], on_id=offer["id"]), ctx))
    assert not packs_buttons and fake.edits[-1]["text"] == bot.i18n.t("en", "video_fit_skipped")


def test_too_heavy_offers_resolution_then_frame_rate_then_trim(packs_buttons, monkeypatch):
    packs_buttons.raw = clip(2.5)
    calls = []

    async def heavy(raw, lang, speed=1.0, low_detail=False, low_fps=False, cut=None):
        calls.append((speed, low_detail, low_fps))
        raise vs.TooBig("too big")
    monkeypatch.setattr(bot.sticker_ops, "video_sticker", heavy)
    fake = FakeBot()
    ctx = editing(fake)
    run(bot.receive_video_media(gif(fake), ctx))
    converting = fake.sent[-1]
    assert converting["text"] == bot.i18n.t("en", "converting_video") and converting["markup"] is None
    offer = fake.edits[-1]  # the same answer, now the choices
    assert offer["id"] == converting["id"]
    assert [d.rsplit(":", 1)[1] for d in _data(offer["markup"])] == ["res", "fps", "x"]
    assert "Lower resolution (recommended)" in offer["markup"].inline_keyboard[0][0].text
    run(bot.video_fit_chosen(tap(fake, _data(offer["markup"])[0], on_id=offer["id"]), ctx))
    assert calls[-1] == (1.0, True, False)
    data = _data(fake.edits[-1]["markup"])
    assert [d.rsplit(":", 1)[1] for d in data] == ["fps", "x"]
    run(bot.video_fit_chosen(tap(fake, data[0], on_id=offer["id"]), ctx))
    assert calls[-1] == (1.0, True, True)
    assert fake.edits[-1]["text"] == bot.i18n.t("en", "video_too_heavy_last", kb=256)
    assert fake.edits[-1]["markup"] is None and not packs_buttons


def test_a_short_gif_goes_straight_in(packs_buttons):
    packs_buttons.raw = clip(2.0)
    fake = FakeBot()
    ctx = editing(fake)
    update = gif(fake)
    run(bot.receive_video_media(update, ctx))
    assert len(packs_buttons) == 1
    answer = fake.sent[-1]
    assert answer["reply_to"] == update.message.message_id and fake.edits[-1]["id"] == answer["id"]
    assert fake.edits[-1]["text"] == bot.i18n.t("en", "sticker_added_to", title="Memes", n=11, emoji="😭")


def test_a_choice_whose_clip_is_gone_is_answered_and_adds_nothing(packs_buttons):
    fake = FakeBot()
    assert run(bot.video_fit_chosen(tap(fake, "vfit:abcd:s2"), editing(fake))) == bot.EDITING  # no such offer
    run(bot.video_fit_stale(tap(fake, "vfit:abcd:s2"), Context(fake, lang="en")))  # after the session
    assert not packs_buttons


# ── the trim page ──
trim_app = load("sticker", "trim_app")
mini_app = load("sticker", "mini_app")


def signed(token="1:x", user_id=CHAT, age=0, **more):
    fields = {"auth_date": str(int(time.time()) - age), "user": json.dumps({"id": user_id, "first_name": "T"}), **more}
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    lines = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    return urlencode({**fields, "hash": hmac.new(secret, lines.encode(), hashlib.sha256).hexdigest()})


def test_only_telegram_can_say_who_opened_the_page():
    assert mini_app.signed_in(signed(), "1:x").id == CHAT
    assert mini_app.signed_in(signed(), "2:y") is None and mini_app.signed_in("", "1:x") is None
    assert mini_app.signed_in(signed(age=90000), "1:x") is None
    assert mini_app.signed_in(signed().replace("first_name", "last_name"), "1:x") is None


def test_a_part_must_fit():
    assert trim_app.checked_cut("4", "7") == [4, 7] and trim_app.checked_cut(0, 12) == [0, 12]
    for start, end in ((0, 12.5), (3, 3.1), (5, 2), (-1, 2), ("nan", 3), (0, "inf"), (None, 3), ("x", 3)):
        assert trim_app.checked_cut(start, end) is None, (start, end)


def test_a_clip_is_trimmed_on_the_page_and_added(packs_buttons, monkeypatch):
    packs_buttons.raw = clip(20)
    fake = FakeBot()
    fake.token = "1:x"
    ctx = editing(fake)
    ctx.application.bot, ctx.application.user_data = fake, {CHAT: ctx.user_data}
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setenv("MINI_APP_URL", "https://trim.example")
    monkeypatch.setattr(mini_app, "PORT", port)
    monkeypatch.setattr(mini_app, "HOST", "127.0.0.1")

    async def through():
        await trim_app.start(ctx.application, bot.VIDEO_FIT_KEY)
        await bot.receive_video_media(gif(fake), ctx)
        offer = fake.sent[-1]
        first = offer["markup"].inline_keyboard[0][0]
        assert offer["text"] == bot.i18n.t("en", "video_too_long_only_trim", seconds="20.0", limit=3)
        page = urlsplit(first.web_app.url)
        token = parse_qs(page.query)["clip"][0]
        json.dumps(ctx.user_data)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=60) as web:
            shown = await web.get(f"{page.path}?{page.query}")
            assert shown.status_code == 200 and "__" not in shown.text
            assert "frame-ancestors" in shown.headers["Content-Security-Policy"]

            async def ask(what, who, **body):
                return await web.post(f"/trim/{what}", json={"clip": token, **body},
                                      headers={"Authorization": f"tma {who}"})
            assert (await ask("open", signed("2:y"))).status_code == 401
            assert (await ask("open", signed(user_id=11))).status_code == 410  # somebody else's clip
            found = (await ask("open", signed())).json()
            assert found["duration"] == pytest.approx(20, abs=0.2) and found["tiles"] == 20
            part = await web.get(found["video"], headers={"Range": "bytes=0-99"})
            assert part.status_code == 206 and len(part.content) == 100
            assert (await web.get(found["strip"])).content[:2] == b"\xff\xd8"
            assert (await web.get("/trim/other/clip.mp4")).status_code == 404
            assert (await ask("make", signed(), start=0, end=19)).status_code == 400
            assert (await ask("make", signed(), start=10, end=16)).json() == {"ok": True}
            assert (await ask("make", signed(), start=1, end=2)).json() == {"ok": True}  # a second tap
            assert (await web.get(found["video"])).status_code == 404
        assert ctx.application.update_queue.qsize() == 1
        await bot.video_fit_chosen(ctx.application.update_queue.get_nowait(), ctx)
        await trim_app.stop()
        assert trim_app.button("en", CHAT, token) is None
    run(through())
    sticker = packs_buttons[0].sticker
    assert 2.9 <= probe(getattr(sticker, "input_file_content", sticker))["duration"] <= 3.05
    assert "(✂️ 0:10.0–0:16.0, 2×)" in fake.edits[-1]["text"]


def test_a_clip_other_apps_cannot_play_is_made_playable():
    webm = vs.to_video_sticker_webm(clip(2.0), "en")
    made = trim_app.prepare(webm)
    try:
        assert probe((Path(made.folder) / "clip.mp4").read_bytes())["codec"] == "h264"
        assert sorted(os.listdir(made.folder)) == ["clip.mp4", "strip.jpg"]
    finally:
        shutil.rmtree(made.folder)


# ── a run of stickers ──


def _message_run(update_id: int, user_id: int = 7, **media) -> Update:
    chat = Chat(id=user_id, type="private")
    msg = Message(message_id=update_id, date=datetime.now(timezone.utc), chat=chat,
                  from_user=User(id=user_id, first_name="T", is_bot=False), **media)
    return Update(update_id=update_id, message=msg)


def photo_run(update_id: int, user_id: int = 7) -> Update:
    return _message_run(update_id, user_id, photo=[PhotoSize(file_id="f", file_unique_id="u", width=9, height=9)])


def image_file(update_id: int, user_id: int = 7) -> Update:
    return _message_run(update_id, user_id, document=Document(file_id="d", file_unique_id="v", mime_type="image/jpeg",
                                                          file_name="downloadgram_org_1.jpg"))


def words(update_id: int, user_id: int = 7) -> Update:
    return _message_run(update_id, user_id, text="😎")


class Queue:
    """python-telegram-bot's own queue, for a bot with the per-person processor switched off."""

    def __init__(self, *waiting):
        self.update_queue = asyncio.Queue()
        self.update_processor = SimpleNamespace()
        for item in waiting:
            self.update_queue.put_nowait(item)

    def take(self):
        return self.update_queue.get_nowait()


def test_the_per_person_queue_lists_who_waits():
    features = load(STICKER, "shared_features")

    async def scenario():
        processor = features.PerUserUpdateProcessor()
        gate = asyncio.Event()
        updates = [photo_run(n) for n in range(3)]

        async def work():
            await gate.wait()

        tasks = [asyncio.create_task(processor.do_process_update(u, work())) for u in updates]
        await asyncio.sleep(0)
        during = processor.waiting(("user", 7))
        app = SimpleNamespace(update_processor=processor)
        seen = features.waiting_updates(app, updates[0])
        gate.set()
        await asyncio.gather(*tasks)
        return updates, during, seen, processor.waiting(("user", 7)), processor._waiting

    updates, during, seen, after, left = asyncio.run(scenario())
    assert during == updates[1:] and seen == updates[1:]
    assert after == [] and left == {}


def test_queued_items_counts_this_chats_pictures_only():
    bot = load(STICKER, "bot")
    features = load(STICKER, "shared_features")
    processor = features.PerUserUpdateProcessor()
    processor._waiting[("user", 7)] = [image_file(2), words(3), photo_run(4)]
    context = SimpleNamespace(application=SimpleNamespace(update_processor=processor))
    assert bot._queued_items(context, photo_run(1)) == 2
    assert bot._queued_items(context, photo_run(1, user_id=8)) == 0
    # With the processor switched off: python-telegram-bot's queue, as.
    context = SimpleNamespace(application=Queue(photo_run(2), words(3), photo_run(4, user_id=8)))
    assert bot._queued_items(context, photo_run(1)) == 1


@pytest.fixture()
def adding(monkeypatch):
    bot = load(STICKER, "bot")
    numbers, replies, broken = iter(range(1, 100)), [], set()

    async def add(context, user, sticker):
        if sticker in broken:
            raise RuntimeError("STICKERSET_INVALID")
        n = next(numbers)
        return f"file{n}", n + 10

    async def send_message(chat_id, text, **kwargs):
        replies.append(text)
        return SimpleNamespace(chat_id=chat_id, message_id=len(replies) + 100)

    async def no_buttons(*args, **kwargs):
        return None

    monkeypatch.setattr(bot, "_add_input_sticker", add)
    monkeypatch.setattr(bot, "_pack_keyboard_for", no_buttons)
    monkeypatch.setattr(bot, "record_error", lambda exc: None)
    bot.replies, bot.broken = replies, broken

    def step(context, update, sticker="ok"):
        """One picture through _batch_item and _add_and_confirm, its reply recorded."""
        item = {"chat": 7, "msg": update.update_id, "kind": "static", "file_id": "f", "set": None, "uid": None,
                "at": time.time()}

        async def inner(update_, context_):
            await bot._add_and_confirm(update_, context_, "en", sticker, item)
            return bot.EDITING

        context.bot = SimpleNamespace(send_message=send_message)
        msg = SimpleNamespace(chat_id=7, message_id=update.update_id)
        wrapped = SimpleNamespace(update_id=update.update_id, message=msg, effective_chat=update.effective_chat,
                                  effective_user=update.effective_user)
        return asyncio.run(bot._batch_item(wrapped, context, inner))

    bot.step = step
    return bot


def session(application) -> SimpleNamespace:
    return SimpleNamespace(application=application, bot=None, user_data={
        "target_pack": "memes_by_bot", "title": "Memes", "sticker_count": 0, "nudge_counted": True})


def test_each_reply_counts_the_run(adding):
    bot = adding
    app = Queue(image_file(2), image_file(3))
    context = session(app)
    bot.step(context, image_file(1))
    assert bot.replies[-1].startswith("✅ Added to “Memes” as #11") and bot.replies[-1].endswith("\n⏳ 1/3")
    app.take()
    bot.step(context, image_file(2))
    assert bot.replies[-1].endswith("\n⏳ 2/3")
    app.take()
    bot.step(context, image_file(3))
    assert bot.replies[-1].endswith("\n✅ 3/3")
    assert context.user_data["batch_open"] is False and context.user_data["sticker_count"] == 3


def test_a_failure_is_counted_and_said_at_the_end(adding):
    bot = adding
    app = Queue(photo_run(2), photo_run(3))
    context = session(app)
    bot.step(context, photo_run(1))
    app.take()
    bot.broken.add("bad")
    bot.step(context, photo_run(2), sticker="bad")
    # Before the error, whose problem code stays the last line.
    assert bot.replies[-1].startswith("⏳ 2/3\n")
    app.take()
    bot.step(context, photo_run(3))
    assert bot.replies[-1].endswith("\n⚠️ 3/3 — 1 not added")


def test_a_single_picture_has_no_count_and_a_question_is_no_failure(adding):
    bot = adding
    context = session(Queue())
    bot.step(context, photo_run(1))
    assert "/" not in bot.replies[-1].splitlines()[-1]
    app = Queue(photo_run(2))
    context = session(app)

    async def asks(update, context_):
        context_.user_data["batch_handled"] = True  # _sticker_already_in_pack's question
        return bot.EDITING

    asyncio.run(bot._batch_item(photo_run(1), context, asks))
    app.take()
    bot.step(context, photo_run(2))
    assert bot.replies[-1].endswith("\n✅ 2/2")


def test_done_forgets_the_run():
    bot = load(STICKER, "bot")
    context = SimpleNamespace(bot=None, user_data={key: 1 for key in bot.BATCH_KEYS})
    asyncio.run(bot._end_status(context, "done"))
    assert not any(key in context.user_data for key in bot.BATCH_KEYS)


def test_every_language_has_the_closing_line():
    i18n = load(STICKER, "i18n")
    for lang in ("en", "uz", "ru"):
        text = i18n.t(lang, "batch_not_added", done=7, total=7, failed=2)
        assert text.startswith("⚠️ 7/7 — ") and "2" in text


def test_gift_reaches_bots_from_2_1_1_and_the_nightly_name():
    manager = load("manager", "bot")
    assert manager._too_old_for("2.1.3", "gift") is None
    assert manager._too_old_for("2.1.1", "gift") is None
    assert manager._too_old_for("2.1.0", "gift") is not None
    assert "/problems → /nightly (its name from 1.7.0 to 2.1.2)" in manager.HELP


# ── Telegram's limits and hiccups ──


class FakeFile:
    def __init__(self, bot):
        self.bot = bot

    async def download_as_bytearray(self):
        return await self.bot.step("download", bytearray(b"raw"))


class FakeBot_limits:
    """Telegram, scripted: each method's answers come from `script[method]`, in order."""

    def __init__(self, **script):
        self.script = {method: list(answers) for method, answers in script.items()}
        self.calls = []

    async def step(self, method, default=None, **kwargs):
        self.calls.append((method, kwargs))
        answers = self.script.get(method)
        answer = answers.pop(0) if answers else default
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def count(self, method):
        return sum(1 for called, _ in self.calls if called == method)

    async def get_file(self, file_id):
        return await self.step("get_file", FakeFile(self), file_id=file_id)

    async def create_new_sticker_set(self, **kwargs):
        return await self.step("create_new_sticker_set", True, **kwargs)

    async def add_sticker_to_set(self, **kwargs):
        return await self.step("add_sticker_to_set", True, **kwargs)

    async def get_sticker_set(self, name, **kwargs):
        stickers = [SimpleNamespace(file_id="s1", file_unique_id="u1"),
                    SimpleNamespace(file_id="s2", file_unique_id="u2")]
        return await self.step("get_sticker_set", SimpleNamespace(stickers=stickers), name=name)


@pytest.fixture()
def ops(monkeypatch):
    module = load(STICKER, "sticker_ops")
    slept = []

    async def no_wait(seconds):
        slept.append(seconds)

    monkeypatch.setattr(module.asyncio, "sleep", no_wait)
    module.slept = slept
    return module


def test_a_flood_wait_is_waited_out_and_the_call_made_again(ops):
    fake = FakeBot_limits(add_sticker_to_set=[RetryAfter(10)])
    assert asyncio.run(ops.add_to_pack(fake, 7, "p_by_b", "sticker")) == ("s2", 2)
    assert fake.count("add_sticker_to_set") == 2 and ops.slept == [10.5]


def test_a_long_flood_wait_is_not_waited(ops):
    fake = FakeBot_limits(add_sticker_to_set=[RetryAfter(120)])
    with pytest.raises(RetryAfter):
        asyncio.run(ops.add_to_pack(fake, 7, "p_by_b", "sticker"))
    assert fake.count("add_sticker_to_set") == 1 and ops.slept == []


def test_flood_waits_are_capped(ops):
    fake = FakeBot_limits(add_sticker_to_set=[RetryAfter(5)] * 5)
    with pytest.raises(RetryAfter):
        asyncio.run(ops.add_to_pack(fake, 7, "p_by_b", "sticker"))
    assert fake.count("add_sticker_to_set") == ops.TELEGRAM_TRIES == 3 and len(ops.slept) == 2


def test_a_wait_reads_as_seconds_either_way(ops):
    assert ops.retry_after_seconds(SimpleNamespace(retry_after=timedelta(seconds=7))) == 7
    assert ops.retry_after_seconds(SimpleNamespace(retry_after=3)) == 3
    assert ops.retry_after_seconds(SimpleNamespace(retry_after=None)) > ops.FLOOD_WAIT_MAX


def test_an_add_is_never_repeated_after_a_timeout(ops):
    fake = FakeBot_limits(add_sticker_to_set=[TimedOut()])
    with pytest.raises(TimedOut):
        asyncio.run(ops.add_to_pack(fake, 7, "p_by_b", "sticker"))
    assert fake.count("add_sticker_to_set") == 1


def test_a_download_is_tried_again_after_a_timeout_or_a_dropped_connection(ops):
    fake = FakeBot_limits(get_file=[TimedOut()], download=[NetworkError("Bad Gateway")])
    assert asyncio.run(ops.download(fake, "f")) == b"raw"
    assert fake.count("get_file") == 2 and fake.count("download") == 2


def test_a_refused_download_is_not_tried_again(ops):
    fake = FakeBot_limits(get_file=[BadRequest("File is too big")])
    with pytest.raises(BadRequest):
        asyncio.run(ops.download(fake, "f"))
    assert fake.count("get_file") == 1


def test_a_file_past_the_bot_limit_is_its_own_refusal(ops):
    fake = FakeBot_limits(get_file=[BadRequest("File is too big")])
    with pytest.raises(ops.TooBigToFetch):
        asyncio.run(ops.download(fake, "f"))
    assert fake.count("get_file") == 1
    fake = FakeBot_limits(get_file=[BadRequest("Wrong file_id specified")])
    with pytest.raises(BadRequest) as raised:
        asyncio.run(ops.download(fake, "f"))
    assert not isinstance(raised.value, ops.TooBigToFetch)


def test_a_pack_that_cannot_be_read_back_leaves_no_number(ops):
    fake = FakeBot_limits(get_sticker_set=[TimedOut()] * 5)
    assert asyncio.run(ops.add_to_pack(fake, 7, "p_by_b", "sticker")) == (None, None)
    assert fake.count("add_sticker_to_set") == 1 and fake.count("get_sticker_set") == 3
    assert ops.added_text("en", "Memes", None, "😭") == "✅ Added to “Memes” with 😭."
    ops.remember(7, 987654, "p_by_b", None)  # a message id no other test uses: the memory is shared
    assert ops.sticker_of(SimpleNamespace(chat_id=7, message_id=987654, sticker=None)) is None


def test_every_language_says_an_unnumbered_add():
    i18n = load(STICKER, "i18n")
    for lang in ("en", "uz", "ru"):
        text = i18n.t(lang, "sticker_added_unnumbered", title="Memes", emoji="😭")
        assert text.startswith("✅") and "Memes" in text and "😭" in text


@pytest.fixture()
def bot_limits(monkeypatch, ops):
    module = load(STICKER, "bot")
    packs, replies = [], []

    async def english(*_a, **_k):
        return "en"

    monkeypatch.setattr(module.i18n, "get_lang", english)
    monkeypatch.setattr(module, "add_pack", lambda *args: packs.append(args))
    monkeypatch.setattr(module, "record_error", lambda exc: None)
    module.packs, module.replies, module.slept = packs, replies, ops.slept
    return module


def new_pack_context(fake):
    return SimpleNamespace(bot=fake, user_data={"owner_id": 7, "title": "Memes", "pack_created": False})


def test_a_new_pack_whose_name_is_refused_gets_another(bot_limits):
    fake = FakeBot_limits(create_new_sticker_set=[BadRequest("Shortname_occupy_failed")])
    context = new_pack_context(fake)
    user = SimpleNamespace(id=7, username="t", full_name="T")
    assert asyncio.run(bot_limits._add_input_sticker(context, user, "sticker")) == ("s2", 2)
    names = [kwargs["name"] for called, kwargs in fake.calls if called == "create_new_sticker_set"]
    assert len(names) == 2 and names[0] != names[1]
    assert context.user_data["target_pack"] == names[1] and bot_limits.packs[0][1] == names[1]


def test_a_name_refused_every_time_fails_after_three(bot_limits):
    fake = FakeBot_limits(create_new_sticker_set=[BadRequest("Shortname_occupy_failed")] * 5)
    context = new_pack_context(fake)
    with pytest.raises(BadRequest):
        asyncio.run(bot_limits._add_input_sticker(context, SimpleNamespace(id=7, username="t", full_name="T"), "s"))
    assert fake.count("create_new_sticker_set") == 3 and bot_limits.packs == []
    assert context.user_data["pack_created"] is False


def test_other_refusals_of_a_new_pack_are_not_tried_again(bot_limits):
    fake = FakeBot_limits(create_new_sticker_set=[BadRequest("Stickers_too_much")])
    with pytest.raises(BadRequest):
        asyncio.run(bot_limits._add_input_sticker(new_pack_context(fake), SimpleNamespace(id=7, username="t",
                                                                                   full_name="T"), "s"))
    assert fake.count("create_new_sticker_set") == 1


def test_a_new_pack_that_cannot_be_read_back_is_still_number_one(bot_limits):
    fake = FakeBot_limits(get_sticker_set=[TimedOut()] * 5)
    context = new_pack_context(fake)
    user = SimpleNamespace(id=7, username="t", full_name="T")
    assert asyncio.run(bot_limits._add_input_sticker(context, user, "sticker")) == (None, 1)


def _media_update(update_id: int, **media) -> Update:
    msg = Message(message_id=update_id, date=datetime.now(timezone.utc), chat=Chat(id=7, type="private"),
                  from_user=User(id=7, first_name="T", is_bot=False), **media)
    return Update(update_id=update_id, message=msg)


def test_a_clip_that_cannot_be_fetched_is_a_note_not_a_crash(bot_limits, monkeypatch):
    async def go_ahead(*_a, **_k):
        return None

    async def send_message(chat_id, text, **kwargs):
        bot_limits.replies.append(text)
        return SimpleNamespace(chat_id=chat_id, message_id=99)

    monkeypatch.setattr(bot_limits, "refuse_new_work", go_ahead)
    fake = FakeBot_limits(get_file=[TimedOut()] * 5)
    fake.send_message = send_message
    context = SimpleNamespace(bot=fake, user_data={"status": None}, application=None)
    update = _media_update(3, document=Document(file_id="v", file_unique_id="w", mime_type="video/mp4",
                                                file_name="a.mp4"))
    assert asyncio.run(bot_limits._receive_video_media(update, context)) == bot_limits.EDITING
    assert fake.count("get_file") == 3
    assert len(bot_limits.replies) == 1 and bot_limits.replies[0].startswith("Couldn't convert that: Timed out")


def test_a_whatsapp_pack_that_cannot_be_fetched_is_a_note_not_a_crash(bot_limits, monkeypatch):
    async def go_ahead(*_a, **_k):
        return None

    notes = []

    async def refresh(context, lang, note="", **_):
        notes.append(note)

    monkeypatch.setattr(bot_limits, "refuse_new_work", go_ahead)
    monkeypatch.setattr(bot_limits, "_refresh_status", refresh)
    fake = FakeBot_limits(get_file=[TimedOut()] * 5)
    context = SimpleNamespace(bot=fake, user_data={}, application=None)
    update = _media_update(4, document=Document(file_id="z", file_unique_id="zz", mime_type="application/zip",
                                                file_name="pack.wastickers"))
    assert asyncio.run(bot_limits.receive_whatsapp_import(update, context)) == bot_limits.EDITING
    assert fake.count("get_file") == 3
    assert notes and notes[-1].startswith("Couldn't convert that: Timed out")


def test_a_file_past_the_bot_limit_is_told_plainly_and_is_no_crash(bot_limits, monkeypatch):
    async def go_ahead(*_a, **_k):
        return None

    async def send_message(chat_id, text, **kwargs):
        bot_limits.replies.append(text)
        return SimpleNamespace(chat_id=chat_id, message_id=99)

    crashes = []
    monkeypatch.setattr(bot_limits, "refuse_new_work", go_ahead)
    monkeypatch.setattr(bot_limits, "record_error", crashes.append)
    sent = ((bot_limits._receive_video_media, Document(file_id="v", file_unique_id="w", mime_type="video/mp4",
                                                file_name="a.mp4")),
            (bot_limits._receive_media, Document(file_id="p", file_unique_id="q", mime_type="image/png",
                                          file_name="a.png")))
    for number, (handler, document) in enumerate(sent, start=5):
        fake = FakeBot_limits(get_file=[BadRequest("File is too big")])
        fake.send_message = send_message
        context = SimpleNamespace(bot=fake, user_data={"status": None}, application=None)
        assert asyncio.run(handler(_media_update(number, document=document), context)) == bot_limits.EDITING
        assert fake.count("get_file") == 1
    assert len(bot_limits.replies) == 2 and not crashes
    for text in bot_limits.replies:
        assert text.startswith("Not added: the file is over 20 MB") and text.endswith("🆔 ST-TOO-BIG")


def test_a_whatsapp_pack_past_the_bot_limit_is_told_plainly(bot_limits, monkeypatch):
    async def go_ahead(*_a, **_k):
        return None

    notes, crashes = [], []

    async def refresh(context, lang, note="", **_):
        notes.append(note)

    monkeypatch.setattr(bot_limits, "refuse_new_work", go_ahead)
    monkeypatch.setattr(bot_limits, "_refresh_status", refresh)
    monkeypatch.setattr(bot_limits, "record_error", crashes.append)
    fake = FakeBot_limits(get_file=[BadRequest("File is too big")])
    context = SimpleNamespace(bot=fake, user_data={}, application=None)
    update = _media_update(7, document=Document(file_id="z", file_unique_id="zz", mime_type="application/zip",
                                                file_name="pack.wastickers"))
    assert asyncio.run(bot_limits.receive_whatsapp_import(update, context)) == bot_limits.EDITING
    assert notes[-1].startswith("Not added: the file is over 20 MB") and not crashes


def test_a_group_add_past_the_bot_limit_is_told_plainly(monkeypatch):
    group_mode = load(STICKER, "group_mode")
    crashes, said = [], []

    async def edit_text(text, **_):
        said.append(text)

    monkeypatch.setattr(group_mode, "record_error", crashes.append)
    fake = FakeBot_limits(get_file=[BadRequest("File is too big")])
    working = SimpleNamespace(edit_text=edit_text, message_id=5)
    result = asyncio.run(group_mode.add_media(SimpleNamespace(bot=fake), "uz", -100, working, "video", "f",
                                              "p_by_b", 7, "Memes"))
    assert result is None and not crashes and fake.count("add_sticker_to_set") == 0
    assert said == [load(STICKER, "sticker_ops").too_big_note("uz")] and "20 MB" in said[0]
    assert said[0].endswith("🆔 ST-TOO-BIG")
