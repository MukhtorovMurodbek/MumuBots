"""3.1.0: free large downloads, so many a week and the unused ones kept, a stored large file sent for its
price and to the same person again for nothing, and a file-id store that finds more posts sooner: share links followed to their post, videos
without sound, and a quick question whether an old post is still there."""
import asyncio
import itertools
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from conftest import connect, load
from test_quality_picker import FakeLive, context_for, picker, update_for
from test_refresh_and_large import TIKTOK, large, _cancel_while
from test_sent_files import VIDEO_ID, db, store

assert picker and large and db and store

DOWNLOADER = "downloader_bot"
PERSON = 4242
MB = 1024 * 1024


@pytest.fixture()
def free(large, db, monkeypatch):
    """The large-download fixture with the free ones on, counted in the real database."""
    bot, ledger, stored, gate = large
    db.init_db()
    with connect() as conn:
        conn.execute(f"DELETE FROM {db.DB_SCHEMA}.settings")
        conn.execute(f"DELETE FROM {db.DB_SCHEMA}.large_had")
        conn.execute(f"DELETE FROM {db.DB_SCHEMA}.large_free_days")
        conn.commit()
    monkeypatch.setattr(bot.large_files, "FREE_COUNT", 2)
    monkeypatch.setattr(bot.large_files, "FREE_KEEP", 2)
    monkeypatch.setattr(bot, "get_large_files_enabled", db.get_large_files_enabled)
    return SimpleNamespace(bot=bot, db=db, ledger=ledger, stored=stored, gate=gate)


_posts = itertools.count(8800000000000000000)


def _download(bot, status=None, url=None):
    """Another post each time, unless one is named: the same one again is another matter (below)."""
    status = status or FakeLive("")
    user = update_for().effective_user.id
    url = url or f"https://www.tiktok.com/@name/video/{next(_posts)}"
    done = asyncio.run(bot._large_download(update_for(), context_for(), status, "en", "tiktok", url))
    return done, status, user


def test_the_first_two_are_free_without_a_switch_then_the_switch_is_offered(free):
    bot, db = free.bot, free.db
    done, status, user = _download(bot)
    assert done and free.ledger == [] and "sent free" in status.text and status.text.endswith("left: 1.")
    done, status, _ = _download(bot)
    assert done and status.text.endswith("left: 0.")
    done, status, _ = _download(bot)
    assert not done and "Switch on large files" in status.text and free.ledger == []
    assert db.free_large_left(user, 2, 2) == 0 and db.free_large_mb_this_week() == 2
    # Switched on, the third costs its price.
    db.set_large_files_enabled(user, True)
    done, status, _ = _download(bot)
    assert done and free.ledger == [(-19, "spend", "large download, 1 MB")]


def test_one_that_is_not_delivered_is_not_used_up(free, monkeypatch):
    bot, db = free.bot, free.db

    async def broken(*_a, **_k):
        raise RuntimeError("no")

    sender = bot._send_large
    monkeypatch.setattr(bot, "_send_large", broken)
    done, status, user = _download(bot)
    assert not done and "still there" in status.text and db.free_large_left(user, 2, 2) == 2
    monkeypatch.setattr(bot, "_send_large", sender)
    for where in ("fetch", "send"):
        free.gate.update(fetch=None, send=None, at=None)
        _, out = _cancel_while(bot, where, free.gate, shutdown=True)
        assert out["result"] == "cancelled" and db.free_large_left(user, 2, 2) == 2 and free.ledger == []


def test_a_persons_own_cancel_uses_the_free_one_up(free):
    bot, db = free.bot, free.db
    user = update_for().effective_user.id
    for where, left in (("fetch", 1), ("send", 0)):
        free.gate.update(fetch=None, send=None, at=None)
        status, out = _cancel_while(bot, where, free.gate)
        assert out["result"] is False and f"The free one is used up; left: {left}." in status.text
        assert db.free_large_left(user, 2, 2) == left and free.ledger == []


