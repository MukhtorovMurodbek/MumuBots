"""3.1.0: the bot's name and a link typed in any chat put the post there: at once when it was sent before,
else a line that turns into the post, or into the bare link when the post cannot be had."""
import asyncio
from types import SimpleNamespace

import pytest

from conftest import connect, load, unadvertised
from test_sent_files import VIDEO_ID, db, store

assert db and store

DOWNLOADER = "downloader_bot"
TIKTOK = "https://www.tiktok.com/@name/video/7714207065689853198"
PERSON, OPERATOR = 6161, 6900


class FakeBot:
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    def __getattr__(self, name):
        async def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if name in self.fail:
                raise RuntimeError("no")
            video = SimpleNamespace(file_id=VIDEO_ID) if name == "send_video" else None
            return SimpleNamespace(message_id=77, video=video, animation=None, photo=None)
        return call

    def names(self):
        return [name for name, _, _ in self.calls]


@pytest.fixture()
def inlined(db, store, monkeypatch, tmp_path):
    bot = load(DOWNLOADER, "bot")
    db.init_db()
    bot.family_link.init_family_schema()
    with connect() as conn:
        for table in ("sent_files", "download_events", "settings", "star_transactions"):
            conn.execute(f"DELETE FROM {db.DB_SCHEMA}.{table}")
        conn.commit()
    monkeypatch.setattr(bot, "ADMIN_IDS", {OPERATOR})
    monkeypatch.setattr(bot, "BOT_USERNAME", "dl_bot")
    monkeypatch.setattr(bot, "_disk_room", lambda mb: True)
    monkeypatch.setattr(bot, "_user_pending", {})
    monkeypatch.setattr(bot.shared_features, "_notice_language", lambda user, code: "en")
    stats, asked = [], []
    monkeypatch.setattr(bot, "note_stat", lambda *a: stats.append(a))
    monkeypatch.setattr(bot, "note_job", lambda ok: stats.append(("job", ok)))
    path = tmp_path / "clip.mp4"

    async def resolve(platform, url, **kwargs):
        asked.append((platform, url, kwargs))
        if state.error:
            raise state.error
        item = SimpleNamespace(kind="video", filename="clip.mp4", url="x")
        return SimpleNamespace(items=[item] * state.count, provider="fake")

    async def download(item, **_):
        path.write_bytes(b"video")
        return str(path)

    async def shape(path, probing):
        return {"width": 1, "height": 2}

    async def too_long(items, paths):
        return state.long

    monkeypatch.setattr(bot.resolvers, "resolve", resolve)
    monkeypatch.setattr(bot.resolvers, "download", download)
    monkeypatch.setattr(bot, "_video_shape", shape)
    monkeypatch.setattr(bot, "_too_long_here", too_long)
    state = SimpleNamespace(bot=bot, db=db, stats=stats, asked=asked, path=path, error=None, count=1, long=False)
    return state


def _ask(state, text):
    answers = []

    async def answer(results, **kwargs):
        answers.append((results, kwargs))

    user = SimpleNamespace(id=PERSON, language_code="en")
    asyncio.run(state.bot.inline_query(SimpleNamespace(
        inline_query=SimpleNamespace(query=text, from_user=user, answer=answer)), None))
    return answers[0]


def _pick(state, result_id="fetch", text=TIKTOK, message_id="inline-1", bot=None):
    bot, tasks = bot or FakeBot(), []
    user = SimpleNamespace(id=PERSON, language_code="en")
    update = SimpleNamespace(effective_user=user, chosen_inline_result=SimpleNamespace(
        result_id=result_id, from_user=user, inline_message_id=message_id, query=text))
    context = SimpleNamespace(bot=bot, application=SimpleNamespace(
        create_task=lambda job, update=None: tasks.append(asyncio.ensure_future(job))))

    async def run():
        await state.bot.inline_chosen(update, context)
        await asyncio.gather(*tasks)

    asyncio.run(run())
    return bot


def test_nothing_but_a_hint_without_a_link_or_for_the_site_left_out(inlined):
    for text, words in (("", "Add a link"), ("look", "Add a link"),
                        (f"https://www.{unadvertised()[0]}.com/watch?v=abcdefghijk", "Not available in inline mode")):
        results, kwargs = _ask(inlined, text)
        assert results == [] and words in kwargs["button"].text and kwargs["button"].start_parameter
        assert kwargs["is_personal"] is True


