"""DownloaderBot after 3.0.0 (2026-12-18): a large file leaves its file id behind, so the same post is
not fetched and paid for twice; /cancel stops a large download and gives back what it took; and
/refresh fetches a post again, once a day per post."""
import asyncio
import base64
import contextlib
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import connect, load
from test_quality_picker import LINK, SITE, FakeLive, context_for, picker, update_for
from test_sent_files import VIDEO_ID

assert picker

DOWNLOADER = "downloader_bot"
TIKTOK = "https://www.tiktok.com/@name/video/7714207065689853198"


def _unpack(file_id: str):
    raw = base64.urlsafe_b64decode(file_id + "=" * (-len(file_id) % 4))
    out, i = bytearray(), 0
    while i < len(raw):
        if raw[i] == 0:
            out += b"\0" * raw[i + 1]
            i += 2
        else:
            out.append(raw[i])
            i += 1
    type_id, dc = struct.unpack_from("<ii", out, 0)
    size = out[8]
    reference = bytes(out[9:9 + size])
    at = 8 + (1 + size + 3) // 4 * 4
    media_id, access_hash = struct.unpack_from("<qq", out, at)
    return type_id, dc, reference, media_id, access_hash, out[at + 16], out[at + 17]


# ── the file id of a file sent over MTProto ──────────────────────────────────

def test_a_file_id_is_written_the_way_the_bot_api_writes_it(monkeypatch):
    big_files = load(DOWNLOADER, "big_files")
    type_id, dc, reference, media_id, access_hash, sub, version = _unpack(VIDEO_ID)
    monkeypatch.setattr(big_files, "FILE_ID_SUB_VERSION", sub)
    # the parts of an id the Bot API gave, put back together, give that id again
    assert big_files.bot_file_id(type_id & 0xFFFFFF, dc, media_id, access_hash, reference) == VIDEO_ID
    assert type_id & big_files.FILE_REFERENCE_FLAG and version == 4


def test_a_sent_message_gives_a_video_or_a_document_id():
    big_files = load(DOWNLOADER, "big_files")
    document = SimpleNamespace(dc_id=5, id=-123456789, access_hash=987654321, file_reference=b"\x01" * 25)
    message = SimpleNamespace(media=SimpleNamespace(document=document))
    kind, file_id = big_files._sent_file_id(message, True)
    assert kind == "video" and _unpack(file_id)[:5] == (4 | big_files.FILE_REFERENCE_FLAG, 5, b"\x01" * 25,
                                                        -123456789, 987654321)
    kind, file_id = big_files._sent_file_id(message, False)
    assert kind == "document" and _unpack(file_id)[0] & 0xFF == 5
    # what the Bot API gave on 2026-12-18 starts the same way: a document, dc 5, a 25-byte reference
    assert base64.urlsafe_b64decode(file_id + "=" * (-len(file_id) % 4)).hex().startswith("0500020205000319")
    assert big_files._sent_file_id(SimpleNamespace(media=None), True) is None


def test_long_zero_runs_are_split_as_tdlib_reads_them():
    big_files = load(DOWNLOADER, "big_files")
    assert big_files._zero_rle(b"\1" + b"\0" * 300 + b"\2") == b"\1\0\xfa\0\x32\2"


def test_send_document_hands_back_the_id(monkeypatch):
    big_files = load(DOWNLOADER, "big_files")
    outcomes = [{"ok": True, "kind": "video", "file_id": "ID"}, {"ok": True}]

    async def run(job, progress, waiting=None):
        return outcomes.pop(0)

    monkeypatch.setattr(big_files, "_run", run)
    monkeypatch.setattr(big_files, "usable", lambda chat_id: True)
    assert asyncio.run(big_files.send_document(1, Path(__file__), "x.mp4")) == ("video", "ID")
    assert asyncio.run(big_files.send_document(1, Path(__file__), "x.mp4")) is None


# ── a large download: stored, and stopped by /cancel ─────────────────────────

