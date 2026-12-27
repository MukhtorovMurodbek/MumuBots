# DownloaderBot in groups and channels.
import asyncio
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram import Chat, InputMediaDocument, InputMediaPhoto, InputMediaVideo, Message, MessageEntity, Update
from telegram.error import Forbidden
from telegram.ext import ApplicationHandlerStop

from conftest import load


# ── channels ──

DOWNLOAD = "download"
CHANNEL = -1001234567890
LINK = "https://www.instagram.com/p/ABC123/"
USERNAME = "some_download_bot"


def channel_post(text=LINK, message_id=7, entities=None, **more) -> Message:
    chat = Chat(id=CHANNEL, type="channel", title="Memes")
    if entities is None and text:
        entities = [MessageEntity(MessageEntity.URL, 0, len(text))] if text.startswith("http") else []
    return Message(message_id=message_id, date=datetime.now(timezone.utc), chat=chat, sender_chat=chat,
                   text=text, entities=entities, **more)


class FakeBot:
    """The calls the channel code makes, recorded; rights and admins as the test sets them."""

    def __init__(self, edit=True, post=True, delete=True, admins=(), forbidden=False):
        self.id = 999
        self.rights = {"can_edit_messages": edit, "can_post_messages": post, "can_delete_messages": delete}
        self.admins, self.forbidden, self.calls = set(admins), forbidden, []

    async def get_chat_member(self, chat_id, user_id):
        if user_id == self.id:
            return SimpleNamespace(status="administrator", **self.rights)
        return SimpleNamespace(status="administrator" if user_id in self.admins else "member")

    async def get_chat(self, chat_id):
        return SimpleNamespace(title="Memes")

    def __getattr__(self, name):
        if name.startswith(("edit_", "send_", "delete_")):
            async def record(*args, **kwargs):
                if name == "send_message" and self.forbidden:
                    raise Forbidden("bot can't initiate conversation with a user")
                self.calls.append((name, args, kwargs))
                return SimpleNamespace(message_id=1)
            return record
        raise AttributeError(name)

    def names(self):
        return [call[0] for call in self.calls]


@pytest.fixture()
def bot(monkeypatch):
    module = load(DOWNLOAD, "bot")

    async def english(*_a, **_k):
        return "en"

    async def no_probe(path, probing):
        return {"width": 720, "height": 1280, "duration": 9}

    monkeypatch.setattr(module, "BOT_USERNAME", USERNAME)
    monkeypatch.setattr(module.i18n, "get_lang", english)
    monkeypatch.setattr(module, "_video_shape", no_probe)
    db = load(DOWNLOAD, "db")
    db.init_db()
    for chat_id in db.channel_ids():
        db.forget_group(chat_id)
    db.forget_group(CHANNEL)
    return module


def files(tmp_path, *kinds):
    made = []
    for n, kind in enumerate(kinds):
        path = tmp_path / f"{n}.{'mp4' if kind == 'video' else 'jpg'}"
        path.write_bytes(b"x" * 10)
        made.append((SimpleNamespace(kind=kind, filename=path.name), str(path)))
    return made


# ── settings and the plan (channels.py, pure) ───────────────────────────────

def test_channel_settings_defaults_and_taps():
    channels = load(DOWNLOAD, "channels")
    settings = channels.normalize(None)
    assert settings["kind"] == "channel" and settings["on"] and settings["repost"] and settings["credit"]
    assert settings["lang"] == "en" and not settings["as_file"] and settings["quality"] == 0
    assert channels.is_channel(settings) and not channels.is_channel({"on": True}) and not channels.is_channel(None)
    odd = channels.normalize({"lang": "fr", "quality": 999, "platforms": ["tiktok", "myspace"], "repost": "no"})
    assert odd["lang"] == "en" and odd["quality"] == 0 and odd["platforms"] == ["tiktok"] and odd["repost"] is True
    assert channels.apply(settings, "repost")["repost"] is False and settings["repost"] is True
    assert channels.apply(settings, "q", "480")["quality"] == 480
    assert "tiktok" not in channels.apply(settings, "p", "tiktok")["platforms"]
    assert channels.apply(settings, "admins") is None and channels.apply(settings, "q", "5") is None
    data = channels.data(CHANNEL, "p", "instagram")
    assert data == "cs:-1001234567890:p:instagram" and len(data.encode()) <= 64
    assert channels.parse(data) == (CHANNEL, "p", "instagram")
    assert channels.parse(channels.data(CHANNEL, "q", "0")) == (CHANNEL, "q", "0")
    assert channels.parse(channels.data(CHANNEL, "open")) == (CHANNEL, "open", "")
    assert channels.parse("cs:abc:on") is None and channels.parse("gs:p:tiktok") is None


def test_the_plan_for_a_link_post():
    channels = load(DOWNLOAD, "channels")
    short = "https://x.com/a/status/1"
    assert channels.plan(1, short, True, False, False, True) == "edit"
    assert channels.plan(1, short, False, True, True, True) == "repost"  # no edit right: posted anew
    assert channels.plan(3, short, True, False, False, True) is None     # an album needs post + delete
    assert channels.plan(3, short, True, True, True, True) == "repost"
    assert channels.plan(3, short, True, True, True, False) is None      # reposting turned off
    assert channels.plan(0, short, True, True, True, True) is None
    # Telegram counts a caption in UTF-16: 513 emoji are 1026 of them, over 1024.
    assert channels.plan(1, "😀" * 512, True, True, True, True) == "edit"
    assert channels.plan(1, "😀" * 513, True, True, True, True) is None
    assert channels.caption_for("link", "⬇️ via @bot") == "link\n\n⬇️ via @bot"
    assert channels.caption_for("a" * 1020, "⬇️ via @bot") == "a" * 1020  # no room: the text alone
    assert channels.missing_rights(True, True, True, True) == []
    assert channels.missing_rights(False, True, False, True) == ["edit", "delete"]
    assert channels.missing_rights(True, False, False, False) == []


def test_channels_are_listed_and_forgotten():
    db = load(DOWNLOAD, "db")
    db.init_db()
    channels, groups = load(DOWNLOAD, "channels"), load(DOWNLOAD, "groups")
    db.set_group_settings(-100777, channels.normalize(None))
    db.set_group_settings(-100123, groups.normalize(None))
    assert -100777 in db.channel_ids() and -100123 not in db.channel_ids()
    db.forget_group(-100777)
    db.forget_group(-100123)
    assert -100777 not in db.channel_ids()


# ── channel_router ───────────────────────────────────────────────────────────