def test_a_link_is_a_line_with_a_button_then_the_video_and_the_upload_is_deleted(inlined):
    results, kwargs = _ask(inlined, "see " + TIKTOK)
    line, = results
    assert kwargs["button"] is None and line.id == "fetch" and TIKTOK in line.input_message_content.message_text
    assert line.reply_markup is not None, "without a button Telegram does not name the message to the bot"

    bot = _pick(inlined)
    assert bot.names() == ["send_video", "edit_message_media", "delete_message"]
    assert bot.calls[0][1][0] == OPERATOR and bot.calls[0][2]["disable_notification"]
    media, where = bot.calls[1][1][0], bot.calls[1][2]
    assert media.media == VIDEO_ID and where == {"inline_message_id": "inline-1"} and "copyright" in media.caption
    assert bot.calls[2][1] == (OPERATOR, 77) and not inlined.path.exists()
    assert inlined.asked[0][2] == {"free": True}, "the free limits hold here too"
    assert ("link_place", "inline") in inlined.stats and ("job", True) in inlined.stats
    assert inlined.db.download_allowance(PERSON)["allowed"]

    # The same post again is the video itself, and picking it only counts.
    (kept,), _ = _ask(inlined, TIKTOK)
    assert (kept.id, kept.video_file_id) == ("kept", VIDEO_ID)
    assert _pick(inlined, "kept", message_id=None).calls == [] and len(inlined.asked) == 1
    with connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {inlined.db.DB_SCHEMA}.download_events").fetchone()[0] == 2


def test_what_cannot_be_had_becomes_the_link(inlined):
    resolvers = inlined.bot.resolvers
    link = ("edit_message_text", (TIKTOK,), {"inline_message_id": "inline-1"})
    inlined.long = True
    assert _pick(inlined).calls == [link]
    inlined.long, inlined.error = False, resolvers.NothingWorked("tiktok", {})
    assert _pick(inlined).calls == [link]
    inlined.error = None
    broken = _pick(inlined, bot=FakeBot(fail=("edit_message_media",)))
    assert broken.names() == ["send_video", "edit_message_media", "delete_message", "edit_message_text"]


def test_an_album_sends_the_first_and_says_how_many(inlined):
    inlined.count = 4
    bot = _pick(inlined)
    assert "1 of 4. The whole album: @dl_bot" in bot.calls[1][1][0].caption
    (again,), _ = _ask(inlined, TIKTOK)
    assert again.id == "fetch", "a part of an album is not kept as the post"


def test_a_spent_allowance_offers_nothing_and_fetches_nothing(inlined, monkeypatch):
    monkeypatch.setattr(inlined.bot, "download_allowance", lambda user: {"allowed": False})
    results, kwargs = _ask(inlined, TIKTOK)
    assert results == [] and "limit" in kwargs["button"].text
    assert _pick(inlined).names() == ["edit_message_text"] and inlined.asked == []


def test_the_texts_fit_and_are_in_every_language(inlined):
    i18n = inlined.bot.i18n
    for lang in ("en", "uz", "ru"):
        for key in ("inline_hint", "inline_not_here", "inline_limit"):
            assert 0 < len(i18n.t(lang, key)) <= 64, (lang, key)
        for full in (False, True):
            assert "@dl_bot" in inlined.bot.build_help_text(lang, full)


def test_its_own_message_in_a_chat_with_the_bot_is_not_a_link_to_fetch(inlined, monkeypatch):
    from datetime import datetime, timezone
    from telegram import Chat, Message, Update, User
    added = []

    class App:
        def add_handler(self, handler, group=0):
            added.append((group, handler))

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    class Builder:
        def __getattr__(self, name):
            return lambda *args, **kwargs: App() if name == "build" else self

    bot = inlined.bot
    monkeypatch.setattr(bot, "BOT_TOKEN", "1:test")
    monkeypatch.setattr(bot, "ApplicationBuilder", Builder)
    for name in ("attach_problem_reports", "attach_maintenance"):
        monkeypatch.setattr(bot, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(bot.shared_features, "per_user_updates", lambda builder, prefix: builder)
    monkeypatch.setattr(bot.lifecycle, "install", lambda *args, **kwargs: None)
    monkeypatch.setattr(bot.lifecycle, "persistence", lambda: None)
    monkeypatch.setattr(bot.family_link, "attach", lambda *args, **kwargs: None)
    bot.main()
    group, own = next((g, h) for g, h in added if getattr(h, "callback", None) is bot.own_inline_message)
    links = [g for g, h in added if getattr(h, "callback", None) in (bot.handle_link, bot.group_router, bot.channel_router)]
    assert len(links) == 3 and all(group < other for other in links)
    assert [g for g, _ in added].count(group) == 1, "one handler runs per group"
    now, person, me = datetime.now(timezone.utc), User(PERSON, "A", False), User(1, "dl", True, username="dl_bot")
    for via, stopped in ((me, True), (None, False), (User(2, "other", True, username="other_bot"), False)):
        for chat in (Chat(PERSON, "private"), Chat(-5, "supergroup")):
            message = Message(1, now, chat, from_user=person, text=TIKTOK, via_bot=via)
            assert bool(own.check_update(Update(1, message=message))) is stopped
