"""3.1.0 (2026-12-25): without a donation a video comes in up to 720p and up to 3 minutes; any donation
lifts both for good. Over them it is a large download, on a large download's terms."""
import asyncio
import dataclasses
import contextlib
from types import SimpleNamespace

import pytest

from conftest import connect, load
from test_large_terms_and_store import free
from test_quality_picker import FakeLive, context_for, picker, update_for
from test_refresh_and_large import TIKTOK, large
from test_sent_files import VIDEO_ID, db, store

assert free and picker and large and db and store

DOWNLOADER = "downloader_bot"
MB = 1024 * 1024


@pytest.fixture(scope="module")
def video():
    return load(DOWNLOADER, "video")


@pytest.fixture(scope="module")
def resolvers():
    return load(DOWNLOADER, "resolvers")


def _fmt(name, width=0, height=0, vcodec="avc1.4d", acodec="none", size=MB):
    return {"format_id": name, "ext": "mp4", "width": width, "height": height, "vcodec": vcodec,
            "acodec": acodec, "filesize": size, "tbr": height}


SOUND = _fmt("a", vcodec="none", acodec="mp4a.40.2")
WIDE = {"duration": 60, "formats": [_fmt("360", 640, 360), _fmt("720", 1280, 720), _fmt("1080", 1920, 1080), SOUND]}
TALL = {"duration": 60, "formats": [_fmt("480", 480, 854), _fmt("720", 720, 1280), _fmt("1080", 1080, 1920), SOUND]}
ONLY = {"duration": 60, "formats": [_fmt("1080", 1080, 1920), SOUND]}


def test_the_best_version_of_at_most_720p_whichever_way_the_video_stands(video):
    for info in (WIDE, TALL):
        assert video.pick_format(info, 48 * MB) == "1080+a"
        assert video.pick_format(info, 48 * MB, quality=720) == "720+a"
        assert video.best_of(info, 48 * MB, 720)[0] == "720+a"
    assert video.pick_format(ONLY, 48 * MB, quality=720) == "1080+a", "the only version there is, is not refused"


def test_the_card_does_not_offer_one_version_twice(video):
    info = {"duration": 60, "formats": [dict(_fmt("137", 1920, 804), format_note="1080p"),
                                        dict(_fmt("136", 1280, 536), format_note="720p"),
                                        _fmt("270", 1920, 804), _fmt("232", 1280, 536), SOUND]}
    assert [q for q, _, _ in video.choices_of(info, 48 * MB)["qualities"]] == [720, 1080]


def test_three_minutes_have_a_second_of_grace():
    limits = load(DOWNLOADER, "free_limits")
    assert (limits.HEIGHT, limits.SECONDS, limits.MINUTES) == (720, 180, 3)
    assert not any(limits.too_long(s) for s in (None, 0, 179, 180, 180.9)) and limits.too_long(181)


def test_each_route_gives_the_free_version_or_says_too_long(resolvers, monkeypatch):
    def ask(provider, answer, free=True):
        async def get(*_a, **_k):
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: answer)

        monkeypatch.setattr(resolvers, "_get", get)
        token = resolvers._FREE.set(free)
        try:
            return asyncio.run(provider).items[0].url
        finally:
            resolvers._FREE.reset(token)

    tiktok = {"code": 0, "data": {"id": "1", "duration": 60, "hdplay": "https://x/hd", "play": "https://x/sd"}}
    assert ask(resolvers._tt_tikwm(TIKTOK), tiktok) == "https://x/sd"
    assert ask(resolvers._tt_tikwm(TIKTOK), tiktok, free=False) == "https://x/hd"
    tiktok["data"]["duration"] = 200
    with pytest.raises(resolvers.ProviderFailed) as failed:
        ask(resolvers._tt_tikwm(TIKTOK), tiktok)
    assert failed.value.kind == "too_long"

    def tweet(**more):
        return {"tweet": {"media": {"all": [dict({"type": "video", "duration": 30,
                                                  "url": "https://video.twimg.com/v/1080x1920/a.mp4"}, **more)]}}}

    post = "https://x.com/a/status/1"
    listed = [{"url": f"https://video.twimg.com/v/{size}/a.mp4"} for size in ("480x852", "720x1280", "1080x1920")]
    assert "/720x1280/" in ask(resolvers._tw_fxtwitter(post), tweet(variants=listed))
    assert "/1080x1920/" in ask(resolvers._tw_fxtwitter(post), tweet(variants=listed), free=False)
    with pytest.raises(resolvers.ProviderFailed) as failed:
        ask(resolvers._tw_vxtwitter(post), tweet())
    assert failed.value.kind == "error", "the next route is asked: it lists the smaller ones"
    with pytest.raises(resolvers.ProviderFailed) as failed:
        ask(resolvers._tw_fxtwitter(post), tweet(variants=listed, duration=400))
    assert failed.value.kind == "too_long"