def routed(bot, update, monkeypatch):
    """The _channel_job calls a channel update leads to, as (platform, link, settings)."""
    jobs, tasks = [], []

    async def job(_bot, post, platform, url, settings):
        jobs.append((platform, url, settings))

    monkeypatch.setattr(bot, "_channel_job", job)
    context = SimpleNamespace(bot=FakeBot(), application=SimpleNamespace(
        create_task=lambda coro, update=None: tasks.append(coro)))

    async def scenario():
        with pytest.raises(ApplicationHandlerStop):
            await bot.channel_router(update, context)
        for task in tasks:
            await task

    asyncio.run(scenario())
    return jobs


def test_a_text_post_with_a_link_gets_its_media(bot, monkeypatch):
    jobs = routed(bot, Update(1, channel_post=channel_post()), monkeypatch)
    assert [(platform, url) for platform, url, _ in jobs] == [("instagram", LINK)]
    db = load(DOWNLOAD, "db")
    assert CHANNEL in db.channel_ids()  # saved on the first post, so /channels lists it


def test_other_channel_updates_get_nothing(bot, monkeypatch):
    photo = SimpleNamespace(text=None, caption=LINK, chat_id=CHANNEL, forward_origin=None)
    forwarded = SimpleNamespace(text=LINK, chat_id=CHANNEL, forward_origin=object())
    assert routed(bot, SimpleNamespace(channel_post=photo), monkeypatch) == []
    assert routed(bot, SimpleNamespace(channel_post=forwarded), monkeypatch) == []
    assert routed(bot, Update(2, edited_channel_post=channel_post()), monkeypatch) == []
    assert routed(bot, Update(3, channel_post=channel_post("no link here")), monkeypatch) == []
    channels, db = load(DOWNLOAD, "channels"), load(DOWNLOAD, "db")
    db.set_group_settings(CHANNEL, channels.apply(channels.normalize(None), "p", "instagram"))
    assert routed(bot, Update(4, channel_post=channel_post()), monkeypatch) == []
    db.set_group_settings(CHANNEL, channels.apply(channels.normalize(None), "on"))
    assert routed(bot, Update(5, channel_post=channel_post()), monkeypatch) == []


# ── putting the media in ─────────────────────────────────────────────────────

def put(bot, fake, post, items, **settings):
    channels = load(DOWNLOAD, "channels")
    chosen = dict(channels.normalize(None), **settings)
    return asyncio.run(bot._put_into_channel(fake, post, items, chosen))


def test_one_video_is_edited_into_the_post_with_the_credit(bot, tmp_path):
    channels = load(DOWNLOAD, "channels")
    fake = FakeBot()
    assert put(bot, fake, channel_post(), files(tmp_path, "video")) == "edit"
    assert fake.names() == ["edit_message_media"]
    kwargs = fake.calls[0][2]
    assert (kwargs["chat_id"], kwargs["message_id"]) == (CHANNEL, 7)
    media = kwargs["media"]
    assert isinstance(media, InputMediaVideo) and (media.width, media.height) == (720, 1280)
    assert media.caption == f"{LINK}\n\n⬇️ via @{USERNAME}"
    link, mention = media.caption_entities
    assert (link.type, link.offset, link.length) == (MessageEntity.URL, 0, len(LINK))
    at = media.caption.index("@")
    assert (mention.type, mention.offset, mention.length) == (
        MessageEntity.MENTION, channels.utf16_length(media.caption[:at]), len(USERNAME) + 1)


def test_an_album_is_posted_anew_and_the_link_post_deleted(bot, tmp_path):
    fake = FakeBot()
    assert put(bot, fake, channel_post(), files(tmp_path, "photo", "photo", "video")) == "repost"
    assert fake.names() == ["send_media_group", "delete_message"]
    args, kwargs = fake.calls[0][1], fake.calls[0][2]
    album = args[1]
    assert [type(m) for m in album] == [InputMediaPhoto, InputMediaPhoto, InputMediaVideo]
    assert album[0].caption.startswith(LINK) and album[1].caption is None
    assert kwargs["disable_notification"] is True  # the link post already notified everybody
    assert fake.calls[1][1] == (CHANNEL, 7)


def test_an_album_stays_when_reposting_is_off(bot, tmp_path):
    fake = FakeBot()
    assert put(bot, fake, channel_post(), files(tmp_path, "photo", "photo"), repost=False) is None
    assert fake.calls == []


def test_without_the_edit_right_one_file_is_posted_anew(bot, tmp_path):
    fake = FakeBot(edit=False)
    assert put(bot, fake, channel_post(), files(tmp_path, "video"), credit=False) == "repost"
    assert fake.names() == ["send_video", "delete_message"]
    kwargs = fake.calls[0][2]
    assert kwargs["caption"] == LINK and kwargs["disable_notification"] is True
    assert (kwargs["width"], kwargs["height"]) == (720, 1280)


def test_files_and_a_long_text(bot, tmp_path):
    fake = FakeBot()
    assert put(bot, fake, channel_post(), files(tmp_path, "video"), as_file=True) == "edit"
    assert isinstance(fake.calls[0][2]["media"], InputMediaDocument)
    long_post = channel_post(LINK + " " + "a" * 1100)
    fake = FakeBot()
    assert put(bot, fake, long_post, files(tmp_path, "video")) is None  # the text would not fit: left alone
    assert fake.calls == []


def test_a_failed_download_says_nothing_in_the_channel(bot, monkeypatch):
    resolvers = load(DOWNLOAD, "resolvers")

    async def nothing(*a, **k):
        raise resolvers.NothingWorked("instagram", {"downloadgram": resolvers.ProviderFailed("a bot check", "blocked")})

    monkeypatch.setattr(bot.resolvers, "resolve", nothing)
    fake = FakeBot()
    channels = load(DOWNLOAD, "channels")
    asyncio.run(bot._channel_job(fake, channel_post(), "instagram", LINK, channels.normalize(None)))
    assert fake.calls == []


# ── the private chat ─────────────────────────────────────────────────────────

def membership(old: str, new: str, who=SimpleNamespace(id=42, is_bot=False)):
    return SimpleNamespace(my_chat_member=SimpleNamespace(
        chat=SimpleNamespace(id=CHANNEL, type="channel", title="Memes"), from_user=who,
        old_chat_member=SimpleNamespace(status=old), new_chat_member=SimpleNamespace(status=new)))