@pytest.fixture()
def large(picker, monkeypatch, tmp_path):
    bot, seen = picker
    path = tmp_path / "big.mp4"
    path.write_bytes(b"x" * 1024)
    ledger, stored = [], []
    gate = {"fetch": None, "send": None}

    async def resolve(platform, url, **_k):
        path.write_bytes(b"x" * 1024)
        return bot.resolvers.Resolved(platform, "tikwm", [bot.resolvers.MediaItem("video", path=str(path),
                                                                                   filename="x.mp4")])

    async def download(item, max_mb=None):
        if gate["fetch"] is not None:
            gate["at"] = "fetch"
            await gate["fetch"].wait()
        return item.path

    async def send_large(update, context, items, lang, status=None, as_file=False, **_k):
        if gate["send"] is not None:
            gate["at"] = "send"
            await gate["send"].wait()
        return None, (False, [("video", "LARGE-ID")])

    async def store(user_id, platform, url, lossless, sent, large_bytes=None):
        stored.append((url, lossless, sent, large_bytes))

    def spend(user_id, amount, reason, detail):
        ledger.append((-amount, reason, detail))
        return 400

    def move(user_id, amount, reason, detail):
        ledger.append((amount, reason, detail))
        return 419

    monkeypatch.setattr(bot.large_files, "available", lambda chat_id: True)
    monkeypatch.setattr(bot.large_files, "price_for", lambda size: 19)
    monkeypatch.setattr(bot.large_files, "FREE_MAX_MB", 0)
    monkeypatch.setattr(bot.large_files, "FREE_COUNT", 0)
    monkeypatch.setattr(bot, "get_large_files_enabled", lambda user_id: True)
    monkeypatch.setattr(bot.family_link, "star_balance", lambda user_id: 10 ** 6)
    monkeypatch.setattr(bot.family_link, "spend_stars", spend)
    monkeypatch.setattr(bot.family_link, "move_stars", move)
    monkeypatch.setattr(bot, "_make_room", lambda mb: None)
    monkeypatch.setattr(bot, "_disk_room", lambda mb: True)
    monkeypatch.setattr(bot, "_hold_disk", lambda mb: None)
    monkeypatch.setattr(bot.resources, "release_disk", lambda held: None)
    monkeypatch.setattr(bot.resolvers, "resolve", resolve)
    monkeypatch.setattr(bot.resolvers, "download", download)
    monkeypatch.setattr(bot, "_send_large", send_large)
    monkeypatch.setattr(bot, "_store_sent_files", store)
    monkeypatch.setattr(bot, "note_job", lambda *a, **k: None)
    monkeypatch.setattr(bot, "note_stat", lambda *a, **k: None)

    # Everybody here is 4242 with the same link, and the database is one for the whole run: what an earlier
    # test had would make the next one ask before it takes anything.
    with connect() as conn:
        if conn.execute("SELECT to_regclass('downloader_bot.large_had')").fetchone()[0] is not None:
            conn.execute("DELETE FROM downloader_bot.large_had WHERE user_id = 4242")
    bot._large_jobs.clear()
    return bot, ledger, stored, gate


def test_a_large_delivery_keeps_its_file_id(large):
    bot, ledger, stored, _ = large
    status = FakeLive("")
    assert asyncio.run(bot._large_download(update_for(), context_for(), status, "en", "tiktok", TIKTOK))
    assert ledger == [(-19, "spend", "large download, 1 MB")]
    assert stored == [(TIKTOK, False, [("video", "LARGE-ID")], 1024)]
    assert bot._large_jobs == {}


def _cancel_while(bot, where: str, gate, shutdown: bool = False):
    status = FakeLive("")
    update, context = update_for(), context_for()
    out = {}

    async def scenario():
        gate[where] = asyncio.Event()
        task = asyncio.ensure_future(bot._large_download(update, context, status, "en", "tiktok", TIKTOK))
        for _ in range(500):
            if gate.get("at") == where:
                break
            await asyncio.sleep(0.01)
        assert gate.get("at") == where
        out["listed"] = [item.key for item in await bot._cancel_items(update, context, "en")]
        if shutdown:
            task.cancel()
        else:
            out["stopped"] = bot._cancel_item(update, context, "en", bot.LARGE_CANCEL_KEY)
        try:
            out["result"] = await asyncio.wait_for(task, 10)
        except asyncio.CancelledError:
            out["result"] = "cancelled"

    asyncio.run(scenario())
    return status, out


def test_cancel_before_the_file_is_here_costs_the_least_a_large_download_does(large):
    bot, ledger, stored, gate = large
    status, out = _cancel_while(bot, "fetch", gate)
    assert out["listed"] == [bot.LARGE_CANCEL_KEY] and out["stopped"] == "the large download"
    assert out["result"] is False and stored == [] and bot._large_jobs == {}
    assert ledger == [(-19, "spend", "large download cancelled")]
    assert "⚡19 is not given back" in status.text and "⚡400" in status.text


def test_cancel_after_the_charge_gives_nothing_back(large):
    bot, ledger, stored, gate = large
    status, out = _cancel_while(bot, "send", gate)
    assert out["result"] is False and stored == []
    assert ledger == [(-19, "spend", "large download, 1 MB")]
    assert "⚡19 is not given back" in status.text and "⚡400" in status.text