def test_too_long_ends_the_chain_and_costs_the_route_no_mark(resolvers, monkeypatch):
    asked, marked = [], []

    async def first(url):
        asked.append("first")
        resolvers._within_free_length(600)

    async def second(url):
        asked.append("second")

    monkeypatch.setitem(resolvers.PROVIDERS, "tiktok", [("first", first), ("second", second)])
    monkeypatch.setattr(resolvers, "_record_fail", lambda *a: marked.append(a))
    with pytest.raises(resolvers.NothingWorked) as failed:
        asyncio.run(resolvers.resolve("tiktok", TIKTOK, free=True))
    assert failed.value.kind == "too_long" and asked == ["first"] and marked == []


# ── who they hold for ────────────────────────────────────────────────────────

def test_any_donation_lifts_them_for_good(free, monkeypatch):
    bot, person = free.bot, 90210
    monkeypatch.setattr(bot.family_link, "has_paid", lambda user_id: False)
    assert asyncio.run(bot._limited(person)) is True
    with connect() as conn:
        conn.execute(f"INSERT INTO {free.db.DB_SCHEMA}.star_transactions "
                     "(user_id, amount_stars, item, status, payload, created_at, updated_at) "
                     "VALUES (%s, 1, 'donation', 'paid', 'free-limits-test', now(), now())", (person,))
        conn.commit()
    try:
        assert asyncio.run(bot._limited(person)) is False
    finally:
        with connect() as conn:
            conn.execute(f"DELETE FROM {free.db.DB_SCHEMA}.star_transactions WHERE payload = 'free-limits-test'")
            conn.commit()
    monkeypatch.setattr(bot.family_link, "has_paid", lambda user_id: True)
    assert asyncio.run(bot._limited(person)) is False, "a donation in another of the bots counts"
    monkeypatch.setattr(bot.family_link, "has_paid", lambda user_id: False)
    monkeypatch.setattr(bot, "ADMIN_IDS", {person})
    assert asyncio.run(bot._limited(person)) is False