def test_the_limit_for_everybody_stops_the_free_ones_until_monday(free, monkeypatch):
    bot, db = free.bot, free.db
    monkeypatch.setattr(bot.large_files, "FREE_WEEK_MB", 100)
    db.add_free_large_mb(60)
    db.add_free_large_mb(40)
    done, status, user = _download(bot)
    assert not done and "used up" in status.text and "Monday" in status.text and "Switch on" in status.text
    assert db.free_large_left(user, 2, 2) == 2
    # What was sent before this Monday is last week's.
    with connect() as conn:
        conn.execute(f"UPDATE {db.DB_SCHEMA}.large_free_days SET day = {db._THIS_WEEK} - 1")
        conn.commit()
    assert db.free_large_mb_this_week() == 0 and _download(bot)[0]


def test_the_free_ones_start_again_on_monday(free):
    bot, db = free.bot, free.db
    _download(bot)
    _, _, user = _download(bot)
    assert db.free_large_left(user, 2, 2) == 0

    def last_week():
        with connect() as conn:
            conn.execute(f"UPDATE {db.DB_SCHEMA}.settings SET large_free_week = {db._THIS_WEEK} - 7")
            conn.commit()

    last_week()
    assert db.free_large_left(user, 2, 2) == 2
    # One from last week, given back now, adds nothing; and the next one taken is the first of two.
    db.give_back_free_large(user, 2, 2)
    assert db.free_large_left(user, 2, 2) == 2
    assert [db.take_free_large(user, 2, 2) for _ in range(3)] == [1, 0, None]


def test_one_cancelled_while_it_is_sent_still_counts_against_the_week(free):
    bot, db = free.bot, free.db
    free.gate.update(fetch=None, send=None, at=None)
    _, out = _cancel_while(bot, "send", free.gate)
    assert out["result"] is False and db.free_large_mb_this_week() == 1


def _weeks_on(db, weeks):
    with connect() as conn:
        conn.execute(f"UPDATE {db.DB_SCHEMA}.settings SET large_free_week = large_free_week - {7 * weeks}")
        conn.commit()


def test_an_unused_one_is_kept_for_the_next_weeks_three_at_a_time(free):
    db, rule = free.db, (1, 3)
    assert db.free_large_left(PERSON, *rule) == 1
    assert db.take_free_large(PERSON, *rule) == 0 and db.take_free_large(PERSON, *rule) is None
    for left in (1, 2, 3, 3):
        _weeks_on(db, 1)
        assert db.free_large_left(PERSON, *rule) == left
    assert [db.take_free_large(PERSON, *rule) for _ in range(4)] == [2, 1, 0, None]
    _weeks_on(db, 9)
    assert db.free_large_left(PERSON, *rule) == 3, "never more than three"
    db.take_free_large(PERSON, *rule)
    db.give_back_free_large(PERSON, *rule)
    db.give_back_free_large(PERSON, *rule)
    assert db.free_large_left(PERSON, *rule) == 3