def test_whoever_adds_the_bot_gets_the_settings(bot):
    db, channels = load(DOWNLOAD, "db"), load(DOWNLOAD, "channels")
    fake = FakeBot(edit=False)
    asyncio.run(bot.bot_membership_changed(membership("left", "administrator"), SimpleNamespace(bot=fake)))
    assert fake.names() == ["send_message"]
    args, kwargs = fake.calls[0][1], fake.calls[0][2]
    assert args[0] == 42 and "“Memes”" in args[1]
    assert "Edit messages of others" in args[1]  # the right it was not given
    buttons = [b.callback_data for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert all(data.startswith(f"cs:{CHANNEL}:") for data in buttons)
    assert channels.is_channel(db.get_group_settings(CHANNEL))
    # Somebody who never started the bot cannot be written to: nothing breaks.
    asyncio.run(bot.bot_membership_changed(membership("administrator", "administrator"),
                                           SimpleNamespace(bot=FakeBot(forbidden=True))))
    # Removed: the settings go.
    asyncio.run(bot.bot_membership_changed(membership("administrator", "left"), SimpleNamespace(bot=fake)))
    assert db.get_group_settings(CHANNEL) is None


def tap(bot, fake, data, user_id=42):
    answers = []

    async def answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    edits = []

    async def edit(text, reply_markup=None):
        edits.append(text)

    query = SimpleNamespace(data=data, answer=answer, edit_message_text=edit)
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=user_id),
                             effective_chat=SimpleNamespace(type="private"))
    context = SimpleNamespace(bot=fake, user_data={}, application=SimpleNamespace(create_task=lambda c: c.close()))
    asyncio.run(bot.channel_settings_callback(update, context))
    return answers, edits


def test_only_the_channels_admins_change_its_settings(bot, monkeypatch):
    db, channels = load(DOWNLOAD, "db"), load(DOWNLOAD, "channels")
    monkeypatch.setattr(bot, "note_active", lambda *a: None)
    answers, _ = tap(bot, FakeBot(admins={42}), channels.data(CHANNEL, "repost"))
    assert answers == [("The bot is no longer in that channel.", True)]
    db.set_group_settings(CHANNEL, channels.normalize(None))
    answers, edits = tap(bot, FakeBot(admins=set()), channels.data(CHANNEL, "repost"))
    assert answers[0][1] is True and edits == []
    assert channels.normalize(db.get_group_settings(CHANNEL))["repost"] is True
    answers, edits = tap(bot, FakeBot(admins={42}), channels.data(CHANNEL, "repost"))
    assert answers == [("Saved ✅", False)] and len(edits) == 1
    assert channels.normalize(db.get_group_settings(CHANNEL))["repost"] is False


def test_channels_lists_only_what_the_person_runs(bot):
    db, channels = load(DOWNLOAD, "db"), load(DOWNLOAD, "channels")
    replies = []

    async def reply_text(text, reply_markup=None):
        replies.append((text, reply_markup))

    update = SimpleNamespace(effective_chat=SimpleNamespace(type="private"), effective_user=SimpleNamespace(id=42),
                             effective_message=SimpleNamespace(reply_text=reply_text))
    asyncio.run(bot.channels_command(update, SimpleNamespace(bot=FakeBot(admins={42}))))
    assert replies[-1][0].startswith("The bot isn't in any channel run from this account")
    db.set_group_settings(CHANNEL, channels.normalize(None))
    asyncio.run(bot.channels_command(update, SimpleNamespace(bot=FakeBot(admins={42}))))
    assert replies[-1][0].startswith("⚙️ What the bot does in “Memes”") and replies[-1][1] is not None
    asyncio.run(bot.channels_command(update, SimpleNamespace(bot=FakeBot(admins={7}))))
    assert replies[-1][0].startswith("The bot isn't in any channel run from this account")


# ── the note under a file ──

dl = load("download", "bot")
manager = load("manager", "bot")
TERMS = "https://github.com/x/y/blob/main/LEGAL.md#downloaderbot-terms"


def _caption(monkeypatch, url, credit, lang="en"):
    monkeypatch.setattr(dl, "COPYRIGHT_URL", url)
    monkeypatch.setattr(dl, "BOT_USERNAME", "some_download_bot")
    return dl._media_caption(lang, credit)


def test_every_file_carries_the_copyright_note_with_the_terms_link(monkeypatch):
    caption = _caption(monkeypatch, TERMS, credit=False)
    assert caption.startswith("<i>This material may be protected by copyright.")
    assert f'<a href="{TERMS}">details and contact</a>' in caption and "via @" not in caption
    assert _caption(monkeypatch, TERMS, credit=True).endswith("\n\n⬇️ via @some_download_bot")
    for lang in ("uz", "ru"):
        assert f'<a href="{TERMS}">' in _caption(monkeypatch, TERMS, credit=False, lang=lang)
    assert _caption(monkeypatch, "", credit=False) == "<i>This material may be protected by copyright.</i>"


def test_the_large_file_route_sends_its_caption_as_html(monkeypatch):
    big_files = load("download", "big_files")
    jobs = []

    async def run(job, progress, waiting=None):
        jobs.append(job)

    monkeypatch.setattr(big_files, "_run", run)
    monkeypatch.setattr(big_files, "usable", lambda chat_id: True)
    asyncio.run(big_files.send_document(1, Path(__file__), "talk.mp4", "<i>note</i>", html=True))
    asyncio.run(big_files.send_document(1, Path(__file__), "talk.mp4", "plain"))
    assert [job["parse_mode"] for job in jobs] == ["html", None]


def test_too_big_names_both_ceilings():
    i18n = load("download", "i18n")
    for lang in ("en", "uz", "ru"):
        text = i18n.t(lang, "large_files_too_big", max=2000, minutes=180)
        assert "2000" in text and "180" in text and "{" not in text


class _Bot:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    async def send_message(self, chat_id, text, **_):
        if self.fail:
            raise self.fail
        self.sent.append((chat_id, text))


@pytest.mark.parametrize("folder", ["download", "convert", "sticker", "anon"])
def test_every_public_bot_can_tell_somebody_their_new_balance(folder, monkeypatch):
    link = load(folder, "family_link")
    monkeypatch.setattr(link, "_language_of", lambda user_id: "ru")
    bot = _Bot()
    output, _, _ = asyncio.run(link._cmd_tellcredit(SimpleNamespace(bot=bot), ["6440918071", "0", "100"]))
    assert output == "told" and bot.sent[0][0] == 6440918071 and "Баланс обновлён" in bot.sent[0][1]
    assert "from 0 ⚡ to 100 ⚡" in link.phrase("credit_updated", "en", before=0, after=100)
    assert "0 ⚡ dan 100 ⚡ ga" in link.phrase("credit_updated", "uz", before=0, after=100)


def test_a_bot_that_cannot_reach_them_says_so(monkeypatch):
    link = load("convert", "family_link")
    monkeypatch.setattr(link, "_language_of", lambda user_id: None)
    output, _, _ = asyncio.run(link._cmd_tellcredit(SimpleNamespace(bot=_Bot(fail=RuntimeError("blocked"))),
                                                    ["5", "0", "100"]))
    assert output.startswith("not reached")
    assert "tellcredit" in link.COMMANDS and "tellcredit" in link.COMMAND_HELP


class _Message:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **_):
        self.replies.append(text)


def _update(chat=77, admin=1):
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat), effective_user=SimpleNamespace(id=admin),
                           message=_Message())