@pytest.fixture()
def sending(free, picker, store, monkeypatch, tmp_path):
    """_resolve_and_send for real, down to the routes and Telegram, which are faked."""
    bot = free.bot
    store.configure("123456:test-token")
    with connect() as conn:
        conn.execute(f"DELETE FROM {free.db.DB_SCHEMA}.sent_files")
        conn.commit()
    bot.sent_files.forget_all()
    state = SimpleNamespace(limited=True, asked=[], sent=[], seconds=60, too_long=False)

    async def limited(user_id):
        return state.limited

    async def resolve(platform, url, **kwargs):
        state.asked.append(kwargs)
        if state.too_long and kwargs.get("free"):
            raise bot.resolvers.NothingWorked(platform, {"a": bot.resolvers.ProviderFailed("long", "too_long")})
        path = tmp_path / f"{len(state.asked)}.mp4"
        path.write_bytes(b"x" * 1024)
        return bot.resolvers.Resolved(platform, "tikwm", [bot.resolvers.MediaItem("video", path=str(path),
                                                                                   filename="x.mp4")])

    async def send_media(update, context, items, lang, **kwargs):
        state.sent.append([getattr(item, "file_id", None) for item, _ in items])
        return [("video", VIDEO_ID)]

    async def probe(path, run=None):
        return SimpleNamespace(width=720, height=1280, duration=state.seconds)

    @contextlib.asynccontextmanager
    async def nothing(*_a, **_k):
        yield

    async def quiet(*_a, **_k):
        return None

    async def store_for_real(user_id, platform, url, lossless, sent, large_bytes=None):
        free.db.sent_files_put(store.post_key(platform, url, lossless), store.encode_items(sent), large_bytes)

    async def same(platform, url):
        return url

    monkeypatch.setattr(bot, "_resolve_and_send", picker[1]["real_send"])
    monkeypatch.setattr(bot, "_limited", limited)
    monkeypatch.setattr(bot.resolvers, "resolve", resolve)
    monkeypatch.setattr(bot, "_send_media", send_media)
    monkeypatch.setattr(bot.video, "probe", probe)
    monkeypatch.setattr(bot.lifecycle, "busy", nothing)
    monkeypatch.setattr(bot, "_after_send", quiet)
    monkeypatch.setattr(bot, "refuse_new_work", quiet)
    monkeypatch.setattr(bot, "_store_sent_files", store_for_real)
    monkeypatch.setattr(bot, "_post_link", same)
    monkeypatch.setattr(bot, "get_lossless_enabled", lambda user_id: False)
    monkeypatch.setattr(bot.large_files, "FREE_MAX_MB", 48)
    monkeypatch.setattr(bot.large_files, "CONFIGURED", True)
    monkeypatch.setattr(bot.delivery_cache, "take", lambda *a: None)
    monkeypatch.setattr(bot.delivery_cache, "keep", lambda *a: False)

    def run(url=TIKTOK, **kwargs):
        bot.sent_files.forget_all()
        status = FakeLive("")
        done = asyncio.run(bot._resolve_and_send(update_for(), context_for(), "tiktok", url, status, **kwargs))
        return done, status.text

    return SimpleNamespace(state=state, run=run, bot=bot, db=free.db, ledger=free.ledger,
                           user=update_for().effective_user.id)


def test_a_short_video_is_asked_for_within_the_limits_and_costs_nothing(sending):
    done, _ = sending.run()
    assert done and sending.state.asked == [{"height": None, "exact": False, "sound": False, "best": False,
                                             "free": True}]
    assert sending.db.free_large_left(sending.user, 2, 2) == 2
    done, _ = sending.run()
    assert done and len(sending.state.asked) == 1 and sending.state.sent[-1] == [VIDEO_ID], "sent again by its id"


def test_a_donor_never_gets_the_720p_copy_nor_the_others_the_donors(sending):
    sending.run()
    sending.state.limited = False
    sending.run()
    assert len(sending.state.asked) == 2 and "free" not in sending.state.asked[1]
    sending.run()
    assert len(sending.state.asked) == 2, "each has a stored copy of its own"
    sending.state.limited = True
    sending.run()
    assert len(sending.state.asked) == 2


@pytest.mark.parametrize("said_by_the_route", (True, False))
def test_a_longer_one_takes_a_free_large_download_then_asks_for_a_donation(sending, said_by_the_route):
    sending.state.too_long, sending.state.seconds = said_by_the_route, 60 if said_by_the_route else 600
    for left in (1, 0):
        # another post each time: the same one would come from the store
        done, text = sending.run(TIKTOK + str(left))
        assert done and text.endswith(f"left: {left}.")
    done, text = sending.run(TIKTOK + "9")
    assert not done and "Premium users get" in text and "/donate" in text and "720p and 3 minutes" in text
    assert sending.ledger == []
    # With large files on, it is a large download like any other.
    sending.db.set_large_files_enabled(sending.user, True)
    done, text = sending.run(TIKTOK + "9")
    assert done and sending.ledger == [(-19, "spend", "large download, 1 MB")]