def test_one_over_a_gigabyte_takes_two_the_second_from_next_week_if_need_be(free, monkeypatch):
    bot, db, rule = free.bot, free.db, (1, 3)
    monkeypatch.setattr(bot.large_files, "FREE_COUNT", 1)
    monkeypatch.setattr(bot.large_files, "FREE_KEEP", 3)
    monkeypatch.setattr(bot.large_files, "FREE_BIG_MB", 0.0001)
    done, status, user = _download(bot)
    assert done and "takes two free downloads; left: 0." in status.text and db.free_large_left(user, *rule) == 0
    _weeks_on(db, 1)
    assert db.free_large_left(user, *rule) == 0 and db.take_free_large(user, *rule) is None
    _weeks_on(db, 1)
    assert db.free_large_left(user, *rule) == 1
    _weeks_on(db, 2)
    done, status, _ = _download(bot)
    assert done and status.text.endswith("left: 1.") and db.free_large_left(user, *rule) == 1, "two of the three kept"

    # One that is not delivered gives both back.
    async def broken(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(bot, "_send_large", broken)
    assert not _download(bot)[0] and db.free_large_left(user, *rule) == 1


def test_two_at_once_cannot_both_be_the_last(free):
    db = free.db
    assert [db.take_free_large(PERSON, 2, 2) for _ in range(3)] == [1, 0, None]
    db.give_back_free_large(PERSON, 2, 2)
    assert db.take_free_large(PERSON, 2, 2) == 0
    assert db.take_free_large(PERSON, 0, 0) is None


# ── a stored large file ──────────────────────────────────────────────────────

@pytest.fixture()
def again(free, store, monkeypatch):
    bot, db = free.bot, free.db
    store.configure("123456:test-token")
    sent = []

    async def send_media(update, context, items, lang, **kwargs):
        sent.append((items[0][0].file_id, kwargs["lossless"]))

    monkeypatch.setattr(bot, "_send_media", send_media)
    monkeypatch.setattr(bot, "get_lossless_enabled", lambda user_id: False)
    db.sent_files_put(store.post_key("tiktok", TIKTOK, False), store.encode_items([("video", VIDEO_ID)]), 397 * MB)

    def run():
        status = FakeLive("")
        done = asyncio.run(bot._resend_by_file_id(update_for(), context_for(), "en", status, "tiktok", TIKTOK, None))
        return done, status

    return SimpleNamespace(run=run, sent=sent, **vars(free))


def test_a_stored_large_file_costs_a_free_one_and_the_same_person_nothing_the_next_time(again):
    user = update_for().effective_user.id
    done, status = again.run()
    assert done is True and again.ledger == [] and "397 MB, sent free" in status.text
    assert again.db.free_large_mb_this_week() == 0, "nothing left the server, so the week's limit is untouched"
    for _ in range(3):
        done, status = again.run()
        assert done is True and status.text == "📦 397 MB, sent again. Nothing has been consumed."
    assert again.db.free_large_left(user, 2, 2) == 1 and again.ledger == [] and len(again.sent) == 4


def test_to_somebody_new_a_stored_large_file_costs_its_price(again, store):
    user = update_for().effective_user.id
    again.db.set_large_files_enabled(user, True)
    again.db.note_had_large(user + 1, store.refresh_key("tiktok", TIKTOK))
    for _ in range(2):
        again.db.take_free_large(user, 2, 2)
    done, status = again.run()
    assert done is True and again.ledger == [(-19, "spend", "large download, 397 MB")] and "⚡19 for it" in status.text
    assert again.run()[0] is True and len(again.ledger) == 1, "paid for once"


def _tap(bot, context, answer, status):
    """A tap on the question's button, and the job it starts, run to its end."""
    (token, _), = context.user_data["again"].items()
    shown, work = [], []

    async def answered(text=None, show_alert=False):
        shown.append(text)

    async def say(message, _bot, text, **_k):
        shown.append(text)

    update = update_for()
    update.callback_query = SimpleNamespace(data=f"again:{answer}:{token}", answer=answered, message="the question")

    async def run():
        await bot.again_callback(update, context)
        for job in work:
            await job()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bot, "_spawn_download", lambda _context, _update, job, in_flight=None: work.append(job))
        patch.setattr(bot.LiveMessage, "adopt", lambda message: status, raising=False)
        patch.setattr(bot, "edit_in_place", say)
        asyncio.run(run())
    return shown