def test_the_operator_s_credit_is_told_by_the_first_bot_that_reaches_them(monkeypatch):
    queued = []
    monkeypatch.setattr(manager.db, "queue_command", lambda *a: queued.append(a) or len(queued))
    monkeypatch.setattr(manager, "_CREDIT_NOTES", {})
    asyncio.run(manager._tell_credit(_update(), 6440918071, 0, 100))
    assert queued == [("downloaderbot", "tellcredit", "6440918071 0 100", 1, 77)]
    bot = _Bot()
    context = SimpleNamespace(bot=bot)
    asyncio.run(manager._deliver_credit_note(context, manager._CREDIT_NOTES.pop(1),
                                             {"ok": True, "output": "not reached (Forbidden)", "status": "done"}))
    assert queued[-1][0] == "convertbot" and bot.sent == []
    asyncio.run(manager._deliver_credit_note(context, manager._CREDIT_NOTES.pop(2),
                                             {"ok": True, "output": "told", "status": "done"}))
    assert bot.sent == [(77, "📨 6440918071 was told through ConvertBot: 0 → 100 ⚡.")]


def test_when_no_bot_reaches_them_the_operator_hears_why(monkeypatch):
    queued = []
    monkeypatch.setattr(manager.db, "queue_command", lambda *a: queued.append(a) or len(queued))
    monkeypatch.setattr(manager, "_CREDIT_NOTES", {})
    asyncio.run(manager._tell_credit(_update(), 5, 10, 60))
    bot = _Bot()
    for _ in manager.CREDIT_NOTE_BOTS:
        note = manager._CREDIT_NOTES.pop(max(manager._CREDIT_NOTES))
        asyncio.run(manager._deliver_credit_note(SimpleNamespace(bot=bot), note,
                                                 {"ok": False, "output": "", "status": "timeout"}))
    assert len(queued) == len(manager.CREDIT_NOTE_BOTS)
    assert bot.sent[0][1].startswith("📨 5 could not be told about the new balance.")


# ── who may change the settings ──

CHAT, ADDER, ADMIN, MEMBER = -100777, 501, 502, 503


@pytest.fixture()
def groups():
    return load(DOWNLOAD, "groups")


def test_who_may_change_what(groups):
    fresh = groups.normalize({"added_by": ADDER})
    assert groups.refusal(fresh, "q", "480", groups.ADDER) is None
    assert groups.refusal(fresh, "q", "480", groups.MEMBER) == "adder"
    assert groups.refusal(fresh, "admins", "", groups.ADDER) == "admins"
    by_admin = groups.apply(fresh, "q", "480", groups.ADMIN)
    assert by_admin["by_admin"] == ["q"] and by_admin["added_by"] == ADDER
    assert groups.refusal(by_admin, "q", "720", groups.ADDER) == "locked"
    assert groups.refusal(by_admin, "q", "720", groups.ADMIN) is None
    assert groups.refusal(by_admin, "as_file", "", groups.ADDER) is None, "only what the admin set is theirs"
    one_site = groups.apply(fresh, "p", "tiktok", groups.ADMIN)
    assert groups.refusal(one_site, "p", "tiktok", groups.ADDER) == "locked"
    assert groups.refusal(one_site, "p", "reddit", groups.ADDER) is None
    assert groups.apply(fresh, "q", "480", groups.ADDER)["by_admin"] == []


def test_the_switch_for_who_goes_round_and_an_old_row_reads(groups):
    who = groups.normalize(None)
    seen = []
    for _ in range(3):
        who = groups.apply(who, "admins", "", groups.ADMIN)
        seen.append(who["who"])
    assert seen == ["anyone", "admins", "adder"] and who["by_admin"] == []
    assert groups.refusal(dict(who, who="anyone"), "on", "", groups.MEMBER) is None
    assert groups.refusal(dict(who, who="admins"), "on", "", groups.ADDER) == "admins"
    assert groups.normalize({"admins_only": True})["who"] == "admins"
    assert groups.normalize({"admins_only": False})["who"] == "adder"
    assert groups.normalize({"added_by": "x", "by_admin": "q", "who": 3}) == groups.normalize(None)


class Bot:
    can_read_all_group_messages = True
    id = 1

    def __init__(self):
        self.said = []

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(status="administrator" if user_id == ADMIN else "member")

    async def send_message(self, chat_id, text, **kwargs):
        self.said.append(text)


@pytest.fixture()
def group(monkeypatch):
    bot, db = load(DOWNLOAD, "bot"), load(DOWNLOAD, "db")
    db.init_db()
    db.forget_group(CHAT)

    async def english(*_a, **_k):
        return "en"

    monkeypatch.setattr(bot.i18n, "get_lang", english)
    monkeypatch.setattr(bot, "note_active", lambda *a, **k: None)
    telegram = Bot()

    def user(who):
        return SimpleNamespace(id=who, is_bot=False)

    def add(who):
        change = SimpleNamespace(chat=SimpleNamespace(id=CHAT, type="supergroup"), from_user=user(who),
                                 old_chat_member=SimpleNamespace(status="left"),
                                 new_chat_member=SimpleNamespace(status="member"))
        asyncio.run(bot.bot_membership_changed(
            SimpleNamespace(my_chat_member=change, effective_user=user(who), effective_chat=change.chat),
            SimpleNamespace(bot=telegram)))

    def tap(who, data):
        answers = []

        async def answer(text=None, show_alert=False):
            answers.append((text, show_alert))

        async def edit(text, reply_markup=None):
            pass

        asyncio.run(bot.group_settings_callback(
            SimpleNamespace(callback_query=SimpleNamespace(data=data, answer=answer, edit_message_text=edit),
                            effective_chat=SimpleNamespace(id=CHAT, type="supergroup"), effective_user=user(who)),
            SimpleNamespace(bot=telegram)))
        return answers[-1]

    yield SimpleNamespace(bot=bot, db=db, add=add, tap=tap,
                          settings=lambda: bot.groups.normalize(db.get_group_settings(CHAT)))
    db.forget_group(CHAT)


def test_the_adder_an_admin_and_a_member_in_a_real_group(group):
    group.add(ADDER)
    assert group.settings()["added_by"] == ADDER
    assert group.tap(ADDER, "gs:q:480") == ("Saved ✅", False) and group.settings()["quality"] == 480
    assert group.tap(MEMBER, "gs:q:360")[1] is True and group.settings()["quality"] == 480
    assert group.tap(ADMIN, "gs:q:720") == ("Saved ✅", False) and group.settings()["quality"] == 720
    text, alert = group.tap(ADDER, "gs:q:480")
    assert alert and "An admin of this group has set that" in text and group.settings()["quality"] == 720


def test_erasing_the_adder_forgets_who_it_was_and_keeps_the_settings(group):
    group.add(ADDER)
    group.tap(ADDER, "gs:q:480")
    group.db.erase_user(ADDER)
    assert group.settings()["added_by"] is None and group.settings()["quality"] == 480
    assert group.tap(ADDER, "gs:q:360")[1] is True