def test_what_cancelling_costs_is_said_while_it_runs(large):
    bot, _, _, gate = large
    said = []

    class Recording(FakeLive):
        async def set(self, _bot, text, **kwargs):
            said.append(text)
            await super().set(_bot, text, **kwargs)

    asyncio.run(bot._large_download(update_for(), context_for(), Recording(""), "en", "tiktok", TIKTOK))
    assert "/cancel stops it, but the ⚡MumuCredits are not given back (at least ⚡19)." in said[0]


def test_a_shutdown_still_refunds_and_ends_the_task(large):
    bot, ledger, _, gate = large
    _, out = _cancel_while(bot, "send", gate, shutdown=True)
    assert out["result"] == "cancelled" and ledger[-1] == (19, "refund", "large download cancelled")


def test_a_large_download_already_sent_is_not_cancelled(large):
    bot, ledger, _, gate = large
    job = bot._Download(None)
    job.sent = True
    bot._large_jobs[4242] = [job]
    update, context = update_for(), context_for()
    assert asyncio.run(bot._cancel_items(update, context, "en")) == []
    assert bot.cancel_large(4242) == 0
    bot._large_jobs.clear()


def test_a_link_with_a_quality_gets_no_card(picker):
    bot, seen = picker
    update = update_for()
    asyncio.run(bot._start_link(update, context_for(), SITE, LINK + "#q720"))
    asyncio.run(seen["work"][-1]())
    assert seen["sent"][-1][:2] == (SITE, LINK + "#q720")


def test_cancel_with_no_large_download_lists_only_the_shared_items(large):
    bot, *_ = large
    update, context = update_for(), context_for()
    assert asyncio.run(bot._cancel_items(update, context, "en")) == []
    assert bot._cancel_item(update, context, "en", bot.LARGE_CANCEL_KEY) is None


# ── /refresh ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def store():
    sent_files = load(DOWNLOADER, "sent_files")
    sent_files.configure("123456:test-token")
    yield sent_files
    sent_files.forget_all()


def test_a_refresh_is_one_per_post_whatever_the_quality(store):
    assert store.refresh_key(SITE, LINK) == store.refresh_key(SITE, LINK + "#q720")
    assert store.refresh_key(SITE, LINK) != store.refresh_key("tiktok", TIKTOK)
    keys = store.variant_keys(SITE, LINK + "#q720", ["#q720", "#best"])
    for url in (LINK, LINK + "#q720", LINK + "#best"):
        for lossless in (False, True):
            assert store.post_key(SITE, url, lossless) in keys
    assert len(keys) == 6


def test_the_marks_cover_the_ones_the_bot_writes(picker):
    bot, _ = picker
    marks = bot._variant_marks()
    for url in (bot._with_best(LINK), bot._with_best(LINK, paid=True), bot._with_height(LINK, 1080),
                bot._with_group_quality(LINK, 480)):
        assert url[len(LINK):] in marks


def _message(text=None, caption=None, entities=(), markup=None):
    return SimpleNamespace(text=text, caption=caption, entities=entities, caption_entities=(),
                           reply_markup=markup)


def test_the_link_is_found_in_text_behind_words_or_under_a_delivery(picker):
    bot, _ = picker
    context = context_for()
    assert bot._refresh_target(context, None) is None
    assert bot._refresh_target(context, _message(text=f"look {TIKTOK}")) == ("tiktok", TIKTOK)
    hidden = _message(text="this one", entities=(SimpleNamespace(url=TIKTOK),))
    assert bot._refresh_target(context, hidden) == ("tiktok", TIKTOK)
    context.user_data["redeliver"] = {"abc": {"platform": SITE, "url": LINK + "#q720"}}
    button = SimpleNamespace(callback_data=bot.REDELIVER_PREFIX + "abc")
    delivery = _message(caption="via @bot", markup=SimpleNamespace(inline_keyboard=[[button]]))
    assert bot._refresh_target(context, delivery) == (SITE, LINK + "#q720")
    assert bot._refresh_target(context, _message(text="no link here")) is None


@pytest.fixture()
def refreshing(picker, store, monkeypatch):
    bot, seen = picker
    seen.update(dropped=[], marked=[], started=[], cache_dropped=[])
    bot._refreshing_now.clear()
    last = {"at": None}
    monkeypatch.setattr(bot, "sent_files", store)
    monkeypatch.setattr(bot, "sent_files_drop_many", lambda keys: seen["dropped"].append(list(keys)))
    monkeypatch.setattr(bot, "mark_refreshed", lambda key: seen["marked"].append(key))
    monkeypatch.setattr(bot, "refreshed_at", lambda key: last["at"])
    monkeypatch.setattr(bot.delivery_cache, "drop", lambda user_id: seen["cache_dropped"].append(user_id))

    async def start(update, context, platform, url, refresh=None):
        seen["started"].append((platform, url, refresh))

    monkeypatch.setattr(bot, "_start_link", start)
    return bot, seen, last