def test_the_same_link_is_asked_about_before_it_is_fetched_and_paid_for_again(again, monkeypatch):
    bot, db, user = again.bot, again.db, update_for().effective_user.id
    assert _download(bot, url=TIKTOK)[0] and db.free_large_left(user, 2, 2) == 1
    ran = []

    async def resolve_and_send(update, context, platform, url, status=None, duration=None):
        ran.append((platform, url, bot._AGREED.get(), duration))
        return await bot._large_download(update, context, status, "en", platform, url)

    async def no_refusal(*_a):
        return None

    monkeypatch.setattr(bot, "_resolve_and_send", resolve_and_send)
    monkeypatch.setattr(bot, "refuse_new_work", no_refusal)

    def ask():
        context, status = context_for(), FakeLive("")
        done = asyncio.run(bot._large_download(update_for(), context, status, "en", "tiktok", TIKTOK, duration=600))
        assert not done and status.text == "⚠️ This action will consume a free download (left: 1)."
        return context, status

    context, status = ask()
    assert _tap(bot, context, "no", status) == [None, "Nothing has been consumed."]
    assert ran == [] and db.free_large_left(user, 2, 2) == 1 and context.user_data["again"] == {}
    context, status = ask()
    _tap(bot, context, "go", status)
    assert ran == [("tiktok", TIKTOK, True, 600)] and "sent free" in status.text
    assert db.free_large_left(user, 2, 2) == 0
    # With no free one left it is the ⚡ that are asked about, and nothing at all with large files off.
    db.set_large_files_enabled(user, True)
    status = _download(bot, url=TIKTOK)[1]
    assert status.text == "⚠️ This action will consume MumuCredits: at least ⚡19." and again.ledger == []
    db.set_large_files_enabled(user, False)
    assert "Switch on large files" in _download(bot, url=TIKTOK)[1].text


def test_a_refresh_is_asked_about_too(again):
    bot = again.bot
    token = bot._REFRESH.set(bot._Refresh("tiktok", TIKTOK))
    try:
        status = _download(bot, url=TIKTOK)[1]
    finally:
        bot._REFRESH.reset(token)
    assert "will consume a free download (left: 2)" in status.text and again.stored == []


def test_a_stored_large_file_is_refused_like_a_new_one(again):
    again.db.take_free_large(update_for().effective_user.id, 2, 2)
    again.db.take_free_large(update_for().effective_user.id, 2, 2)
    done, status = again.run()
    assert done is False and "Switch on large files" in status.text and again.sent == []


def test_a_send_that_fails_gives_the_price_back(again, monkeypatch):
    from telegram.error import BadRequest, Forbidden
    user = update_for().effective_user.id
    again.db.set_large_files_enabled(user, True)

    async def blocked(*_a, **_k):
        raise Forbidden("blocked")

    monkeypatch.setattr(again.bot, "_send_media", blocked)
    assert again.run()[0] is False and again.db.free_large_left(user, 2, 2) == 2
    monkeypatch.setattr(again.bot.large_files, "FREE_COUNT", 0)
    assert again.run()[0] is False
    assert [row[0] for row in again.ledger] == [-19, 19]

    async def refused(*_a, **_k):
        raise BadRequest("Wrong file identifier")

    monkeypatch.setattr(again.bot, "_send_media", refused)
    assert again.run()[0] is None, "the post is fetched as usual"
    assert [row[0] for row in again.ledger] == [-19, 19, -19, 19]


def test_somebody_who_gets_files_uncompressed_finds_the_stored_large_video(again, monkeypatch):
    monkeypatch.setattr(again.bot, "get_lossless_enabled", lambda user_id: True)
    assert again.run()[0] is True and again.sent == [(VIDEO_ID, False)]


# ── what the store finds ─────────────────────────────────────────────────────

def test_one_post_is_one_row_whatever_its_link(store):
    key = lambda platform, url: store.post_key(platform, url, False)  # noqa: E731
    assert key("tiktok", "https://www.tiktok.com/@a/video/123") == key("tiktok", "https://www.tiktok.com/@b.c/video/123")
    assert key("tiktok", "https://www.tiktok.com/@a/video/123") != key("tiktok", "https://www.tiktok.com/@a/video/124")
    posts = ["https://www.reddit.com/r/aww/comments/90bu6w/a_title/", "https://www.reddit.com/r/aww/comments/90bu6w",
             "https://redd.it/90bu6w"]
    assert len({key("reddit", post) for post in posts}) == 1
    assert key("reddit", posts[0]) != key("reddit", posts[0] + "#q720")