def test_the_screen_says_who_may_change_it(group):
    for lang in ("en", "uz", "ru"):
        for who in group.bot.groups.WHO:
            text, markup = group.bot._group_settings_view(lang, dict(group.settings(), who=who))
            assert "720p" in text and "{" not in text
            assert markup.inline_keyboard[-1][0].callback_data == "gs:admins"
        for key in ("group_adder_alert", "group_locked_alert", "group_who_adder"):
            assert group.bot.i18n.t(lang, key) != key


# ── many updates from a group ──

sf = load("download", "shared_features")


@pytest.fixture()
def events(monkeypatch):
    said = []
    monkeypatch.setattr(sf.family_link, "report_event", lambda *args, **kwargs: said.append(args))
    monkeypatch.setattr(sf, "_usage_alarmed", {})
    monkeypatch.setattr(sf, "_usage_recent", deque([5] * 8, maxlen=24))
    monkeypatch.setattr(sf, "_usage_recent_served", deque([5] * 8, maxlen=24))
    monkeypatch.setattr(sf, "_monthly_users", lambda: None)
    return said


def spikes(said):
    return [args for args in said if args[1] == "activity_spike"]


def test_a_chatty_group_raises_no_spike(events):
    sf._check_usage_alarms({}, updates=62, users=0, group=62)
    assert not spikes(events)


def test_people_still_raise_one_and_the_group_messages_are_named_beside_them(events):
    sf._check_usage_alarms({}, updates=100, users=9, group=40)
    (spike,) = spikes(events)
    assert spike[2].startswith("60 updates from 9 person(s) in 15 min, against a recent median of 5.")
    assert spike[2].endswith("Group messages read besides: 40.")


def test_a_chatty_group_in_the_recent_windows_does_not_hide_a_real_spike(events, monkeypatch):
    monkeypatch.setattr(sf, "_usage_recent", deque([300] * 8, maxlen=24))
    sf._check_usage_alarms({}, updates=60, users=12)
    assert spikes(events)


def test_on_a_quiet_bot_the_floor_alone_decides(events, monkeypatch):
    # On a quiet bot most 15-minute windows are empty, so the median is 0; that meant no alarm at all.
    monkeypatch.setattr(sf, "_usage_recent_served", deque([0] * 8, maxlen=24))
    sf._check_usage_alarms({}, updates=59, users=9)
    assert not spikes(events)
    sf._check_usage_alarms({}, updates=68, users=9, group=3)
    (spike,) = spikes(events)
    assert spike[2].startswith("65 updates from 9 person(s) in 15 min, where most recent windows had none.")


def test_group_messages_are_counted_apart_and_still_stored(monkeypatch):
    stored = []
    monkeypatch.setattr(sf, "_usage_updates", 0)
    monkeypatch.setattr(sf, "_usage_group_messages", 0)
    monkeypatch.setattr(sf, "_usage_users", set())
    monkeypatch.setattr(sf, "_usage_recent", deque(maxlen=24))
    monkeypatch.setattr(sf, "_usage_recent_served", deque(maxlen=24))
    monkeypatch.setattr(sf.family_link, "record_usage", lambda *args: stored.append(args))
    monkeypatch.setattr(sf.family_link, "record_taps", lambda taps: None)
    monkeypatch.setattr(sf.family_link, "report_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(sf, "_flush_stats_now", lambda: None)
    for _ in range(3):
        sf.note_usage_update(None, group=True)
    sf.note_usage_update(7)
    sf._sample_usage_now(taps={})
    assert stored[-1][5:7] == (4, 1)  # updates and people, as the window is stored
    assert list(sf._usage_recent) == [4] and list(sf._usage_recent_served) == [1]
    assert sf._usage_group_messages == 0


# ── the copyright note switched off, edited links ──

dl_db = load("download", "db")
anon = load("anon", "bot")
anon_db = load("anon", "db")
logic = load("anon", "anon_logic")

OWNER, GUEST, ADMIN_edits = 7001, 7002, 7003


@pytest.fixture(scope="module")
def databases():
    dl_db.init_db()
    anon_db.init_db()
    yield
    with dl_db.pooled() as conn:
        conn.execute("DELETE FROM copyright_note_off")
        conn.commit()
    people = [OWNER, GUEST]
    with anon_db.pooled() as conn:
        conn.execute("DELETE FROM anon_relay WHERE conversation_id IN "
                     "(SELECT id FROM anon_conversations WHERE owner_user_id = ANY(%s))", (people,))
        conn.execute("DELETE FROM anon_conversations WHERE owner_user_id = ANY(%s)", (people,))
        conn.execute("DELETE FROM anon_follower_state WHERE follower_user_id = ANY(%s)", (people,))
        conn.execute("DELETE FROM anon_blocks WHERE owner_user_id = ANY(%s)", (people,))
        conn.commit()


def run(coro):
    return asyncio.run(coro)


@pytest.mark.usefixtures("databases")
def test_the_switch_is_kept_per_chat_with_who_and_when():
    assert dl_db.get_copyright_note_off(-100) is None
    dl_db.set_copyright_note_off(-100, 5, True)
    assert dl_db.get_copyright_note_off(-100).startswith("20")
    dl_db.set_copyright_note_off(-100, 5, False)
    assert dl_db.get_copyright_note_off(-100) is None


@pytest.mark.usefixtures("databases")
def test_a_group_s_switch_moves_with_it_and_goes_when_the_bot_leaves():
    dl_db.set_copyright_note_off(-400, 6, True)
    dl_db.move_group_settings(-400, -1000400)
    assert dl_db.get_copyright_note_off(-400) is None and dl_db.get_copyright_note_off(-1000400) is not None
    dl_db.forget_group(-1000400)
    assert dl_db.get_copyright_note_off(-1000400) is None


@pytest.mark.usefixtures("databases")
def test_a_group_never_lands_among_the_people_messaged_unprompted():
    dl_db.set_copyright_note_off(-200, 6, True)
    assert -200 not in dl_db.list_all_users()


@pytest.mark.usefixtures("databases")
def test_erasing_a_person_brings_the_note_back_where_they_turned_it_off():
    dl_db.set_copyright_note_off(8, 8, True)
    dl_db.set_copyright_note_off(-300, 8, True)
    dl_db.set_copyright_note_off(-301, 9, True)
    dl_db.erase_user(8)
    assert dl_db.get_copyright_note_off(8) is None and dl_db.get_copyright_note_off(-300) is None
    assert dl_db.get_copyright_note_off(-301) is not None


def _caption_edits(monkeypatch, note_off_chats, credit, chat_id=1):
    monkeypatch.setattr(dl, "COPYRIGHT_URL", "")
    monkeypatch.setattr(dl, "BOT_USERNAME", "some_download_bot")
    monkeypatch.setattr(dl, "get_copyright_note_off", lambda chat: "2026-11-23" if chat in note_off_chats else None)

    async def wanted(user_id):
        return credit

    monkeypatch.setattr(dl, "_credit_wanted", wanted)
    update = SimpleNamespace(effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=chat_id))
    return run(dl._caption_for(update, "en"))


