"""What the review of 3.1.0 found (2026-12-26): a bar that a failed answer let through, an X link whose
refusal was replaced by a picture, a donor's large copy deciding for everybody, one quality had making every
other free, a refund for a stored file already on its way."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from conftest import load
from telegram import Chat, Message, Update, User
from telegram.error import RetryAfter
from telegram.ext import ApplicationBuilder, MessageHandler, TypeHandler, filters
from test_anon_reports import GUEST, anon, family
from test_large_terms_and_store import again, free
from test_quality_picker import FakeLive, context_for, picker, update_for
from test_refresh_and_large import TIKTOK, large
from test_sent_files import VIDEO_ID, db, store

assert again and anon and db and family and free and large and picker and store   # fixtures
MB = 1024 * 1024
TWEET = "https://x.com/a/status/1234567890"
SPAWN = load("downloader_bot", "bot")._spawn_download


def _no_free_ones(bot, monkeypatch):
    monkeypatch.setattr(bot.large_files, "FREE_COUNT", 0)
    monkeypatch.setattr(bot, "get_lossless_enabled", lambda _user: False)
    monkeypatch.setattr(bot, "get_large_files_enabled", lambda _user: True)


def _nothing_worked(bot, platform, kind):
    return bot.resolvers.NothingWorked(platform, {"route": bot.resolvers.ProviderFailed("no", kind=kind)})


def _stored(bot_db, store, link, size, lossless=False, platform="tiktok"):
    bot_db.sent_files_put(store.post_key(platform, link, lossless), store.encode_items([("video", VIDEO_ID)]), size)


@pytest.mark.parametrize("fails", [False, True])
def test_a_barred_account_is_stopped_even_when_it_cannot_be_told(anon, monkeypatch, fails):
    anon.db.set_banned(GUEST, True)
    reached = []

    async def reply(*_a, **_k):
        if fails:
            raise RetryAfter(3)

    async def scenario():
        app = ApplicationBuilder().token("1:x").build()
        app._initialized = True

        async def handler(update, _context):
            reached.append(update.message.text)

        app.add_handler(TypeHandler(Update, anon.bot.bar_gate), group=-3)
        app.add_handler(MessageHandler(filters.ALL, handler))
        message = Message(1, datetime.now(timezone.utc), Chat(GUEST, "private"), from_user=User(GUEST, "g", False),
                          text="hello")
        await app.process_update(Update(1, message=message))

    monkeypatch.setattr(Message, "reply_text", reply)
    try:
        asyncio.run(scenario())
    finally:
        anon.db.set_banned(GUEST, False)
    assert reached == []


@pytest.mark.parametrize("answer, cards", [(None, 1), (False, 0), (True, 0)])
def test_an_x_link_becomes_a_picture_only_when_no_media_was_found(picker, monkeypatch, answer, cards):
    bot, _ = picker
    drawn = []

    async def resolved(*_a, **_k):
        return answer

    async def tweet(_url):
        return {"user": {"screen_name": "a", "name": "A"}, "text": "hi", "favorite_count": 1}

    async def image(*args, **_k):
        drawn.append(args[3])

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(bot, "_resolve_and_send", resolved)
    monkeypatch.setattr(bot.platforms, "fetch_tweet_syndication", tweet)
    monkeypatch.setattr(bot, "_reply_image_with_button", image)
    monkeypatch.setattr(bot, "_after_send", nothing)
    asyncio.run(bot._handle_twitter(update_for(), context_for(), TWEET))
    assert len(drawn) == cards and FakeLive.made[-1].deleted == bool(cards)


@pytest.mark.parametrize("kind, answer", [("missing", None), ("blocked", None), ("too_long", False)])
def test_what_a_quiet_fetch_answers(free, store, picker, monkeypatch, kind, answer):
    bot, (_, seen) = free.bot, picker
    store.configure("123456:test-token")
    monkeypatch.setattr(bot, "_resolve_and_send", seen["real_send"])

    async def fails(platform, *_a, **_k):
        raise _nothing_worked(bot, platform, kind)

    async def refused(*_a, **_k):
        return False

    monkeypatch.setattr(bot.resolvers, "resolve", fails)
    monkeypatch.setattr(bot, "_large_download", refused)
    got = asyncio.run(bot._resolve_and_send(update_for(), context_for(), "twitter", TWEET, status=FakeLive(""),
                                            quiet_if_missing=True))
    assert got is answer


@pytest.mark.parametrize("too_long", [False, True])
def test_a_donors_large_copy_is_used_only_when_no_free_version_exists(free, store, picker, monkeypatch, too_long):
    bot, (_, seen) = free.bot, picker
    store.configure("123456:test-token")
    monkeypatch.setattr(bot, "_resolve_and_send", seen["real_send"])
    _no_free_ones(bot, monkeypatch)
    _stored(free.db, store, TWEET, 60 * MB, platform="twitter")
    asked, resent = [], []

    async def limited(_user):
        return True

    async def resolve(platform, *_a, **_k):
        asked.append(platform)
        raise _nothing_worked(bot, platform, "too_long" if too_long else "blocked")

    real = bot._resend_by_file_id

    async def resend(*args, **kwargs):
        if kwargs.get("beyond"):
            resent.append(len(asked))
        return await real(*args, **kwargs)

    async def send_media(*_a, **_k):
        return None

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(bot, "_limited", limited)
    monkeypatch.setattr(bot.resolvers, "resolve", resolve)
    monkeypatch.setattr(bot, "_resend_by_file_id", resend)
    monkeypatch.setattr(bot, "_send_media", send_media)
    monkeypatch.setattr(bot, "_after_send", nothing)
    got = asyncio.run(bot._resolve_and_send(update_for(), context_for(), "twitter", TWEET, status=FakeLive("")))
    assert asked == ["twitter"]
    # the large copy is looked at after the route, and only when the route had nothing free
    assert resent == ([1] if too_long else [])
    assert got is too_long and bool(free.ledger) is too_long


def test_having_had_one_quality_says_nothing_about_another(free, store, monkeypatch):
    bot = free.bot
    store.configure("123456:test-token")
    _no_free_ones(bot, monkeypatch)
    user = update_for().effective_user.id
    _stored(free.db, store, TIKTOK + "#bestpaid", 1900 * MB, lossless=True)
    asyncio.run(bot._note_had(user, "tiktok", TIKTOK + "#q480#free"))
    assert asyncio.run(bot._had_before(user, "tiktok", TIKTOK + "#q480"))
    assert not asyncio.run(bot._had_before(user, "tiktok", TIKTOK + "#bestpaid"))

    async def send_media(*_a, **_k):
        return None

    monkeypatch.setattr(bot, "_send_media", send_media)
    assert asyncio.run(bot._resend_by_file_id(update_for(), context_for(), "en", FakeLive(""), "tiktok",
                                              TIKTOK + "#bestpaid", True))
    assert [amount for amount, *_ in free.ledger] == [-19]


@pytest.mark.parametrize("by_person", [True, False])
def test_a_stored_file_on_its_way_is_a_large_download_to_cancel(free, store, monkeypatch, by_person):
    bot = free.bot
    store.configure("123456:test-token")
    _no_free_ones(bot, monkeypatch)
    _stored(free.db, store, TIKTOK, 397 * MB)
    update, status = update_for(), FakeLive("")
    user, on_its_way = update.effective_user.id, []

    async def send_media(*_a, **_k):
        on_its_way.append(1)
        await asyncio.sleep(5)

    monkeypatch.setattr(bot, "_send_media", send_media)

    async def scenario():
        tasks = []
        context = SimpleNamespace(user_data={}, bot=SimpleNamespace(), application=SimpleNamespace(
            create_task=lambda job, update=None: tasks.append(asyncio.ensure_future(job))))

        async def work():
            await bot._resend_by_file_id(update, context, "en", status, "tiktok", TIKTOK, None)

        SPAWN(context, update, work)
        for _ in range(300):
            if on_its_way:
                break
            await asyncio.sleep(0.01)
        assert on_its_way
        assert bot.cancel_downloads(user) == 0    # not an ordinary one: /cancel asks about it
        if by_person:
            assert bot.cancel_large(user) == 1
        else:
            tasks[0].cancel()                     # a shutdown
        await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(scenario())
    assert [amount for amount, *_ in free.ledger] == ([-19] if by_person else [-19, 19])
    assert user not in bot._large_jobs