@pytest.fixture()
def web(monkeypatch):
    platforms = load(DOWNLOADER, "platforms")
    asked, answers = [], {}

    def answer(request):
        asked.append(str(request.url))
        to = answers.get(str(request.url))
        if isinstance(to, Exception):
            raise to
        return httpx.Response(302, headers={"location": to}) if to else httpx.Response(200, text="a page")

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True)
    monkeypatch.setattr(platforms, "client", lambda: client)
    return SimpleNamespace(link=lambda platform, url: asyncio.run(platforms.full_link(platform, url)),
                           asked=asked, answers=answers)


def test_a_share_link_is_followed_to_its_post(web):
    web.answers.update({
        "https://vt.tiktok.com/ZSabc/": "https://www.tiktok.com/@name/video/77?_r=1&_t=x",
        "https://pin.it/abc": "https://api.pinterest.com/url_shortener/abc/redirect/",
        "https://api.pinterest.com/url_shortener/abc/redirect/": "https://www.pinterest.com/pin/55/sent/?invite_code=1",
        "https://www.reddit.com/r/aww/s/Xy": "https://www.reddit.com/r/aww/comments/90bu6w/a_title/?share_id=1"})
    assert web.link("tiktok", "https://vt.tiktok.com/ZSabc/") == "https://www.tiktok.com/@name/video/77"
    assert web.asked == ["https://vt.tiktok.com/ZSabc/"], "the post's own page is not fetched"
    assert web.link("pinterest", "https://pin.it/abc") == "https://www.pinterest.com/pin/55/"
    assert web.link("reddit", "https://www.reddit.com/r/aww/s/Xy").startswith(
        "https://www.reddit.com/r/aww/comments/90bu6w/")


def test_a_share_link_that_leads_nowhere_stays_as_sent(web):
    dead, away, slow = "https://vt.tiktok.com/dead/", "https://vt.tiktok.com/away/", "https://vt.tiktok.com/slow/"
    web.answers.update({dead: "https://www.tiktok.com/?_r=1", away: "https://elsewhere.example/@a/video/1",
                        slow: httpx.ConnectTimeout("no")})
    for link in (dead, away, slow, TIKTOK):
        assert web.link("tiktok", link) == link
    assert not any("elsewhere" in url for url in web.asked) and TIKTOK not in web.asked


def test_a_video_without_sound_is_stored_and_sent_as_an_animation(store):
    bot = load(DOWNLOADER, "bot")
    silent = SimpleNamespace(video=None, animation=SimpleNamespace(file_id=VIDEO_ID),
                             document=SimpleNamespace(file_id="the same file, as Telegram repeats it"))
    update, sent = update_for(), []

    async def reply(source, **_k):
        sent.append(source)
        return silent

    update.effective_message.reply_animation = reply
    items = store.encode_items([("animation", VIDEO_ID)])
    file, = store.stored_files(store.decode_items(items))
    assert asyncio.run(bot._send_media(update, context_for(), [(file, None)], "en", lossless=False)) == [
        ("animation", VIDEO_ID)]
    assert sent == [VIDEO_ID]
    assert bot._file_id_of(silent, "video", False) == VIDEO_ID


# ── is the post still there? ─────────────────────────────────────────────────

@pytest.fixture()
def routes(monkeypatch):
    resolvers = load(DOWNLOADER, "resolvers")
    asked = []

    def route(name, after=0.0, found=True, kind=None, skip=()):
        async def ask(url):
            asked.append(name)
            await asyncio.sleep(after)
            if kind:
                raise resolvers.ProviderFailed("no", kind, skip=skip)
            return resolvers.Resolved("x", name, [resolvers.MediaItem("video")] if found else [])
        return name, ask

    def run(*chain, platform="tiktok"):
        asked.clear()
        monkeypatch.setattr(resolvers, "PROVIDERS", {platform: list(chain)})
        return asyncio.run(resolvers.lookup(platform, TIKTOK))

    monkeypatch.setattr(resolvers, "LOOKUP_HEAD_START_S", 0.05)
    return SimpleNamespace(route=route, run=run, asked=asked, resolvers=resolvers)