@pytest.mark.usefixtures("databases")
def test_the_caption_follows_the_chat_s_switch(monkeypatch):
    note = "<i>This material may be protected by copyright.</i>"
    assert _caption_edits(monkeypatch, set(), credit=False) == note
    assert _caption_edits(monkeypatch, {1}, credit=False) is None
    assert _caption_edits(monkeypatch, {1}, credit=True) == "⬇️ via @some_download_bot"
    assert _caption_edits(monkeypatch, {1}, credit=False, chat_id=-5) == note
    assert _caption_edits(monkeypatch, {-5}, credit=True, chat_id=-5) == "⬇️ via @some_download_bot"


@pytest.mark.usefixtures("databases")
def test_an_unreadable_switch_keeps_the_note(monkeypatch):
    def broken(chat):
        raise RuntimeError("db down")

    monkeypatch.setattr(dl, "get_copyright_note_off", broken)
    assert run(dl._note_wanted(1)) is True


class _Bot_edits:
    def __init__(self, status="member"):
        self.sent, self.status = [], status

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return SimpleNamespace(message_id=900 + len(self.sent))

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(status=self.status)


def _chat(chat_id, kind="private"):
    return SimpleNamespace(id=chat_id, type=kind)


def _labels(markup):
    return [button.text for row in markup.inline_keyboard for button in row] if markup else []


@pytest.mark.usefixtures("databases")
def test_the_screen_shows_the_whole_note_and_asks_before_turning_it_off(monkeypatch):
    monkeypatch.setattr(dl, "get_copyright_note_off", lambda chat: None)
    text, markup = run(dl._note_screen(_chat(1), "en", True))
    assert "may be protected by copyright" in text and "responsible" in text and text.endswith("?")
    assert _labels(markup) == ["Yes, turn it off", "No, keep it"]
    text, markup = run(dl._note_screen(_chat(-5, "supergroup"), "en", False))
    assert "this group" in text and markup is None and "admins" in text
    monkeypatch.setattr(dl, "get_copyright_note_off", lambda chat: "2026-11-23T10:00:00+00:00")
    text, markup = run(dl._note_screen(_chat(1), "en", True))
    assert "(since 2026-11-23)" in text and _labels(markup) == ["Turn the note back on"]


@pytest.mark.usefixtures("databases")
def test_only_a_group_s_admins_may_change_it():
    user = SimpleNamespace(id=4)
    assert run(dl._may_change_note(_Bot_edits("member"), _chat(4), user))
    assert not run(dl._may_change_note(_Bot_edits("member"), _chat(-5, "group"), user))
    assert run(dl._may_change_note(_Bot_edits("administrator"), _chat(-5, "group"), user))
    assert run(dl._may_change_note(_Bot_edits("member"), _chat(-5, "group"), user, sender_chat=_chat(-5)))


class _Query:
    def __init__(self, data, chat):
        self.data, self.message = data, SimpleNamespace(chat=chat)
        self.answers, self.markup_removed = [], False

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_reply_markup(self, reply_markup=None):
        self.markup_removed = True


def _tap(monkeypatch, data, chat, status="member"):
    writes = []
    monkeypatch.setattr(dl, "set_copyright_note_off", lambda *a: writes.append(a))
    monkeypatch.setattr(dl, "get_copyright_note_off", lambda chat: None)

    async def lang(user_id, context):
        return "en"

    async def edit(message, bot, text, **kwargs):
        writes.append(("screen", text))

    monkeypatch.setattr(dl.i18n, "get_lang", lang)
    monkeypatch.setattr(dl, "edit_in_place", edit)
    query = _Query(data, chat)
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=4))
    run(dl.note_callback(update, SimpleNamespace(bot=_Bot_edits(status))))
    return query, writes


@pytest.mark.usefixtures("databases")
def test_yes_turns_it_off_for_the_chat_and_records_who(monkeypatch):
    query, writes = _tap(monkeypatch, "note:off", _chat(4))
    assert writes[0] == (4, 4, True) and query.answers[0][0] == "The note is off."


@pytest.mark.usefixtures("databases")
def test_a_member_s_tap_in_a_group_changes_nothing(monkeypatch):
    query, writes = _tap(monkeypatch, "note:off", _chat(-5, "group"))
    assert writes == [] and query.answers == [("Only the group's admins can change this.", True)]
    query, writes = _tap(monkeypatch, "note:off", _chat(-5, "group"), status="creator")
    assert writes[0] == (-5, 4, True)


@pytest.mark.usefixtures("databases")
def test_no_takes_the_buttons_away(monkeypatch):
    query, writes = _tap(monkeypatch, "note:keep", _chat(4))
    assert writes == [] and query.markup_removed and query.answers[0][0] == "The note stays."


@pytest.mark.usefixtures("databases")
def test_disclaimer_is_answered_in_a_group(monkeypatch):
    message = SimpleNamespace(text="/disclaimer@some_download_bot", sender_chat=None)
    monkeypatch.setattr(dl, "BOT_USERNAME", "some_download_bot")
    assert dl._group_command(message) == "disclaimer"


@pytest.mark.usefixtures("databases")
def test_the_note_texts_are_complete_and_impersonal():
    for lang in ("en", "uz", "ru"):
        for key in ("note_on", "note_on_group", "note_off", "note_off_group", "note_admins_only",
                    "note_settings_line", "group_cmd_disclaimer", "note_button_off", "note_button_keep"):
            text = dl.i18n.t(lang, key, note="N", since="2026-11-23", state="ON")
            assert text and "{" not in text, (lang, key)
        assert "/disclaimer" in dl.i18n.t(lang, "help_text") and "/disclaimer" in dl.i18n.t(lang, "privacy_stored")
    english = " ".join(dl.i18n.t("en", k, note="", since="", state="") for k in ("note_on", "note_off"))
    assert " you" not in english.lower() and " i " not in english.lower()


class _AnonBot:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __getattr__(self, name):
        async def call(**kwargs):
            self.calls.append((name, kwargs))
            if self.fail and name in self.fail:
                raise self.fail[name]
            return SimpleNamespace(message_id=555)
        return call

    async def send_message(self, chat_id, text, **kwargs):
        self.calls.append(("send_message", {"chat_id": chat_id, "text": text, **kwargs}))
        return SimpleNamespace(message_id=555)