def test_refresh_needs_a_reply_with_a_link(refreshing):
    bot, seen, _ = refreshing
    update = update_for()
    update.effective_chat.type = "private"
    update.effective_message.reply_to_message = None
    asyncio.run(bot.refresh_command(update, context_for()))
    assert update.effective_message.calls[-1][1][0] == bot.i18n.t("en", "refresh_how")
    assert seen["started"] == []


def test_refresh_fetches_again_once_a_day(refreshing):
    bot, seen, last = refreshing
    update = update_for()
    update.effective_chat.type = "private"
    update.effective_message.reply_to_message = _message(text=TIKTOK)
    asyncio.run(bot.refresh_command(update, context_for()))
    (platform, url, refresh), = seen["started"]
    assert (platform, url) == ("tiktok", TIKTOK) and refresh is not None

    last["at"] = datetime.now(timezone.utc) - timedelta(hours=20)
    asyncio.run(bot.refresh_command(update, context_for()))
    assert seen["started"][-1] == ("tiktok", TIKTOK, None)
    assert update.effective_message.calls[-1][1][0] == bot.i18n.t("en", "refresh_too_soon", hours=4)


def test_a_refresh_drops_what_is_kept_and_takes_the_day_only_when_delivered(refreshing):
    bot, seen, _ = refreshing
    update = update_for()

    async def delivered():
        assert bot._REFRESH.get() is not None
        await bot._refreshed(4242)
        await bot._refreshed(4242)

    async def failed():
        pass

    # a refresh that delivers nothing (a failed fetch, a quality card left untapped) keeps everything
    asyncio.run(bot._refreshing(update, bot._Refresh("tiktok", TIKTOK), failed))
    assert seen["dropped"] == [] and seen["cache_dropped"] == [] and seen["marked"] == []
    refresh = bot._Refresh("tiktok", TIKTOK)
    asyncio.run(bot._refreshing(update, refresh, delivered))
    assert len(seen["dropped"]) == 1 and seen["cache_dropped"] == [4242]
    assert seen["marked"] == [refresh.key] and bot._refreshing_now == set() and bot._REFRESH.get() is None


def test_a_second_refresh_of_the_same_post_at_once_is_an_ordinary_delivery(refreshing):
    bot, seen, _ = refreshing
    refresh = bot._Refresh("tiktok", TIKTOK)
    bot._refreshing_now.add(refresh.key)
    ran = []

    async def deliver():
        ran.append(bot._REFRESH.get())

    asyncio.run(bot._refreshing(update_for(), refresh, deliver))
    assert ran == [None] and seen["dropped"] == []


def test_a_refresh_skips_the_stored_copy(picker, monkeypatch):
    bot, seen = picker
    asked = []

    async def resend(*_a, **_k):
        asked.append("resend")
        return True

    async def nothing_found(platform, url, **_k):
        raise bot.resolvers.NothingWorked(platform, {})

    @contextlib.asynccontextmanager
    async def free(*_a, **_k):
        yield

    monkeypatch.setattr(bot, "_resolve_and_send", seen["real_send"])
    monkeypatch.setattr(bot, "_resend_by_file_id", resend)
    monkeypatch.setattr(bot.delivery_cache, "take", lambda *a, **k: asked.append("cache"))
    monkeypatch.setattr(bot.resolvers, "resolve", nothing_found)
    monkeypatch.setattr(bot.lifecycle, "busy", free)
    monkeypatch.setattr(bot, "_disk_room", lambda mb: True)
    monkeypatch.setattr(bot, "note_job", lambda *a, **k: None)

    async def refreshed():
        token = bot._REFRESH.set(object())
        try:
            return await bot._resolve_and_send(update_for(), context_for(), "tiktok", TIKTOK)
        finally:
            bot._REFRESH.reset(token)

    assert asyncio.run(refreshed()) is False and asked == []
    assert asyncio.run(bot._resolve_and_send(update_for(), context_for(), "tiktok", TIKTOK)) is True
    assert asked == ["resend"]


def test_the_new_texts_exist_in_every_language():
    i18n = load(DOWNLOADER, "i18n")
    for lang in ("en", "uz", "ru"):
        for key in ("cancel_item_large", "cancel_button_large", "large_files_cancelled", "refresh_how"):
            assert i18n.t(lang, key) and "{" not in i18n.t(lang, key)
        assert "4" in i18n.t(lang, "refresh_too_soon", hours=4)
        assert "⚡19" in i18n.t(lang, "large_files_cancelled_charged", price=19, balance=419)
        assert "refresh" in i18n.COMMAND_MENU.get(lang, {"refresh": ""}) or lang == "en"