def test_a_slow_route_does_not_hold_up_the_next(routes):
    started = time.monotonic()
    assert routes.run(routes.route("slow", after=5), routes.route("quick")) == "present"
    assert time.monotonic() - started < 2 and routes.asked == ["slow", "quick"]
    assert routes.run(routes.route("quick"), routes.route("never")) == "present" and routes.asked == ["quick"]


def test_missing_needs_every_route_to_say_so(routes):
    gone, broken = routes.route("a", kind="missing"), routes.route("b", kind="error")
    assert routes.run(gone, routes.route("c", found=False)) == "missing"
    assert routes.run(gone, broken) == "unknown"
    assert routes.run(gone, routes.route("late", after=0.1, kind="missing")) == "missing"
    assert routes.run(routes.route("ytdlp:tiktok")) == "unknown" and routes.asked == []
    assert routes.run(routes.route("d", kind="error", skip=("e",)), routes.route("e")) == "unknown"
    assert routes.asked == ["d"], "a route that another one rules out is not asked"


def test_the_embed_service_answers_first_where_it_can(routes, monkeypatch):
    code = {"now": 200}

    async def page(method, url, **_k):
        assert url.startswith("https://publish.x.com/oembed")
        return SimpleNamespace(status_code=code["now"])

    monkeypatch.setattr(routes.resolvers, "_page", page)
    assert routes.run(routes.route("a"), platform="twitter") == "present" and routes.asked == []
    code["now"] = 404
    assert routes.run(routes.route("a", kind="missing"), platform="twitter") == "missing"
    assert routes.asked == ["a"], "its no is not enough: the routes are asked"


def test_a_post_just_read_is_not_asked_about(again, monkeypatch, store):
    async def never(*_a):
        raise AssertionError("asked")

    monkeypatch.setattr(again.bot.resolvers, "lookup", never)
    key = store.post_key("tiktok", TIKTOK, False)
    with connect() as conn:
        conn.execute(f"UPDATE {again.db.DB_SCHEMA}.sent_files SET confirmed_at = %s WHERE post_key = %s",
                     (datetime.now(timezone.utc) - timedelta(days=4), key))
        conn.commit()
    store.forget_all()
    assert asyncio.run(again.bot._resend_by_file_id(update_for(), context_for(), "en", FakeLive(""), "tiktok",
                                                    TIKTOK, None, seen_public=True)) is True


# ── a file whose address does not answer ─────────────────────────────────────

def test_a_file_that_never_answers_has_no_words_of_its_own(monkeypatch):
    resolvers = load(DOWNLOADER, "resolvers")

    async def silent(*_a, **_k):
        raise httpx.ConnectTimeout("")

    monkeypatch.setattr(resolvers.net, "stream_to_file", silent)
    item = resolvers.MediaItem("video", url="https://media.example/a.mp4", alt_urls=["https://media.example/b.mp4"])
    with pytest.raises(resolvers.FetchError) as caught:
        asyncio.run(resolvers.download(item))
    assert str(caught.value) == "" and isinstance(caught.value.__cause__, httpx.ConnectTimeout)


def test_and_the_person_is_told_that_it_did_not_work(free, monkeypatch):
    bot, db = free.bot, free.db

    async def nothing(*_a, **_k):
        raise bot.net.FetchError("")

    monkeypatch.setattr(bot.resolvers, "download", nothing)
    done, status, user = _download(bot)
    assert not done and "That didn't work" in status.text and db.free_large_left(user, 2, 2) == 2