def _message(text=None, caption=None, **media):
    fields = {"text": text, "caption": caption, "photo": (), "animation": None, "video": None,
              "audio": None, "document": None, "voice": None, "chat_id": GUEST, "message_id": 10}
    fields.update(media)
    return SimpleNamespace(**fields)


@pytest.mark.usefixtures("databases")
def test_an_edited_text_rebuilds_its_twin_with_header_and_buttons():
    bot = _AnonBot()
    run(logic.edit_relayed(bot, _message(text="fixed <b>"), OWNER, 99, header="📩 #3", reply_markup="KB",
                          footer="swipe"))
    name, args = bot.calls[0]
    assert name == "edit_message_text" and args["message_id"] == 99 and args["reply_markup"] == "KB"
    assert args["text"] == "📩 #3\n<blockquote>fixed &lt;b&gt;</blockquote>\nswipe"


@pytest.mark.usefixtures("databases")
def test_an_edit_too_long_for_one_message_is_refused():
    with pytest.raises(logic.EditTooLong):
        run(logic.edit_relayed(_AnonBot(), _message(text="x" * 4100), OWNER, 99, header="h"))
    with pytest.raises(logic.EditTooLong):
        run(logic.edit_relayed(_AnonBot(), _message(caption="x" * 1100, photo=(SimpleNamespace(file_id="p"),)),
                               OWNER, 99))


@pytest.mark.usefixtures("databases")
def test_an_edited_photo_swaps_the_file_and_the_caption():
    bot = _AnonBot()
    run(logic.edit_relayed(bot, _message(caption="new", photo=(SimpleNamespace(file_id="small"),
                                                               SimpleNamespace(file_id="big"))),
                           OWNER, 99, header="h"))
    name, args = bot.calls[0]
    assert name == "edit_message_media" and args["media"].media == "big"
    assert args["media"].caption == "h\n<blockquote>new</blockquote>"


@pytest.mark.usefixtures("databases")
def test_a_voice_caption_is_edited_in_place():
    bot = _AnonBot()
    run(logic.edit_relayed(bot, _message(caption="c", voice=SimpleNamespace(file_id="v")), OWNER, 99))
    assert bot.calls[0][0] == "edit_message_caption"


def _route(twins=(77,), blocked=False):
    return {"conversation_id": 3, "conv_number": 4, "owner_user_id": OWNER, "follower_user_id": GUEST,
            "blocked": blocked, "twins": list(twins)}


@pytest.fixture
def anon_env(monkeypatch):
    state = {"route": _route(), "forgotten": [], "recorded": [], "shown": []}
    monkeypatch.setattr(anon, "get_edit_route", lambda chat, message: state["route"])
    monkeypatch.setattr(anon, "get_user_language", lambda user: "en")
    monkeypatch.setattr(anon, "forget_anon_relays", lambda chat, ids: state["forgotten"].append((chat, list(ids))))
    monkeypatch.setattr(anon, "record_anon_relays", lambda *a: state["recorded"].append(a))
    monkeypatch.setattr(anon, "message_allowed", lambda user: 0)
    monkeypatch.setattr(anon, "note_stat", lambda *a: None)

    async def lang(user_id, context):
        return "en"

    async def not_updating(*a):
        return False

    async def shown(context, chat_id, text):
        state["shown"].append(text)

    async def denied(update, context):
        state["shown"].append("unknown command")

    monkeypatch.setattr(anon.i18n, "get_lang", lang)
    monkeypatch.setattr(anon, "_refuse_if_updating", not_updating)
    monkeypatch.setattr(anon, "_show_briefly", shown)
    monkeypatch.setattr(anon, "_deny", denied)
    monkeypatch.setattr(anon, "ADMIN_IDS", {GUEST})
    anon._edits_cache.update(at=None, mode="admins")
    return state


@pytest.mark.usefixtures("databases")
def test_the_guest_s_edit_reaches_the_owner_s_copy(anon_env):
    bot = _AnonBot()
    answer = run(anon._relay_edit(SimpleNamespace(bot=bot), _message(text="new"), GUEST))
    assert answer == "edit_relayed"
    name, args = bot.calls[0]
    assert args["chat_id"] == OWNER and args["message_id"] == 77
    assert args["text"].startswith("📩") and args["reply_markup"].inline_keyboard[0][0].callback_data == "aq_block:3"
    assert args["text"].endswith("<blockquote>new</blockquote>\n↩️ Swipe to reply")


@pytest.mark.usefixtures("databases")
def test_the_owner_s_edit_reaches_the_guest_with_the_guest_s_buttons(anon_env):
    bot = _AnonBot()
    run(anon._relay_edit(SimpleNamespace(bot=bot), _message(text="new", chat_id=OWNER), OWNER))
    args = bot.calls[0][1]
    buttons = [b.callback_data.split(":")[0] for row in args["reply_markup"].inline_keyboard for b in row]
    assert args["chat_id"] == GUEST and buttons == ["aq_rep"]     # no Block on the guest's side


@pytest.mark.usefixtures("databases")
def test_a_message_sent_in_parts_and_a_blocked_guest_are_not_edited(anon_env):
    bot = _AnonBot()
    anon_env["route"] = _route(twins=(77, 78))
    assert run(anon._relay_edit(SimpleNamespace(bot=bot), _message(text="x"), GUEST)) == "edit_not_relayed_parts"
    anon_env["route"] = _route(blocked=True)
    assert run(anon._relay_edit(SimpleNamespace(bot=bot), _message(text="x"), GUEST)) is None
    anon_env["route"] = None
    assert run(anon._relay_edit(SimpleNamespace(bot=bot), _message(text="x"), GUEST)) is None
    assert bot.calls == []


@pytest.mark.usefixtures("databases")
def test_unchanged_text_is_not_an_error(anon_env):
    bot = _AnonBot(fail={"edit_message_text": anon.BadRequest("Message is not modified")})
    assert run(anon._relay_edit(SimpleNamespace(bot=bot), _message(text="same"), GUEST)) is None


class _Reply:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **_):
        self.replies.append(text)


def _edited_update(user_id):
    edited = _message(text="new", chat_id=user_id)
    edited.reply_text = _Reply().reply_text
    edited.replies = edited.reply_text.__self__.replies
    return SimpleNamespace(edited_message=edited, effective_user=SimpleNamespace(id=user_id),
                           effective_chat=SimpleNamespace(id=user_id, type="private"))


@pytest.mark.usefixtures("databases")
def test_who_may_edit_follows_the_switch(anon_env, monkeypatch):
    for mode, expected in (("admins", {GUEST}), ("everyone", {GUEST, OWNER}), ("off", set())):
        anon._edits_cache.update(at=None, mode="admins")
        monkeypatch.setattr(anon.family_link, "get_setting", lambda key, default=None, m=mode: m)
        assert {u for u in (GUEST, OWNER) if run(anon._edits_allowed(u))} == expected
    monkeypatch.setattr(anon.family_link, "get_setting", lambda key, default=None: default)
    anon._edits_cache.update(at=None)
    assert anon._edits_mode() == "everyone"