def test_a_stored_longer_one_costs_the_same_person_and_a_donor_nothing(sending):
    sending.state.too_long = True
    sending.run()
    assert sending.db.free_large_left(sending.user, 2, 2) == 1
    asked = len(sending.state.asked)
    done, text = sending.run()
    assert done and len(sending.state.asked) == asked and "sent again. Nothing has been consumed." in text
    assert sending.db.free_large_left(sending.user, 2, 2) == 1
    sending.state.limited = False
    done, _ = sending.run()
    assert done and len(sending.state.asked) == asked and sending.ledger == []


def test_a_sharper_pick_and_a_pick_of_a_long_video_are_large_downloads(sending):
    done, _ = sending.run(TIKTOK + "#q1080", duration=60)
    assert done and "free" not in sending.state.asked[-1] and sending.db.free_large_left(sending.user, 2, 2) == 1
    done, _ = sending.run(TIKTOK + "2#q480", duration=600)
    assert done and sending.db.free_large_left(sending.user, 2, 2) == 0
    done, _ = sending.run(TIKTOK + "#q720", duration=60)
    assert done and sending.state.asked[-1].get("free") is True
    done, _ = sending.run(TIKTOK + "#sound", duration=6000)
    assert done and "free" not in sending.state.asked[-1], "the sound alone has no such limit"


def test_the_card_marks_what_is_over_them(free, resolvers, monkeypatch):
    bot = free.bot
    monkeypatch.setattr(bot.large_files, "CONFIGURED", True)
    found = resolvers.Choices("A", 60, None, [(720, MB, True), (1080, 2 * MB, True)], MB, (1080, 30, 2 * MB, True))
    card = bot._within_free(found)
    assert card.qualities == [(720, MB, True)] and card.best[3] is False and card.audio == MB
    # The relays list no Best: their 1080p is offered as one.
    relays = bot._within_free(dataclasses.replace(found, best=None))
    assert relays.qualities == [(720, MB, True)] and relays.best == (1080, 0, 2 * MB, False)
    long = bot._within_free(resolvers.Choices("A", 600, None, [(360, MB, True), (720, MB, True)], MB))
    assert [q[0] for q in long.qualities] == [720, 360] and not any(q[2] for q in long.qualities)
    for lang in ("en", "uz", "ru"):
        assert "720p" in bot._pick_caption(lang, card, True) and "/donate" in bot._pick_caption(lang, card, True)
    monkeypatch.setattr(bot.large_files, "CONFIGURED", False)
    assert [q[0] for q in bot._within_free(found).qualities] == [720] and bot._within_free(found).best is None


def test_the_help_page_says_the_limits(free):
    for lang in ("en", "uz", "ru"):
        page = free.bot._help_page_download(lang)
        assert "720p" in page and "1080p" in page and "{" not in page


# ── the progress bar ─────────────────────────────────────────────────────────

def test_the_bar_adds_up_a_video_and_its_sound():
    progress = load(DOWNLOADER, "progress")
    moving = progress.Moving()
    assert moving.numbers() == (0, 0)
    moving.expect(100)
    moving.note("video", 40, 80)
    assert moving.numbers() == (40, 100)
    moving.note("video", 80, 80)
    moving.note("sound", 10, 20)
    assert moving.numbers() == (90, 100)
    moving.start()
    moving.note("other", 5, 0)
    assert moving.numbers() == (5, 0), "a size nobody said is not made up"


def test_the_status_is_redrawn_with_a_bar_but_not_in_a_group(free, monkeypatch):
    bot = free.bot
    monkeypatch.setattr(bot.progress, "EVERY_S", 0.01)

    async def scenario():
        status = FakeLive("")
        status.chat_id = status.message_id = 1
        async with bot._shown(context_for(), status, "en", "progress_sending", "a note") as moving:
            moving.expect(100 * MB)
            moving.note("x", 50 * MB, 100 * MB)
            await asyncio.sleep(0.05)
        return status.text

    text = asyncio.run(scenario())
    assert text.startswith("📤 Sending…\n🟩🟩🟩🟩🟩⬜⬜⬜⬜⬜ 50%\n50.0 MB of 100.0 MB") and text.endswith("a note")
    token = bot._GROUP.set({"quality": 0})
    try:
        assert asyncio.run(scenario()) == ""
    finally:
        bot._GROUP.reset(token)