@pytest.mark.usefixtures("databases")
def test_everyone_else_keeps_the_old_answer_to_an_edit(anon_env, monkeypatch):
    monkeypatch.setattr(anon.family_link, "get_setting", lambda key, default=None: "admins")
    monkeypatch.setattr(anon, "get_conversation_for_relay", lambda chat, message: 3)
    update = _edited_update(OWNER)
    with pytest.raises(anon.ApplicationHandlerStop):
        run(anon.edited_message(update, SimpleNamespace(bot=_AnonBot())))
    assert update.edited_message.replies == [anon.i18n.t("en", "edit_not_relayed")]

    update = _edited_update(GUEST)
    with pytest.raises(anon.ApplicationHandlerStop):
        run(anon.edited_message(update, SimpleNamespace(bot=_AnonBot())))
    assert update.edited_message.replies == [] and anon_env["shown"] == ["✏️ The edit has been passed on."]


def _delete_update(user_id, target_from=None, reply=True):
    message = SimpleNamespace(chat_id=user_id, message_id=50, replies=[])

    async def reply_text(text, **_):
        message.replies.append(text)

    message.reply_text = reply_text
    message.reply_to_message = (SimpleNamespace(message_id=10, from_user=SimpleNamespace(id=target_from or user_id))
                                if reply else None)
    return SimpleNamespace(message=message, effective_user=SimpleNamespace(id=user_id),
                           effective_chat=SimpleNamespace(id=user_id, type="private"))


@pytest.mark.usefixtures("databases")
def test_delete_removes_both_copies_and_leaves_the_owner_a_line_to_block_from(anon_env, monkeypatch):
    monkeypatch.setattr(anon.family_link, "get_setting", lambda key, default=None: "admins")
    bot = _AnonBot()
    update = _delete_update(GUEST)
    run(anon.delete_command(update, SimpleNamespace(bot=bot)))
    deleted = [(a["chat_id"], a["message_id"]) for n, a in bot.calls if n == "delete_message"]
    assert deleted == [(OWNER, 77), (GUEST, 10), (GUEST, 50)]
    assert anon_env["forgotten"] == [(OWNER, [77]), (GUEST, [10])]
    marker = [a for n, a in bot.calls if n == "send_message"][0]
    assert marker["chat_id"] == OWNER and "deleted by its sender" in marker["text"]
    assert marker["disable_notification"] and marker["reply_markup"].inline_keyboard[0][0].text == "\U0001f6ab Block"
    assert anon_env["recorded"] == [(OWNER, [555], 3)] and anon_env["shown"] == ["🗑 Deleted on both sides."]


@pytest.mark.usefixtures("databases")
def test_delete_refuses_what_it_should(anon_env, monkeypatch):
    monkeypatch.setattr(anon.family_link, "get_setting", lambda key, default=None: "admins")
    update = _delete_update(GUEST, reply=False)
    run(anon.delete_command(update, SimpleNamespace(bot=_AnonBot())))
    assert update.message.replies == [anon.i18n.t("en", "delete_how")]

    update = _delete_update(GUEST, target_from=12345)
    run(anon.delete_command(update, SimpleNamespace(bot=_AnonBot())))
    assert update.message.replies == [anon.i18n.t("en", "delete_only_own")]

    bot = _AnonBot(fail={"delete_message": anon.BadRequest("Message can't be deleted for everyone")})
    update = _delete_update(GUEST)
    run(anon.delete_command(update, SimpleNamespace(bot=bot)))
    assert update.message.replies == [anon.i18n.t("en", "delete_too_old")] and anon_env["forgotten"] == []

    anon_env["route"] = _route(blocked=True)
    update = _delete_update(GUEST)
    run(anon.delete_command(update, SimpleNamespace(bot=_AnonBot())))
    assert update.message.replies == [anon.i18n.t("en", "delete_failed")]


@pytest.mark.usefixtures("databases")
def test_delete_does_not_exist_for_those_without_it(anon_env, monkeypatch):
    monkeypatch.setattr(anon.family_link, "get_setting", lambda key, default=None: "admins")
    run(anon.delete_command(_delete_update(OWNER), SimpleNamespace(bot=_AnonBot())))
    assert anon_env["shown"] == ["unknown command"]


@pytest.mark.usefixtures("databases")
def test_the_menus_follow_the_switch():
    public, admin = anon._menus("admins")
    assert "delete" not in [c.command for c in public] and "delete" in [c.command for c in admin]
    public, admin = anon._menus("everyone")
    assert "delete" in [c.command for c in public] and "delete" not in [c.command for c in admin]
    assert "editing" in [c.command for c in anon._menus("off")[1]]


@pytest.mark.usefixtures("databases")
def test_the_edit_texts_are_complete():
    for lang in ("en", "uz", "ru"):
        for key in ("edit_relayed", "edit_not_relayed_parts", "delete_how", "delete_only_own",
                    "delete_not_relayed", "delete_too_old", "delete_failed", "deleted_both",
                    "delete_marker", "help_edits"):
            assert anon.i18n.t(lang, key) and "{" not in anon.i18n.t(lang, key), (lang, key)
        if lang != "en":
            assert "delete" in anon.i18n.COMMAND_MENU[lang]


@pytest.mark.usefixtures("databases")
def test_help_mentions_edits_only_once_they_are_for_everyone():
    anon._edits_cache.update(mode="admins")
    assert "/delete as a reply" not in anon.build_help_text("en", full=True)
    anon._edits_cache.update(mode="everyone")
    assert "/delete as a reply" in anon.build_help_text("en", full=True)
    anon._edits_cache.update(mode="admins", at=None)


@pytest.mark.usefixtures("databases")
def test_the_route_names_every_twin_in_the_other_chat_only():
    conv = anon_db.start_new_anon_conversation(OWNER, GUEST)
    anon_db.record_relay_and_touch(conv["id"], OWNER, [200, 201], GUEST, [10], 201, 10)
    anon_db.record_relay_and_touch(conv["id"], OWNER, [202], GUEST, [11], 202, 11)
    route = anon_db.get_edit_route(GUEST, 10)
    assert route["twins"] == [200, 201] and route["owner_user_id"] == OWNER
    assert route["follower_user_id"] == GUEST and not route["blocked"]
    assert anon_db.get_edit_route(OWNER, 202)["twins"] == [11]
    assert anon_db.get_edit_route(GUEST, 999) is None

    anon_db.set_anon_blocked(OWNER, GUEST, True)
    assert anon_db.get_edit_route(GUEST, 10)["blocked"]

    anon_db.forget_anon_relays(OWNER, [200, 201])
    assert anon_db.get_edit_route(GUEST, 10)["twins"] == []
