# DownloaderBot.
import asyncio
import base64
import contextlib
import dataclasses
import datetime as dt
import itertools
import os
import shutil
import struct
import subprocess
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest

from conftest import connect, load, unadvertised


# ── the store of file ids ──

SITE, SHORT, MEDIA = unadvertised()

DOWNLOAD = "download"

VIDEO_ID = "BAACAgIAAxkBAAIEZWZw8C2wE0OSUEsjSf2cZ7z5d9H_AAKbTQACmnmBS9Vhm7c2l5aBNQQ"
PHOTO_ID = "AgACAgIAAxkBAAIEZmZw8EBKq1d0cA6v2s0d8vYbXz1OAAJ-2zEbmnmBSyJ6Wm0P6jcXAQADAgADeQADNgQ"


def _utc_today() -> date:
    """The store's "today": the UTC date, in the bot and in the database alike."""
    return datetime.now(timezone.utc).date()


@pytest.fixture()
def store():
    sent_files = load(DOWNLOAD, "sent_files")
    sent_files.configure("123456:test-token")
    sent_files.reset_stats()
    yield sent_files
    sent_files.forget_all()


@pytest.fixture()
def db(store):
    module = load(DOWNLOAD, "db")
    module.init_db()
    with connect() as conn:
        conn.execute(f"TRUNCATE {module.DB_SCHEMA}.sent_files")
        conn.commit()
    return module


def test_items_round_trip_and_are_smaller_than_the_text(store):
    pairs = [("video", VIDEO_ID)] + [("photo", PHOTO_ID)] * 3
    blob = store.encode_items(pairs)
    assert isinstance(blob, bytes)
    assert store.decode_items(blob) == pairs
    # The ids as the bytes their base64url encodes: a quarter smaller than their text.
    assert len(blob) < sum(len(file_id) for _, file_id in pairs)


def test_an_id_that_does_not_round_trip_is_kept_as_text(store):
    odd = "not/base64+at all=="
    blob = store.encode_items([("photo", odd)])
    assert store.decode_items(blob) == [("photo", odd)]


def test_what_a_row_may_not_hold(store):
    assert store.encode_items([]) is None
    assert store.encode_items([("video", VIDEO_ID)] * 11) is None
    assert store.encode_items([("audio", VIDEO_ID)]) is None
    assert store.encode_items([("video", "")]) is None
    assert store.encode_items([("video", "x" * 400)]) is None


@pytest.mark.parametrize("blob", [b"", b"\x00", b"\x01", b"\x01\x00", b"\x01\x05\x03abc",
                                  b"\x01\x00\x05ab", b"\x01\x80\x02\xff\xfe", None, 42, "text"])
def test_rows_that_do_not_read_count_as_absent(store, blob):
    assert store.decode_items(blob) is None


def test_one_key_per_post_however_it_was_shared(store):
    key = store.post_key
    assert isinstance(key("instagram", "https://www.instagram.com/p/C0de_1/", False), uuid.UUID)
    assert (key("instagram", "https://www.instagram.com/p/C0de_1/", False)
            == key("instagram", "https://www.instagram.com/reel/C0de_1/", False))
    assert (key("twitter", "https://x.com/someone/status/1234567890", False)
            == key("twitter", "https://x.com/i/status/1234567890", False))
    # A different form, a different post, or a quality mark is another row.
    assert (key("instagram", "https://www.instagram.com/p/C0de_1/", False)
            != key("instagram", "https://www.instagram.com/p/C0de_1/", True))
    assert (key("instagram", "https://www.instagram.com/p/C0de_1/", False)
            != key("instagram", "https://www.instagram.com/p/C0de_2/", False))
    watch = f"https://www.{SITE}.com/watch?v=abcdefghijk"
    assert key(SITE, watch, False) != key(SITE, watch + "#q720", False)
    assert store.post_identity(SITE, watch + "#upto480") == f"{SITE}:abcdefghijk#upto480"
    # A link no rule reads is its own identity, as before.
    assert store.post_identity("tiktok", "https://vm.tiktok.com/ZMabc/") == "https://vm.tiktok.com/ZMabc/"


def test_the_key_depends_on_the_token(store):
    first = store.post_key("instagram", "https://www.instagram.com/p/C0de_1/", False)
    store.configure("654321:another-token")
    assert store.post_key("instagram", "https://www.instagram.com/p/C0de_1/", False) != first


def test_the_table_is_compact_and_a_2_1_table_is_replaced(store):
    db = load(DOWNLOAD, "db")
    db.init_db()
    schema = db.DB_SCHEMA
    with connect() as conn:
        conn.execute(f"DROP TABLE IF EXISTS {schema}.sent_files")
        conn.execute(f"CREATE TABLE {schema}.sent_files (post_key TEXT PRIMARY KEY, items TEXT NOT NULL, "
                     f"confirmed_at TIMESTAMPTZ NOT NULL, last_used DATE NOT NULL DEFAULT CURRENT_DATE)")
        conn.execute(f"INSERT INTO {schema}.sent_files VALUES ('ab' || repeat('0', 62), '[]', now(), CURRENT_DATE)")
        conn.commit()
    db.init_db()
    db.init_db()   # a second start changes nothing
    with connect() as conn:
        types = dict(conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = 'sent_files'", (schema,)).fetchall())
        options = conn.execute(
            "SELECT reloptions FROM pg_class WHERE oid = %s::regclass", (f"{schema}.sent_files",)).fetchone()[0]
        rows = conn.execute(f"SELECT count(*) FROM {schema}.sent_files").fetchone()[0]
    assert types["post_key"] == "uuid" and types["items"] == "bytea"
    assert "fillfactor=90" in options
    assert rows == 0


def test_store_read_and_marks(db, store):
    key = store.post_key("instagram", "https://www.instagram.com/reel/C0de_1/", False)
    items = store.encode_items([("video", VIDEO_ID)])
    db.sent_files_put(key, items)
    blob, confirmed_at, last_used, large_bytes = db.sent_files_get(key)
    assert large_bytes is None
    assert store.decode_items(blob) == [("video", VIDEO_ID)]
    assert store.is_fresh(confirmed_at) and last_used == _utc_today()
    assert db.sent_files_get(store.post_key("instagram", "https://www.instagram.com/p/Other/", False)) is None

    table = f"{db.DB_SCHEMA}.sent_files"

    def version():
        with connect() as conn:
            return conn.execute(f"SELECT xmin::text FROM {table} WHERE post_key = %s", (key,)).fetchone()[0]

    # Marked today already: marking again writes no new row version.
    before = version()
    db.sent_files_used(key)
    assert version() == before
    # Marked on an earlier day: it is marked today.
    with connect() as conn:
        conn.execute(f"UPDATE {table} SET last_used = (now() AT TIME ZONE 'UTC')::date - 3 WHERE post_key = %s", (key,))
        conn.commit()
    db.sent_files_used(key)
    assert db.sent_files_get(key)[2] == _utc_today()

    db.sent_files_drop(key)
    assert db.sent_files_get(key) is None


def test_unused_rows_are_swept(db, store):
    old = store.post_key("instagram", "https://www.instagram.com/p/Old/", False)
    new = store.post_key("instagram", "https://www.instagram.com/p/New/", False)
    for key in (old, new):
        db.sent_files_put(key, store.encode_items([("photo", PHOTO_ID)]))
    with connect() as conn:
        conn.execute(f"UPDATE {db.DB_SCHEMA}.sent_files SET last_used = (now() AT TIME ZONE 'UTC')::date - %s WHERE post_key = %s",
                     (db.SENT_FILES_KEEP_DAYS + 1, old))
        conn.commit()
    db.prune_old_data()
    assert db.sent_files_get(old) is None and db.sent_files_get(new) is not None


def test_memory_of_recent_rows(store, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(store, "_monotonic", lambda: now[0])
    key = store.post_key("instagram", "https://www.instagram.com/p/C0de_1/", False)
    stamp = datetime.now(timezone.utc) - timedelta(hours=1)
    store.remember(key, b"\x01", stamp, _utc_today() - timedelta(days=1))
    assert store.recall(key) == (b"\x01", stamp, _utc_today() - timedelta(days=1), None)
    assert not store.used_today(key)
    store.note_used(key)
    assert store.used_today(key)
    # It does not decide trust: the remembered time is the stored one.
    assert store.recall(key)[1] == stamp
    now[0] += store.RECENT_SECONDS + 1
    assert store.recall(key) is None
    store.remember(key, b"\x01", stamp, None)
    store.forget(key)
    assert store.recall(key) is None
    monkeypatch.setattr(store, "RECENT_MAX", 3)
    keys = [uuid.UUID(bytes=os.urandom(16)) for _ in range(5)]
    for each in keys:
        store.remember(each, b"\x01", stamp, None)
    assert store.recall(keys[0]) is None and store.recall(keys[-1]) is not None


def test_real_telegram_ids_round_trip_byte_for_byte(store):
    # Telegram's ids are unpadded base64url; any length and any trailing bits must come back.
    for size in range(40, 80):
        file_id = base64.urlsafe_b64encode(os.urandom(size)).decode().rstrip("=")
        assert store.decode_items(store.encode_items([("video", file_id)])) == [("video", file_id)]


# The bot's resend path (bot._resend_by_file_id) with the memory in front of the database

class _Status:
    def __init__(self):
        self.deleted = 0

    async def delete(self, bot):
        self.deleted += 1


def _update(user_id=4242, chat_id=4242):
    from types import SimpleNamespace
    return SimpleNamespace(effective_user=SimpleNamespace(id=user_id),
                           effective_chat=SimpleNamespace(id=chat_id))


@pytest.fixture()
def resend(db, store, monkeypatch):
    """bot._resend_by_file_id with Telegram, the lossless setting and the lookups faked."""
    import asyncio
    from types import SimpleNamespace
    bot = load(DOWNLOAD, "bot")
    # Loading bot.py configures the store from its (absent) token: give it the test's again.
    store.configure("123456:test-token")
    calls = {"get": 0, "used": 0, "confirmed": 0, "sent": [], "lookup": "present"}

    def counted(name, real):
        def wrapper(*args):
            calls[name] += 1
            return real(*args)
        return wrapper

    monkeypatch.setattr(bot, "sent_files_get", counted("get", db.sent_files_get))
    monkeypatch.setattr(bot, "sent_files_used", counted("used", db.sent_files_used))
    monkeypatch.setattr(bot, "sent_files_confirmed", counted("confirmed", db.sent_files_confirmed))
    monkeypatch.setattr(bot, "get_lossless_enabled", lambda user_id: False)
    monkeypatch.setattr(bot, "note_job", lambda ok: None)

    async def send_media(update, context, items, lang, **kwargs):
        calls["sent"].append([file.file_id for file, _ in items])

    async def lookup(platform, url):
        return calls["lookup"]

    monkeypatch.setattr(bot, "_send_media", send_media)
    monkeypatch.setattr(bot.resolvers, "lookup", lookup)
    context = SimpleNamespace(user_data={}, bot=None)

    def run(url="https://www.instagram.com/reel/C0de_1/"):
        return asyncio.run(bot._resend_by_file_id(_update(), context, "en", _Status(), "instagram", url, None))

    return SimpleNamespace(run=run, calls=calls, bot=bot)


def test_resend_reads_the_database_once_for_a_popular_post(resend, db, store):
    key = store.post_key("instagram", "https://www.instagram.com/p/C0de_1/", False)
    db.sent_files_put(key, store.encode_items([("video", VIDEO_ID)]))
    assert resend.run() is True
    assert resend.run("https://www.instagram.com/p/C0de_1/") is True   # same post, other link
    assert resend.run() is True
    calls = resend.calls
    assert calls["sent"] == [[VIDEO_ID]] * 3
    assert calls["get"] == 1, "later sends of the same post come from memory"
    assert calls["used"] == 0, "a row stored today is already marked used today"
    assert store.stats()["remembered"] == 2


def test_resend_of_a_stale_row_asks_first_and_forgets_a_removed_post(resend, db, store):
    key = store.post_key("instagram", "https://www.instagram.com/reel/C0de_1/", False)
    db.sent_files_put(key, store.encode_items([("video", VIDEO_ID)]))
    with connect() as conn:
        conn.execute(f"UPDATE {db.DB_SCHEMA}.sent_files SET confirmed_at = now() - interval '2 days', "
                     f"last_used = (now() AT TIME ZONE 'UTC')::date - 2 WHERE post_key = %s", (key,))
        conn.commit()
    assert resend.run() is True
    assert resend.calls["confirmed"] == 1 and resend.calls["sent"] == [[VIDEO_ID]]
    row = db.sent_files_get(key)
    assert store.is_fresh(row[1]) and row[2] == _utc_today()

    # Gone from the platform: the row goes, from the database and from memory.
    with connect() as conn:
        conn.execute(f"UPDATE {db.DB_SCHEMA}.sent_files SET confirmed_at = now() - interval '2 days' "
                     f"WHERE post_key = %s", (key,))
        conn.commit()
    store.forget_all()
    resend.calls["lookup"] = "missing"
    assert resend.run() is None
    assert db.sent_files_get(key) is None and store.recall(key) is None


def test_resend_drops_ids_telegram_refuses(resend, db, store, monkeypatch):
    from telegram.error import BadRequest
    key = store.post_key("instagram", "https://www.instagram.com/reel/C0de_1/", False)
    db.sent_files_put(key, store.encode_items([("video", VIDEO_ID)]))

    async def refuse(*args, **kwargs):
        raise BadRequest("Wrong file identifier/http url specified")

    monkeypatch.setattr(resend.bot, "_send_media", refuse)
    assert resend.run() is None
    assert db.sent_files_get(key) is None and store.recall(key) is None


# ── the quality card ──

SITE_picker, SHORT_picker, MEDIA_picker = unadvertised()

MB = 1024 * 1024
LINK = f"https://{SITE_picker}.com/shorts/I-SH-mG1BDg"


def _fmt(fid, width=None, height=None, vcodec="avc1.4d401f", acodec="none", size=None, ext="mp4", **extra):
    fmt = {"format_id": fid, "width": width, "height": height, "vcodec": vcodec, "acodec": acodec,
           "ext": ext, "filesize": size}
    fmt.update(extra)
    return fmt


SHORT_picker = {
    "id": "I-SH-mG1BDg", "title": "A short", "duration": 59, "thumbnail": "https://example.org/t.jpg",
    "formats": [
        _fmt("160", 144, 256, size=1 * MB),
        _fmt("134", 360, 640, size=3 * MB),
        _fmt("135", 480, 854, size=5 * MB),
        _fmt("136", 720, 1280, size=9 * MB),
        _fmt("248", 1080, 1920, vcodec="vp9", size=14 * MB, ext="webm"),
        _fmt("137", 1080, 1920, size=20 * MB),
        _fmt("401", 2160, 3840, vcodec="av01", size=90 * MB),
        _fmt("140", vcodec="none", acodec="mp4a.40.2", size=1 * MB, ext="m4a", abr=128),
        _fmt("251", vcodec="none", acodec="opus", size=1 * MB, ext="webm", abr=160),
    ],
}

REAL = {
    "id": "x", "title": "t", "duration": 105,
    "formats": [
        _fmt("230", 360, 640, size=None, tbr=771.0, protocol="m3u8_native"),
        _fmt("134", 360, 640, size=3574337, tbr=271.9, format_note="360p"),
        _fmt("135", 480, 854, size=6370927, tbr=484.6, format_note="480p"),
        _fmt("779", 608, 1080, vcodec="vp9", size=4280972, ext="webm", format_note="480p"),
        _fmt("270", 1080, 1920, vcodec="avc1.640028", size=None, tbr=3662.0, protocol="m3u8_native"),
        _fmt("137", 1080, 1920, vcodec="avc1.640028", size=25972760, tbr=1975.8, format_note="1080p"),
        _fmt("140-drc", vcodec="none", acodec="mp4a.40.2", size=1703979, ext="m4a", abr=129.5,
             language_preference=10, format_note="English (US) original (default), medium, DRC"),
        _fmt("140-0", vcodec="none", acodec="mp4a.40.2", size=1705386, ext="m4a", abr=129.5,
             language_preference=-1, format_note="Arabic, medium"),
        _fmt("140-20", vcodec="none", acodec="mp4a.40.2", size=1703982, ext="m4a", abr=129.5,
             language_preference=10, format_note="English (US) original (default), medium"),
    ],
}

LANDSCAPE = {"duration": 600, "formats": [
    {"format_id": "160", "vcodec": "avc1.4d400c", "acodec": "none", "height": 144, "filesize": 1 * MB},
    {"format_id": "134", "vcodec": "avc1.4d401e", "acodec": "none", "height": 360, "filesize": 3 * MB},
    {"format_id": "136", "vcodec": "avc1.4d401f", "acodec": "none", "height": 720, "filesize": 30 * MB},
    {"format_id": "137", "vcodec": "avc1.640028", "acodec": "none", "height": 1080, "filesize": 90 * MB},
    {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 129, "filesize": 2 * MB},
]}

INVIDIOUS = {
    "title": "A short", "lengthSeconds": 59,
    "adaptiveFormats": [
        {"url": "https://h/videoplayback?a=1", "type": 'video/mp4; codecs="avc1.4d401e"', "size": "360x640",
         "clen": str(3 * MB), "bitrate": "1"},
        {"url": "https://h/videoplayback?a=2", "type": 'video/mp4; codecs="avc1.4d401f"', "size": "720x1280",
         "clen": str(9 * MB), "bitrate": "2"},
        {"url": "https://h/videoplayback?a=3", "type": 'video/mp4; codecs="avc1.640028"', "size": "1080x1920",
         "clen": str(20 * MB), "bitrate": "3"},
        {"url": "https://h/videoplayback?a=4", "type": 'audio/mp4; codecs="mp4a.40.2"', "clen": str(MB),
         "bitrate": "128000"},
    ],
}


@pytest.fixture()
def video():
    return load(DOWNLOAD, "video")


@pytest.fixture()
def resolvers():
    return load(DOWNLOAD, "resolvers")


def qualities(found):
    return [(q, free) for q, _, free in found["qualities"]]


# ── which versions are offered, and which one is fetched ─────────────────────

def test_choices_are_named_by_the_shorter_side_and_fit_the_limit(video):
    found = video.choices_of(SHORT_picker, 48 * MB)
    assert qualities(found) == [(360, True), (480, True), (720, True), (1080, True)]
    assert {q: size for q, size, _ in found["qualities"]}[1080] == 21 * MB
    assert found["audio"] == 1 * MB


def test_a_version_over_the_free_limit_is_paid_only_where_large_files_are_set_up(video):
    assert qualities(video.choices_of(SHORT_picker, 12 * MB)) == [(360, True), (480, True), (720, True)]
    assert qualities(video.choices_of(SHORT_picker, 12 * MB, 500 * MB)) == [
        (360, True), (480, True), (720, True), (1080, False)]


def test_a_version_with_no_stated_size_is_not_offered(video):
    info = dict(SHORT_picker, formats=[dict(f, filesize=None) if f["format_id"] == "136" else f for f in SHORT_picker["formats"]])
    assert 720 not in [q for q, _, _ in video.choices_of(info, 48 * MB)["qualities"]]


def test_at_most_five_free_qualities_and_paid_ones_never_push_them_off(video):
    heights = (240, 360, 480, 540, 720, 900, 1080)
    info = {"duration": 60, "formats": [_fmt(str(n), h * 2, h, size=(n + 1) * MB) for n, h in enumerate(heights[:6])]
            + [_fmt("big", 2160, 1080, size=200 * MB), _fmt("a", vcodec="none", acodec="mp4a.40.2", size=MB)]}
    found = video.choices_of(info, 48 * MB, 500 * MB)
    assert qualities(found) == [(360, True), (480, True), (540, True), (720, True), (900, True), (1080, False)]


def test_the_pick_is_fetched_exactly(video):
    assert video.pick_choice(SHORT_picker, 720, 48 * MB) == "136+140"
    assert video.pick_choice(SHORT_picker, 1080, 48 * MB) == "137+140"
    assert video.pick_choice(SHORT_picker, video.AUDIO, 48 * MB) == "140"
    with pytest.raises(video.TooLarge):
        video.pick_choice(SHORT_picker, 1440, 48 * MB)
    with pytest.raises(video.TooLarge):
        video.pick_choice(SHORT_picker, 1080, 10 * MB)


def test_real_listing_uses_the_sites_labels_plain_files_and_the_own_sound(video):
    found = video.choices_of(REAL, 48 * MB)
    assert [q for q, _, _ in found["qualities"]] == [360, 480, 1080]
    assert video.pick_choice(REAL, 360, 48 * MB) == "134+140-20"
    assert video.pick_choice(REAL, 1080, 48 * MB) == "137+140-20"
    assert video.pick_choice(REAL, video.AUDIO, 48 * MB) == "140-20"
    assert {q: size for q, size, _ in found["qualities"]}[1080] == 25972760 + 1703982


def test_the_default_download_goes_by_the_quality_and_a_groups_cap_by_the_height(video):
    assert video.pick_format(LANDSCAPE, 48 * MB, 480) == "134+140"
    assert video.pick_format(LANDSCAPE, 1000 * MB) == "137+140"
    chosen = video.pick_format(SHORT_picker, 48 * MB)
    picture = next(f for f in SHORT_picker["formats"] if f["format_id"] == chosen.split("+")[0])
    assert (picture["width"], picture["height"]) == (1080, 1920)


def test_invidious_lists_by_the_shorter_side_and_picks_exactly(resolvers):
    found = resolvers._invidious_choices(INVIDIOUS, "I-SH-mG1BDg", 0)
    assert [(q, free) for q, _, free in found.qualities] == [(360, True), (720, True), (1080, True)]
    assert found.audio == MB and found.thumbnail.endswith("/I-SH-mG1BDg/hqdefault.jpg")
    picture, sound = resolvers._invidious_pick(INVIDIOUS["adaptiveFormats"], 48 * MB, 720, True)
    assert picture["size"] == "720x1280" and sound["clen"] == str(MB)


def test_cobalt_is_asked_for_just_the_pick(resolvers):
    assert resolvers._cobalt_qualities()[0] == resolvers.COBALT_QUALITY
    token = resolvers._HEIGHT.set((720, True))
    try:
        assert resolvers._cobalt_qualities() == ["720"]
    finally:
        resolvers._HEIGHT.reset(token)


def test_choices_never_raise_and_skip_other_sites(resolvers, video, monkeypatch):
    assert asyncio.run(resolvers.choices("tiktok", "https://www.tiktok.com/@a/video/1")) is None

    async def refused(url, paid):
        raise video.BlockedBySource("Sign in to confirm you're not a bot", "bot_check", SITE_picker)

    monkeypatch.setattr(resolvers, "_choices_ytdlp", refused)
    monkeypatch.setattr(resolvers, "_choices_invidious", refused)
    assert asyncio.run(resolvers.choices(SITE_picker, LINK)) is None

    async def slow(url, paid):
        await asyncio.sleep(5)

    monkeypatch.setattr(resolvers, "_choices_ytdlp", slow)
    monkeypatch.setattr(resolvers, "PICK_LIST_TIMEOUT_S", 0.2)
    assert asyncio.run(resolvers.choices(SITE_picker, LINK)) is None


def test_a_resting_route_is_not_asked_to_list(resolvers, monkeypatch):
    asked = []

    async def lister(url, paid):
        asked.append(url)
        return resolvers.Choices("t", 1, None, [(360, MB, True), (720, 2 * MB, True)], MB)

    monkeypatch.setattr(resolvers, "_choices_ytdlp", lister)
    monkeypatch.setattr(resolvers, "_choices_invidious", lister)
    monkeypatch.setattr(resolvers, "_health", {})
    for _ in range(resolvers.COOLDOWN_AFTER_FAILURES):
        resolvers._record_fail(f"ytdlp:{SITE_picker}", "Sign in to confirm you're not a bot")
        resolvers._record_fail(f"invidious:{SITE_picker}", "timed out")
    assert asyncio.run(resolvers.choices(SITE_picker, LINK)) is None and asked == []
    resolvers._record_ok(f"invidious:{SITE_picker}")
    assert asyncio.run(resolvers.choices(SITE_picker, LINK)) is not None and asked == [LINK]


def test_one_version_and_no_sound_is_not_worth_a_card(resolvers):
    assert not resolvers.Choices("t", 1, None, [(720, MB, True)], None).worth_asking
    assert resolvers.Choices("t", 1, None, [(720, MB, True)], MB).worth_asking


def test_the_old_listing_setting_still_works(resolvers):
    assert resolvers.PICK_LIST_TIMEOUT_S == 10


# ── the card, a tap, and what is counted ─────────────────────────────────────

class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith(("reply_", "answer", "delete", "set")):
            async def record(*args, **kwargs):
                self.calls.append((name, args, kwargs))
                return SimpleNamespace(message_id=len(self.calls))
            return record
        raise AttributeError(name)


class FakeLive:
    made = []

    def __init__(self, text):
        self.text, self.deleted = text, False
        FakeLive.made.append(self)

    @classmethod
    async def reply_to(cls, message, text):
        return cls(text)

    async def delete(self, bot):
        self.deleted = True

    async def set(self, bot, text, **kwargs):
        self.text = text


@pytest.fixture()
def picker(monkeypatch):
    bot = load(DOWNLOAD, "bot")
    seen = {"counted": [], "sent": [], "spawned": [], "taps": [], "real_send": bot._resolve_and_send}

    async def english(*_a, **_k):
        return "en"

    async def no_refusal(*_a, **_k):
        return None

    async def resolve_and_send(update, context, platform, url, status=None, **kwargs):
        seen["sent"].append((platform, url, status))
        return True

    def spawn(context, update, work, in_flight=None):
        seen["spawned"].append(in_flight)

        async def run():
            try:
                await work()
            finally:
                if in_flight is not None:
                    bot._in_flight.pop(in_flight, None)

        seen.setdefault("work", []).append(run)

    monkeypatch.setattr(bot.i18n, "get_lang", english)
    monkeypatch.setattr(bot, "refuse_new_work", no_refusal)
    monkeypatch.setattr(bot, "record_download", lambda user_id, platform: seen["counted"].append(platform))
    monkeypatch.setattr(bot, "download_allowance", lambda user_id: {"allowed": True})
    monkeypatch.setattr(bot, "_resolve_and_send", resolve_and_send)
    monkeypatch.setattr(bot, "_spawn_download", spawn)
    monkeypatch.setattr(bot, "note_tap", lambda name: seen["taps"].append(name))
    monkeypatch.setattr(bot, "LiveMessage", FakeLive)
    monkeypatch.setattr(bot, "sibling_bots_keyboard_row", lambda *a, **k: [])
    monkeypatch.setattr(bot.delivery_cache, "note_link", lambda *a, **k: None)
    bot._in_flight.clear()
    FakeLive.made = []
    return bot, seen


def update_for(user=4242, chat=4242, data=None):
    message = Recorder()
    query = None
    if data is not None:
        query = Recorder()
        query.data, query.message = data, message
    return SimpleNamespace(effective_user=SimpleNamespace(id=user), effective_chat=SimpleNamespace(id=chat),
                           effective_message=message, callback_query=query, message=message)


def context_for():
    return SimpleNamespace(user_data={}, bot=SimpleNamespace())


def offered(bot, monkeypatch, found):
    async def choices(platform, url, paid_bytes=0):
        return found

    monkeypatch.setattr(bot.resolvers, "choices", choices)


def found_card(resolvers, paid=False):
    rows = [(360, 3 * MB, True), (720, 9 * MB, True)] + ([(1080, 120 * MB, False)] if paid else [])
    return resolvers.Choices("A short", 59, "https://example.org/t.jpg", rows, None)


def test_a_link_gets_a_card_and_nothing_is_counted_yet(picker, resolvers, monkeypatch):
    bot, seen = picker
    offered(bot, monkeypatch, found_card(resolvers))

    # A premium user's order: somebody without a donation gets 720p first.
    async def not_limited(_user_id):
        return False

    monkeypatch.setattr(bot, "_limited", not_limited)
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE_picker, LINK))
    name, args, kwargs = update.effective_message.calls[-1]
    assert name == "reply_photo" and args[0] == "https://example.org/t.jpg"
    assert kwargs["caption"] == "🎞 A short\n⏱ 0:59\n\nPick a quality:"
    labels = [b.text for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert labels == ["🎬 360p · 3.0 MB", "🎬 720p · 9.0 MB"]
    assert seen["counted"] == [] and seen["sent"] == [] and FakeLive.made[0].deleted
    assert "pick.offered" in seen["taps"]


def test_a_tap_counts_once_and_fetches_that_version_and_the_buttons_stay(picker, resolvers, monkeypatch):
    bot, seen = picker
    offered(bot, monkeypatch, found_card(resolvers))
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE_picker, LINK))
    token = next(iter(context.user_data["picks"]))
    for quality in (720, 360):
        tap = update_for(data=f"pick:{token}:{quality}")
        asyncio.run(bot.pick_callback(tap, context))
        asyncio.run(seen["work"][-1]())
    assert seen["counted"] == [SITE_picker, SITE_picker]
    assert [url for _, url, _ in seen["sent"]] == [LINK + "#q720", LINK + "#q360"]
    assert token in context.user_data["picks"]


def test_a_paid_quality_is_marked_and_a_tap_on_it_charges_nothing_by_itself(picker, resolvers, monkeypatch):
    bot, seen = picker
    offered(bot, monkeypatch, found_card(resolvers, paid=True))

    async def not_limited(_user_id):
        return False                  

    monkeypatch.setattr(bot, "_limited", not_limited)
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE_picker, LINK))
    _, _, kwargs = update.effective_message.calls[-1]
    labels = [b.text for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert labels[-1] == "⚡ 1080p · 120 MB" and "⚡ — over" in kwargs["caption"]
    token = next(iter(context.user_data["picks"]))
    for _ in range(2):
        asyncio.run(bot.pick_callback(update_for(data=f"pick:{token}:1080"), context))
        asyncio.run(seen["work"][-1]())
    assert seen["counted"] == [SITE_picker, SITE_picker]
    assert [url for _, url, _ in seen["sent"]] == [LINK + "#q1080", LINK + "#q1080"]


def test_an_old_card_says_so(picker):
    bot, seen = picker
    tap = update_for(data="pick:0123456789:720")
    asyncio.run(bot.pick_callback(tap, context_for()))
    name, args, kwargs = tap.callback_query.calls[-1]
    assert name == "answer" and args[0] == "These buttons are too old now — send the link again."
    assert kwargs.get("show_alert") and seen["counted"] == [] and seen["sent"] == []


def test_when_nothing_lists_the_versions_the_link_downloads_at_once(picker, monkeypatch):
    bot, seen = picker
    offered(bot, monkeypatch, None)
    update = update_for()
    asyncio.run(bot._offer_choices(update, context_for(), SITE_picker, LINK))
    assert seen["counted"] == [SITE_picker] and [(p, u) for p, u, _ in seen["sent"]] == [(SITE_picker, LINK)]
    assert "pick.not_listed" in seen["taps"]


def test_only_a_private_chat_link_to_that_site_waits_for_a_tap(picker, monkeypatch):
    bot, seen = picker
    asked = []

    async def offer(update, context, platform, url, refresh=False):
        asked.append(url)

    monkeypatch.setattr(bot, "_offer_choices", offer)
    monkeypatch.setattr(bot, "_already_in_flight", lambda key: False)

    def link_update(text):
        update = update_for()
        update.message = SimpleNamespace(text=text, caption=None, reply_text=update.effective_message.reply_text)
        return update

    asyncio.run(bot.handle_link(link_update(LINK), context_for()))
    asyncio.run(seen["work"][-1]())
    assert len(asked) == 1 and "I-SH-mG1BDg" in asked[0] and seen["counted"] == []

    asyncio.run(bot.handle_link(link_update("https://www.instagram.com/reel/abc/"), context_for()))
    asyncio.run(seen["work"][-1]())
    assert seen["counted"] == ["instagram"] and seen["sent"][-1][0] == "instagram"

    token = bot._GROUP.set({"quality": 0, "on": True})
    try:
        asyncio.run(bot.handle_link(link_update(LINK), context_for()))
        asyncio.run(seen["work"][-1]())
    finally:
        bot._GROUP.reset(token)
    assert len(asked) == 1 and seen["counted"] == ["instagram", SITE_picker] and seen["sent"][-1][0] == SITE_picker


# ── just the sound ───────────────────────────────────────────────────────────

def test_the_sound_travels_on_the_link_too(picker):
    bot, _ = picker
    assert bot._split_choice(bot._with_sound(LINK)) == (LINK, None, False, True)
    assert bot._split_choice(bot._with_height(LINK, 720)) == (LINK, 720, True, False)
    assert bot._split_height(bot._with_sound(LINK)) == (LINK, None, False)


def test_a_card_offers_the_sound_and_a_tap_fetches_only_that(picker, resolvers, monkeypatch):
    bot, seen = picker
    found = resolvers.Choices("A short", 59, None, [(360, 3 * MB, True), (720, 9 * MB, True)], MB)
    offered(bot, monkeypatch, found)
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE_picker, LINK))
    name, args, kwargs = update.effective_message.calls[-1]
    assert name == "reply_text" and args[0].endswith("Pick a quality, or just the sound:")
    labels = [b.text for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert labels[-1] == "🎵 Sound only · 1.0 MB"
    token = next(iter(context.user_data["picks"]))
    asked = {}

    async def resolve_and_send(update, context, platform, url, status=None, title=None, duration=None, **kw):
        asked.update(url=url, title=title, duration=duration)
        return True

    monkeypatch.setattr(bot, "_resolve_and_send", resolve_and_send)
    asyncio.run(bot.pick_callback(update_for(data=f"pick:{token}:a"), context))
    asyncio.run(seen["work"][-1]())
    assert asked == {"url": LINK + "#sound", "title": "A short", "duration": 59}
    assert seen["counted"] == [SITE_picker] and "pick.audio" in seen["taps"]


def test_every_route_takes_just_the_sound(resolvers, video, monkeypatch):
    token = resolvers._SOUND.set(True)
    try:
        assert resolvers._cobalt_qualities() == [resolvers.COBALT_AUDIO]
    finally:
        resolvers._SOUND.reset(token)
    sound = resolvers._invidious_sound_format(INVIDIOUS["adaptiveFormats"])
    assert sound["clen"] == str(MB)
    seen = {}

    def download_video(url, out_dir, max_mb=None, cancel=None, height=None, exact=False, sound=False, best=False):
        seen["sound"] = sound
        return out_dir + "/x.m4a"

    monkeypatch.setattr(video, "download_video", download_video)
    token = resolvers._SOUND.set(True)
    try:
        resolved = asyncio.run(resolvers._ytdlp_provider(SITE_picker)(LINK))
    finally:
        resolvers._SOUND.reset(token)
    assert seen["sound"] is True and resolved.items[0].kind == "audio"


def test_the_sound_comes_as_an_audio_file_with_the_title_and_skips_the_caches(picker, resolvers, monkeypatch,
                                                                             tmp_path):
    bot, seen = picker
    path = tmp_path / "x.m4a"
    path.write_bytes(b"\0\0\0\x18ftypM4A " + b"x" * 64)

    def must_not(*_a, **_k):
        raise AssertionError("a sound file is never kept or resent from a stored id")

    async def must_not_async(*_a, **_k):
        must_not()

    async def resolve(platform, url, max_mb=None, height=None, exact=False, sound=False, best=False):
        assert sound and url == LINK
        return resolvers.Resolved(SITE_picker, "ytdlp", [resolvers.MediaItem("audio", path=str(path),
                                                                           filename="x.m4a")])

    @contextlib.asynccontextmanager
    async def nothing(*_a, **_k):
        yield

    async def quiet(*_a, **_k):
        return None

    async def no_credit(*_a, **_k):
        return False

    monkeypatch.setattr(bot, "_resolve_and_send", seen["real_send"])
    monkeypatch.setattr(bot, "_resend_by_file_id", must_not_async)
    monkeypatch.setattr(bot, "_store_sent_files", must_not_async)
    monkeypatch.setattr(bot.delivery_cache, "take", must_not)
    monkeypatch.setattr(bot.delivery_cache, "keep", must_not)
    monkeypatch.setattr(bot.resolvers, "resolve", resolve)
    monkeypatch.setattr(bot.lifecycle, "busy", nothing)
    monkeypatch.setattr(bot, "_disk_room", lambda mb: True)
    monkeypatch.setattr(bot, "_hold_disk", lambda mb: None)
    monkeypatch.setattr(bot.resources, "release_disk", lambda held: None)
    monkeypatch.setattr(bot, "_credit_wanted", no_credit)
    monkeypatch.setattr(bot, "_nudge_kb", lambda *a, **k: None)
    monkeypatch.setattr(bot, "_after_send", quiet)
    monkeypatch.setattr(bot, "note_job", lambda *a, **k: None)
    monkeypatch.setattr(bot, "note_stat", lambda *a, **k: None)
    update = update_for()
    assert asyncio.run(bot._resolve_and_send(update, context_for(), SITE_picker, LINK + "#sound",
                                             title="A short: the song", duration=59))
    name, args, kwargs = update.effective_message.calls[-1]
    assert name == "reply_audio" and kwargs["title"] == "A short: the song"
    assert kwargs["filename"] == "TestDownloader_A short the song.m4a" and kwargs["duration"] == 59


# ── a refreshed post, a large file sent again ──

assert picker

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
    big_files = load(DOWNLOAD, "big_files")
    type_id, dc, reference, media_id, access_hash, sub, version = _unpack(VIDEO_ID)
    monkeypatch.setattr(big_files, "FILE_ID_SUB_VERSION", sub)
    # the parts of an id the Bot API gave, put back together, give that id again
    assert big_files.bot_file_id(type_id & 0xFFFFFF, dc, media_id, access_hash, reference) == VIDEO_ID
    assert type_id & big_files.FILE_REFERENCE_FLAG and version == 4


def test_a_sent_message_gives_a_video_or_a_document_id():
    big_files = load(DOWNLOAD, "big_files")
    document = SimpleNamespace(dc_id=5, id=-123456789, access_hash=987654321, file_reference=b"\x01" * 25)
    message = SimpleNamespace(media=SimpleNamespace(document=document))
    kind, file_id = big_files._sent_file_id(message, True)
    assert kind == "video" and _unpack(file_id)[:5] == (4 | big_files.FILE_REFERENCE_FLAG, 5, b"\x01" * 25,
                                                        -123456789, 987654321)
    kind, file_id = big_files._sent_file_id(message, False)
    assert kind == "document" and _unpack(file_id)[0] & 0xFF == 5
    assert base64.urlsafe_b64decode(file_id + "=" * (-len(file_id) % 4)).hex().startswith("0500020205000319")
    assert big_files._sent_file_id(SimpleNamespace(media=None), True) is None


def test_long_zero_runs_are_split_as_tdlib_reads_them():
    big_files = load(DOWNLOAD, "big_files")
    assert big_files._zero_rle(b"\1" + b"\0" * 300 + b"\2") == b"\1\0\xfa\0\x32\2"


def test_send_document_hands_back_the_id(monkeypatch):
    big_files = load(DOWNLOAD, "big_files")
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

    # Everybody here is 4242 with the same link, and the database is one for the whole run.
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
    assert "/cancel stops it, but the ⚡TestCredits are not given back (at least ⚡19)." in said[0]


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
    asyncio.run(bot._start_link(update, context_for(), SITE_picker, LINK + "#q720"))
    asyncio.run(seen["work"][-1]())
    assert seen["sent"][-1][:2] == (SITE_picker, LINK + "#q720")


def test_cancel_with_no_large_download_lists_only_the_shared_items(large):
    bot, *_ = large
    update, context = update_for(), context_for()
    assert asyncio.run(bot._cancel_items(update, context, "en")) == []
    assert bot._cancel_item(update, context, "en", bot.LARGE_CANCEL_KEY) is None


# ── /refresh ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def store_large():
    sent_files = load(DOWNLOAD, "sent_files")
    sent_files.configure("123456:test-token")
    yield sent_files
    sent_files.forget_all()


def test_a_refresh_is_one_per_post_whatever_the_quality(store_large):
    assert store_large.refresh_key(SITE_picker, LINK) == store_large.refresh_key(SITE_picker, LINK + "#q720")
    assert store_large.refresh_key(SITE_picker, LINK) != store_large.refresh_key("tiktok", TIKTOK)
    keys = store_large.variant_keys(SITE_picker, LINK + "#q720", ["#q720", "#best"])
    for url in (LINK, LINK + "#q720", LINK + "#best"):
        for lossless in (False, True):
            assert store_large.post_key(SITE_picker, url, lossless) in keys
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
    context.user_data["redeliver"] = {"abc": {"platform": SITE_picker, "url": LINK + "#q720"}}
    button = SimpleNamespace(callback_data=bot.REDELIVER_PREFIX + "abc")
    delivery = _message(caption="via @bot", markup=SimpleNamespace(inline_keyboard=[[button]]))
    assert bot._refresh_target(context, delivery) == (SITE_picker, LINK + "#q720")
    assert bot._refresh_target(context, _message(text="no link here")) is None


@pytest.fixture()
def refreshing(picker, store_large, monkeypatch):
    bot, seen = picker
    seen.update(dropped=[], marked=[], started=[], cache_dropped=[])
    bot._refreshing_now.clear()
    last = {"at": None}
    monkeypatch.setattr(bot, "sent_files", store_large)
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
    i18n = load(DOWNLOAD, "i18n")
    for lang in ("en", "uz", "ru"):
        for key in ("cancel_item_large", "cancel_button_large", "large_files_cancelled", "refresh_how"):
            assert i18n.t(lang, key) and "{" not in i18n.t(lang, key)
        assert "4" in i18n.t(lang, "refresh_too_soon", hours=4)
        assert "⚡19" in i18n.t(lang, "large_files_cancelled_charged", price=19, balance=419)
        assert "refresh" in i18n.COMMAND_MENU.get(lang, {"refresh": ""}) or lang == "en"


# ── large downloads and what they cost ──


PERSON = 4242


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
    again.db.note_had_large(user + 1, store.had_key("tiktok", TIKTOK))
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
    assert status.text == "⚠️ This action will consume TestCredits: at least ⚡19." and again.ledger == []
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
    platforms = load(DOWNLOAD, "platforms")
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
    bot = load(DOWNLOAD, "bot")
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
    resolvers = load(DOWNLOAD, "resolvers")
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
    resolvers = load(DOWNLOAD, "resolvers")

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


# ── "Best available" ──


@pytest.fixture()
def video_available():
    return load(DOWNLOAD, "video")


@pytest.fixture()
def resolvers_available():
    return load(DOWNLOAD, "resolvers")


def test_best_takes_the_tallest_picture_and_the_richest_sound(video_available):
    chosen, size, picture = video_available.best_of(SHORT_picker, 200 * MB)
    assert chosen == "401+251" and size == 91 * MB and video_available.quality_of(picture) == 2160


def test_best_steps_down_only_to_fit_the_budget(video_available):
    chosen, size, picture = video_available.best_of(SHORT_picker, 48 * MB)
    assert video_available.quality_of(picture) == 1080 and size <= 48 * MB * video_available.SIZE_MARGIN
    assert video_available.best_of({"duration": 10, "formats": [_fmt("1", 720, 1280, size=90 * MB,
                                                           acodec="mp4a")]}, 48 * MB) is None


def test_best_prefers_frame_rate_then_bitrate_and_standard_range(video_available):
    info = {"duration": 60, "formats": [
        _fmt("a", 1440, 2560, vcodec="vp9", size=40 * MB, fps=30, tbr=9000),
        _fmt("b", 1440, 2560, vcodec="vp9", size=60 * MB, fps=60, tbr=8000, dynamic_range="HDR10"),
        _fmt("c", 1440, 2560, vcodec="vp9", size=50 * MB, fps=60, tbr=7000, dynamic_range="SDR"),
        _fmt("s", vcodec="none", acodec="opus", size=MB, abr=160),
    ]}
    assert video_available.best_of(info, 500 * MB)[0] == "c+s"


def test_best_never_goes_over_its_height_trusts_a_stated_size_and_skips_compressed_or_dubbed_sound(video_available, monkeypatch):
    monkeypatch.setattr(video_available, "BEST_MAX_HEIGHT", 1440)
    assert video_available.quality_of(video_available.best_of(SHORT_picker, 500 * MB)[2]) == 1080
    chosen, _, _ = video_available.best_of(REAL, 500 * MB)
    assert chosen == "137+140-20"


def test_the_choice_says_whether_it_is_free(video_available):
    assert video_available.best_choice(SHORT_picker, 48 * MB, 0)[0] == 1080
    quality, fps, size, free = video_available.best_choice(SHORT_picker, 48 * MB, 2000 * MB)
    assert (quality, size, free) == (2160, 91 * MB, False)
    assert video_available.choices_of(SHORT_picker, 48 * MB, 2000 * MB)["best"] == (quality, fps, size, free)


def test_the_marks_travel_and_come_off(picker):
    bot, _ = picker
    assert bot._split_best(LINK + "#best") == (LINK, True, False)
    assert bot._split_best(LINK + "#bestpaid") == (LINK, True, True)
    assert bot._split_choice(LINK + "#bestpaid") == (LINK, None, False, False)
    assert bot._with_group_quality(LINK, "best") == LINK + "#best"
    assert bot._with_group_quality(LINK, 0) == LINK
    assert bot._with_group_quality(LINK, 480) == LINK + "#upto480"


def test_groups_and_channels_keep_best_and_auto():
    groups, channels = load(DOWNLOAD, "groups"), load(DOWNLOAD, "channels")
    for module in (groups, channels):
        changed = module.apply(module.normalize({}), "q", "best")
        assert changed["quality"] == "best" and module.normalize(changed)["quality"] == "best"
        assert module.normalize({"quality": 0})["quality"] == 0
        assert module.apply(changed, "q", "720")["quality"] == 720
        assert module.apply(changed, "q", "worst") is None


def test_the_group_settings_show_best_available_and_auto(picker):
    bot, _ = picker
    groups = load(DOWNLOAD, "groups")
    _, markup = bot._group_settings_view("en", dict(groups.normalize({}), quality="best"))
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "• 🏆 Best available (as a file)" in labels and "Auto" in labels and "720p" in labels


def test_the_card_puts_best_first_with_its_note(picker, resolvers_available, monkeypatch):
    bot, seen = picker
    monkeypatch.setattr(bot, "_limited", mock.AsyncMock(return_value=False))
    found = found_card(resolvers_available)
    found.best = (2160, 60, 300 * MB, False)
    offered(bot, monkeypatch, found)
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE_picker, LINK))
    _, _, kwargs = update.effective_message.calls[-1]
    rows = kwargs["reply_markup"].inline_keyboard
    assert rows[0][0].text == "🏆 Best available · 2160p60 · 300 MB ⚡"
    assert "Can only be sent as a file." in kwargs["caption"] and "⚡" in kwargs["caption"]
    token = next(iter(context.user_data["picks"]))
    asyncio.run(bot.pick_callback(update_for(data=f"pick:{token}:b"), context))
    asyncio.run(seen["work"][-1]())
    assert seen["sent"][-1][1] == LINK + "#bestpaid" and "pick.best" in seen["taps"]


def test_a_card_without_best_refuses_a_best_tap(picker, resolvers_available, monkeypatch):
    bot, seen = picker
    offered(bot, monkeypatch, found_card(resolvers_available))
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE_picker, LINK))
    token = next(iter(context.user_data["picks"]))
    tap = update_for(data=f"pick:{token}:b")
    asyncio.run(bot.pick_callback(tap, context))
    assert not seen.get("work") and "pick.expired" in seen["taps"]


def test_best_is_fetched_as_best_and_sent_as_a_file_with_no_switch_back(picker, resolvers_available, monkeypatch, tmp_path):
    bot, seen = picker
    monkeypatch.setattr(bot, "_limited", mock.AsyncMock(return_value=False))
    path = tmp_path / "x.mp4"
    path.write_bytes(b"\0" * 64)
    asked = {}

    async def resolve(platform, url, max_mb=None, height=None, exact=False, sound=False, best=False):
        asked.update(url=url, best=best)
        return resolvers_available.Resolved(SITE_picker, "ytdlp", [resolvers_available.MediaItem("video", path=str(path), filename="x.mp4")])

    @contextlib.asynccontextmanager
    async def nothing(*_a, **_k):
        yield

    async def quiet(*_a, **_k):
        return None

    async def details(path, run=None):
        return "dt:3840x2160:60:20000:vp9:160:opus:mp4:300000"

    monkeypatch.setattr(bot, "_resolve_and_send", seen["real_send"])
    monkeypatch.setattr(bot, "_resend_by_file_id", quiet)
    monkeypatch.setattr(bot, "_store_sent_files", quiet)
    monkeypatch.setattr(bot.delivery_cache, "take", lambda *a, **k: None)
    monkeypatch.setattr(bot.delivery_cache, "keep", lambda *a, **k: False)
    monkeypatch.setattr(bot.delivery_cache, "usable", lambda *a, **k: False)
    monkeypatch.setattr(bot.resolvers, "resolve", resolve)
    monkeypatch.setattr(bot.lifecycle, "busy", nothing)
    monkeypatch.setattr(bot, "_disk_room", lambda mb: True)
    monkeypatch.setattr(bot, "_hold_disk", lambda mb: None)
    monkeypatch.setattr(bot.resources, "release_disk", lambda held: None)
    monkeypatch.setattr(bot, "_caption_for", quiet)
    monkeypatch.setattr(bot, "_after_send", quiet)
    monkeypatch.setattr(bot, "note_job", lambda *a, **k: None)
    monkeypatch.setattr(bot, "note_stat", lambda *a, **k: None)
    monkeypatch.setattr(bot.video, "details", details)
    monkeypatch.setattr(bot.large_files, "CONFIGURED", False)
    monkeypatch.setattr(bot, "get_lossless_enabled", lambda user_id: False)
    update, context = update_for(), context_for()
    assert asyncio.run(bot._resolve_and_send(update, context, SITE_picker, LINK + "#best"))
    assert asked == {"url": LINK, "best": True}
    name, _, kwargs = update.effective_message.calls[-1]
    assert name == "reply_document"
    labels = [(b.text, b.callback_data) for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert labels == [("ℹ️ Details", "dt:3840x2160:60:20000:vp9:160:opus:mp4:300000")]
    remembered = next(iter(context.user_data["redeliver"].values()))
    assert remembered["spent"] == ["redo"] and remembered["details"].startswith("dt:")


def test_a_paid_best_goes_straight_to_the_large_route(picker, monkeypatch):
    bot, seen = picker
    went = []

    async def large(update, context, status, lang, platform, url, post_url=None, **_k):
        went.append(url)
        return True

    async def quiet(*_a, **_k):
        return None

    @contextlib.asynccontextmanager
    async def nothing(*_a, **_k):
        yield

    monkeypatch.setattr(bot, "_resolve_and_send", seen["real_send"])
    monkeypatch.setattr(bot, "_resend_by_file_id", quiet)
    monkeypatch.setattr(bot.delivery_cache, "take", lambda *a, **k: None)
    monkeypatch.setattr(bot.delivery_cache, "usable", lambda *a, **k: False)
    monkeypatch.setattr(bot.lifecycle, "busy", nothing)
    monkeypatch.setattr(bot, "_disk_room", lambda mb: True)
    monkeypatch.setattr(bot, "_large_download", large)
    monkeypatch.setattr(bot.large_files, "CONFIGURED", True)
    assert asyncio.run(bot._resolve_and_send(update_for(), context_for(), SITE_picker, LINK + "#bestpaid"))
    assert went == [LINK + "#bestpaid"]


FFPROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 640, "height": 360, "avg_frame_rate": "30000/1001",
         "bit_rate": "800000", "disposition": {"attached_pic": 0}},
        {"codec_type": "audio", "codec_name": "aac", "bit_rate": "128000", "disposition": {"attached_pic": 0}},
    ],
    "format": {"size": str(5 * MB), "bit_rate": "930000"},
}


def test_details_fit_a_button_and_read_back(video_available):
    code = video_available.details_from_ffprobe(FFPROBE, ".mp4")
    assert code == "dt:640x360:29.97:800:h264:128:aac:mp4:5120" and len(code) <= 64
    assert video_available.parse_details(code) == {"size": "640×360", "fps": "29.97", "video_kbps": 800,
                                         "video_codec": "h264", "audio_kbps": 128, "audio_codec": "aac",
                                         "format": "mp4", "kb": 5120}
    assert video_available.parse_details("dt:nonsense") is None and video_available.parse_details("redo:x") is None


def test_details_work_out_a_missing_picture_rate_and_skip_cover_art(video_available):
    data = {"streams": [{"codec_type": "video", "codec_name": "mjpeg", "width": 300, "height": 300,
                         "disposition": {"attached_pic": 1}},
                        {"codec_type": "video", "codec_name": "vp9", "width": 3840, "height": 2160,
                         "avg_frame_rate": "60/1", "disposition": {"attached_pic": 0}},
                        {"codec_type": "audio", "codec_name": "opus", "bit_rate": "160000"}],
            "format": {"size": str(300 * MB), "bit_rate": "20160000"}}
    found = video_available.parse_details(video_available.details_from_ffprobe(data, ".webm"))
    assert found["video_codec"] == "vp9" and found["video_kbps"] == 20000 and found["size"] == "3840×2160"
    sound_only = video_available.details_from_ffprobe({"streams": [data["streams"][2]], "format": {}}, ".m4a")
    assert video_available.parse_details(sound_only)["size"] is None


def test_the_details_alert_is_short_and_translated(picker):
    bot, _ = picker
    found = bot.video.parse_details("dt:3840x2160:60:20000:vp9:0:-:webm:307200")
    text = bot._details_text("ru", found)
    assert text == "📐 3840×2160 · 60 fps\n🎞 VP9 · 20.0 Мбит/с\n🔇 Без звука\n📦 WEBM · 300 МБ" and len(text) <= 200


@pytest.mark.skipif(not shutil.which("ffprobe") or not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_details_from_a_real_file(video_available, tmp_path):
    path = tmp_path / "t.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-c:a", "aac",
                    str(path)], check=True)
    found = video_available.parse_details(asyncio.run(video_available.details(str(path))))
    assert found["size"] == "320×240" and found["fps"] == "25" and found["audio_codec"] == "aac"
    assert found["format"] == "mp4"


def test_a_paid_best_that_arrives_small_is_sent_free(picker, resolvers_available, monkeypatch, tmp_path):
    bot, _ = picker
    path = tmp_path / "x.mp4"
    path.write_bytes(b"\0" * 1024)
    sent, asked = [], {}

    async def resolve(platform, url, max_mb=None, height=None, exact=False, sound=False, best=False):
        asked.update(url=url, best=best, max_mb=max_mb)
        return resolvers_available.Resolved(SITE_picker, "ytdlp", [resolvers_available.MediaItem("video", path=str(path), filename="x.mp4")])

    async def download(item, max_mb=None):
        return item.path

    async def send_large(update, context, items, lang, status=None, as_file=False, **_k):
        sent.append(as_file)
        return None, None

    def must_not(*_a, **_k):
        raise AssertionError("nothing is charged for a file within the free limit")

    async def yes(*_a, **_k):
        return True

    monkeypatch.setattr(bot.large_files, "available", lambda chat_id: True)
    monkeypatch.setattr(bot.large_files, "FREE_COUNT", 0)
    monkeypatch.setattr(bot, "get_large_files_enabled", lambda user_id: True)
    monkeypatch.setattr(bot.family_link, "star_balance", lambda user_id: 10 ** 6)
    monkeypatch.setattr(bot.family_link, "spend_stars", must_not)
    monkeypatch.setattr(bot, "_make_room", lambda mb: None)
    monkeypatch.setattr(bot, "_disk_room", lambda mb: True)
    monkeypatch.setattr(bot, "_hold_disk", lambda mb: None)
    monkeypatch.setattr(bot.resources, "release_disk", lambda held: None)
    monkeypatch.setattr(bot.resolvers, "resolve", resolve)
    monkeypatch.setattr(bot.resolvers, "download", download)
    monkeypatch.setattr(bot, "_send_large", send_large)
    monkeypatch.setattr(bot, "note_job", lambda *a, **k: None)
    monkeypatch.setattr(bot, "note_stat", lambda *a, **k: None)
    status = FakeLive("")
    assert asyncio.run(bot._large_download(update_for(), context_for(), status, "en", SITE_picker, LINK + "#bestpaid"))
    assert asked["best"] is True and asked["url"] == LINK and sent == [True] and status.deleted


# ── what is free without a donation ──


@pytest.fixture(scope="module")
def video_limits():
    return load(DOWNLOAD, "video")


@pytest.fixture(scope="module")
def resolvers_limits():
    return load(DOWNLOAD, "resolvers")


def _fmt_limits(name, width=0, height=0, vcodec="avc1.4d", acodec="none", size=MB):
    return {"format_id": name, "ext": "mp4", "width": width, "height": height, "vcodec": vcodec,
            "acodec": acodec, "filesize": size, "tbr": height}


SOUND = _fmt_limits("a", vcodec="none", acodec="mp4a.40.2")
WIDE = {"duration": 60, "formats": [_fmt_limits("360", 640, 360), _fmt_limits("720", 1280, 720), _fmt_limits("1080", 1920, 1080), SOUND]}
TALL = {"duration": 60, "formats": [_fmt_limits("480", 480, 854), _fmt_limits("720", 720, 1280), _fmt_limits("1080", 1080, 1920), SOUND]}
ONLY = {"duration": 60, "formats": [_fmt_limits("1080", 1080, 1920), SOUND]}


def test_the_best_version_of_at_most_720p_whichever_way_the_video_stands(video_limits):
    for info in (WIDE, TALL):
        assert video_limits.pick_format(info, 48 * MB) == "1080+a"
        assert video_limits.pick_format(info, 48 * MB, quality=720) == "720+a"
        assert video_limits.best_of(info, 48 * MB, 720)[0] == "720+a"
    assert video_limits.pick_format(ONLY, 48 * MB, quality=720) == "1080+a", "the only version there is, is not refused"


def test_the_card_does_not_offer_one_version_twice(video_limits):
    info = {"duration": 60, "formats": [dict(_fmt_limits("137", 1920, 804), format_note="1080p"),
                                        dict(_fmt_limits("136", 1280, 536), format_note="720p"),
                                        _fmt_limits("270", 1920, 804), _fmt_limits("232", 1280, 536), SOUND]}
    assert [q for q, _, _ in video_limits.choices_of(info, 48 * MB)["qualities"]] == [720, 1080]


def test_three_minutes_have_a_second_of_grace():
    limits = load(DOWNLOAD, "free_limits")
    assert (limits.HEIGHT, limits.SECONDS, limits.MINUTES) == (720, 180, 3)
    assert not any(limits.too_long(s) for s in (None, 0, 179, 180, 180.9)) and limits.too_long(181)


def test_each_route_gives_the_free_version_or_says_too_long(resolvers_limits, monkeypatch):
    def ask(provider, answer, free=True):
        async def get(*_a, **_k):
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: answer)

        monkeypatch.setattr(resolvers_limits, "_get", get)
        token = resolvers_limits._FREE.set(free)
        try:
            return asyncio.run(provider).items[0].url
        finally:
            resolvers_limits._FREE.reset(token)

    tiktok = {"code": 0, "data": {"id": "1", "duration": 60, "hdplay": "https://x/hd", "play": "https://x/sd"}}
    assert ask(resolvers_limits._tt_tikwm(TIKTOK), tiktok) == "https://x/sd"
    assert ask(resolvers_limits._tt_tikwm(TIKTOK), tiktok, free=False) == "https://x/hd"
    tiktok["data"]["duration"] = 200
    with pytest.raises(resolvers_limits.ProviderFailed) as failed:
        ask(resolvers_limits._tt_tikwm(TIKTOK), tiktok)
    assert failed.value.kind == "too_long"

    def tweet(**more):
        return {"tweet": {"media": {"all": [dict({"type": "video", "duration": 30,
                                                  "url": "https://video.twimg.com/v/1080x1920/a.mp4"}, **more)]}}}

    post = "https://x.com/a/status/1"
    listed = [{"url": f"https://video.twimg.com/v/{size}/a.mp4"} for size in ("480x852", "720x1280", "1080x1920")]
    assert "/720x1280/" in ask(resolvers_limits._tw_fxtwitter(post), tweet(variants=listed))
    assert "/1080x1920/" in ask(resolvers_limits._tw_fxtwitter(post), tweet(variants=listed), free=False)
    with pytest.raises(resolvers_limits.ProviderFailed) as failed:
        ask(resolvers_limits._tw_vxtwitter(post), tweet())
    assert failed.value.kind == "error", "the next route is asked: it lists the smaller ones"
    with pytest.raises(resolvers_limits.ProviderFailed) as failed:
        ask(resolvers_limits._tw_fxtwitter(post), tweet(variants=listed, duration=400))
    assert failed.value.kind == "too_long"


def test_too_long_ends_the_chain_and_costs_the_route_no_mark(resolvers_limits, monkeypatch):
    asked, marked = [], []

    async def first(url):
        asked.append("first")
        resolvers_limits._within_free_length(600)

    async def second(url):
        asked.append("second")

    monkeypatch.setitem(resolvers_limits.PROVIDERS, "tiktok", [("first", first), ("second", second)])
    monkeypatch.setattr(resolvers_limits, "_record_fail", lambda *a: marked.append(a))
    with pytest.raises(resolvers_limits.NothingWorked) as failed:
        asyncio.run(resolvers_limits.resolve("tiktok", TIKTOK, free=True))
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


def test_the_card_marks_what_is_over_them(free, resolvers_limits, monkeypatch):
    bot = free.bot
    monkeypatch.setattr(bot.large_files, "CONFIGURED", True)
    found = resolvers_limits.Choices("A", 60, None, [(720, MB, True), (1080, 2 * MB, True)], MB, (1080, 30, 2 * MB, True))
    card = bot._within_free(found)
    assert card.qualities == [(720, MB, True)] and card.best[3] is False and card.audio == MB
    # The relays list no Best: their 1080p is offered as one.
    relays = bot._within_free(dataclasses.replace(found, best=None))
    assert relays.qualities == [(720, MB, True)] and relays.best == (1080, 0, 2 * MB, False)
    long = bot._within_free(resolvers_limits.Choices("A", 600, None, [(360, MB, True), (720, MB, True)], MB))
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
    progress = load(DOWNLOAD, "progress")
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


# ── inline mode ──


PERSON_mode, OPERATOR = 6161, 6900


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
    bot = load(DOWNLOAD, "bot")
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

    user = SimpleNamespace(id=PERSON_mode, language_code="en")
    asyncio.run(state.bot.inline_query(SimpleNamespace(
        inline_query=SimpleNamespace(query=text, from_user=user, answer=answer)), None))
    return answers[0]


def _pick(state, result_id="fetch", text=TIKTOK, message_id="inline-1", bot=None):
    bot, tasks = bot or FakeBot(), []
    user = SimpleNamespace(id=PERSON_mode, language_code="en")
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
    assert inlined.db.download_allowance(PERSON_mode)["allowed"]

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
    now, person, me = datetime.now(timezone.utc), User(PERSON_mode, "A", False), User(1, "dl", True, username="dl_bot")
    for via, stopped in ((me, True), (None, False), (User(2, "other", True, username="other_bot"), False)):
        for chat in (Chat(PERSON_mode, "private"), Chat(-5, "supergroup")):
            message = Message(1, now, chat, from_user=person, text=TIKTOK, via_bot=via)
            assert bool(own.check_update(Update(1, message=message))) is stopped


# ── donations, /cancel, file names and /survey ──


BOTS = ("download", "convert", "sticker", "anon")
LANGS = ("en", "uz", "ru")


# ── donations ────────────────────────────────────────────────────────────────

@pytest.fixture()
def family():
    link = load("download", "family_link")
    link.init_family_schema()
    with connect() as conn:
        for table in ("star_balances", "star_ledger", "star_bonus_lots"):
            conn.execute(f"DELETE FROM {link.FAMILY_SCHEMA}.{table}")
        conn.commit()
    return link


def test_the_first_fifty_stars_give_three_times_and_nothing_bought_expires(family):
    assert family.quote_credit(0, 50) == {"stars": 50, "base": 100, "bonus": 200, "total": 300}
    assert family.quote_credit(40, 20)["total"] == 10 * 6 + 10 * 2 and family.quote_credit(50, 500)["bonus"] == 0
    family.topup(PERSON_mode, 50)
    with connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {family.FAMILY_SCHEMA}.star_bonus_lots").fetchone()[0] == 0
    totals = family.star_totals(PERSON_mode)
    assert (totals["balance"], totals["bonus"], totals["stars_paid"]) == (300, 0, 50) and family.has_paid(PERSON_mode)
    # A gift still runs out, and is spent first.
    soon = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)
    family.grant_bonus_once(PERSON_mode, 40, "a-gift", soon)
    assert family.star_totals(PERSON_mode)["bonus"] == 40
    family.spend_stars(PERSON_mode, 30)
    assert family.star_totals(PERSON_mode)["bonus"] == 10


def _donate(folder, paid, lang="en"):
    features = load(folder, "shared_features")
    said = []

    async def reply(text, reply_markup=None):
        said.append(text)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(features.family_link, "star_totals", lambda user_id: {"stars_paid": paid})
        update = SimpleNamespace(effective_user=SimpleNamespace(id=1), message=SimpleNamespace(reply_text=reply))
        asyncio.run(features.donate_command(update, SimpleNamespace(args=[], user_data={"lang": lang})))
    return said[0]


def test_donate_says_what_was_asked_for_word_for_word():
    assert _donate("download", 0) == (
        "Thanks for considering to help with hosting costs.\n\n"
        "Any donation unlocks* higher resolutions and heavy files permanently.\n\n"
        "Each donated star gets converted to TestCredits. First 50 stars get 3 times the usual value - 6 TestCredits "
        "per star, as a bonus.\n\n"
        "*Heavy files and better resolutions will be available but you might still be prompted to pay with TestCredits")


@pytest.mark.parametrize("folder", BOTS)
def test_donate_and_the_reminder_in_every_bot_and_language(folder):
    i18n, features = load(folder, "i18n"), load(folder, "shared_features")
    for lang in LANGS:
        new, some, all_paid = (_donate(folder, paid, lang) for paid in (0, 15, 50))
        for text in (new, some, all_paid):
            assert "{" not in text and "TestCredits" in text and "*" in text
        assert "50" in new and "35" in some and "50" not in all_paid and "2 TestCredits" in all_paid
        assert "premium" in some.lower() or "премиум" in some.lower()
        nudge = i18n.t(lang, "donation_nudge", download="@dl")
        assert "{" not in nudge and ("/donate" in nudge or "/recharge" in nudge)
        assert ("@dl" in nudge) == (folder != "download")
    assert "permanently" in i18n.t("en", "donation_nudge", download="@dl")
    assert features._download_bot_name().startswith("@") or features._download_bot_name() == "DownloaderBot"


@pytest.mark.parametrize("folder", BOTS)
def test_no_text_calls_them_credit_any_more(folder):
    strings = load(folder, "i18n").STRINGS
    import re
    for lang, word in (("en", r"⚡ ?credit"), ("uz", r"kredit"), ("ru", r"кредит")):
        assert [key for key, text in strings[lang].items() if isinstance(text, str) and re.search(word, text, re.I)] == []


# ── /cancel ──────────────────────────────────────────────────────────────────

def _cancel(bot, work, pending=()):
    """Start `work` as a link's job, /cancel it, and say what was said."""
    said, tasks = [], []
    update, context = update_for(), context_for()
    user = update.effective_user.id

    async def reply(text, reply_markup=None, **_k):
        said.append((text, reply_markup))

    update.effective_message.reply_text, update.effective_message.reply_to_message = reply, None
    context.application = SimpleNamespace(create_task=lambda job, update=None: tasks.append(asyncio.ensure_future(job)))
    context.user_data.update({key: "XTR" for key in pending})
    context.user_data["lang"] = "en"

    async def run():
        bot._spawn_download(context, update, work)
        await asyncio.sleep(0.05)
        assert len(bot._downloads[user]) == 1
        await bot.cancel_command(update, context)
        return await asyncio.gather(*tasks, return_exceptions=True)

    ended = asyncio.run(run())
    assert user not in bot._downloads and user not in bot._user_pending
    return said, ended


def test_cancel_stops_an_ordinary_download_at_once():
    bot = load("download", "bot")
    status, reached = FakeLive(""), []
    status.deleted = False

    async def delete(_bot):
        status.deleted = True

    status.delete = delete

    async def work():
        bot._JOB.get().status = status
        await asyncio.sleep(30)
        reached.append(1)

    said, ended = _cancel(bot, work)
    assert [text for text, _ in said] == ["❌ Cancelled:\n• the download"] and ended == [None]
    assert status.deleted and reached == []


def test_a_question_still_waiting_is_asked_about_and_a_delivered_file_is_not_cancelled():
    bot = load("download", "bot")

    async def slow():
        await asyncio.sleep(30)

    said, _ = _cancel(bot, slow, pending=("donate_custom_currency",))
    assert said[0][0].startswith("❌ Cancelled:") and "donation amount" in said[1][0] and said[1][1] is not None

    async def delivered():
        bot._delivered()
        await asyncio.sleep(0.2)

    said, ended = _cancel(bot, delivered)
    assert said[0][0] == "Nothing to cancel." and ended == [None]


def test_a_shutdown_still_ends_the_job():
    bot = load("download", "bot")

    async def run():
        tasks = []
        context = SimpleNamespace(application=SimpleNamespace(
            create_task=lambda job, update=None: tasks.append(asyncio.ensure_future(job))), bot=None)
        bot._spawn_download(context, update_for(), lambda: asyncio.sleep(30))
        await asyncio.sleep(0.01)
        tasks[0].cancel()
        return await asyncio.gather(*tasks, return_exceptions=True)

    ended, = asyncio.run(run())
    assert isinstance(ended, asyncio.CancelledError)


# ── what a file is called ────────────────────────────────────────────────────

def test_every_file_has_the_bots_name_and_none_of_the_routes(monkeypatch, tmp_path):
    merge = load("download", "merge")
    now = dt.datetime(2026, 12, 25, 17, 8, 31, tzinfo=dt.timezone.utc)
    assert merge.file_name("video", "/w/downloadgram_org_AQM.mp4", now=now) == "TestDownloader_2026-12-25_22-08-31.mp4"
    assert merge.file_name("photo", "/w/x.webp", 3, now=now) == "TestDownloader_2026-12-25_22-08-31_3.webp"
    assert merge.file_name("audio", "/w/x.m4a", title='A "song"/<1>') == "TestDownloader_A song1.m4a"
    assert merge.file_name("photo", None, now=now).endswith(".jpg") and merge.entry_name(2, "a.mp4") == "TestDownloader_02.mp4"

    bot, sent = load("download", "bot"), []
    path = tmp_path / "downloadgram_org_1.jpg"
    path.write_bytes(b"x")
    item = bot.resolvers.MediaItem("photo", path=str(path), filename="downloadgram_org_1.jpg")
    update = update_for()

    async def document(handle, filename=None, **_k):
        sent.append(filename)
        return SimpleNamespace(document=SimpleNamespace(file_id="ID"))

    async def group(media, **_k):
        sent.extend(each.media.filename for each in media)
        return []

    update.effective_message.reply_document, update.effective_message.reply_media_group = document, group

    async def no_caption(*_a):
        return None

    monkeypatch.setattr(bot, "_caption_for", no_caption)
    for items in ([(item, str(path))], [(item, str(path))] * 3):
        asyncio.run(bot._send_media(update, context_for(), items, "en", lossless=True))
    assert len(sent) == 4 and all(name.startswith("TestDownloader_2") and name.endswith(".jpg") for name in sent)
    assert sent[1].endswith("_1.jpg") and sent[3].endswith("_3.jpg")


# ── inline mode: the site for premium users ──────────────────────────────────

def test_the_unadvertised_site_is_there_for_premium_users(inlined, monkeypatch):
    link = f"https://www.{unadvertised()[0]}.com/watch?v=abcdefghijk"
    monkeypatch.setattr(inlined.bot.family_link, "has_paid", lambda user_id: False)
    results, kwargs = _ask(inlined, link)
    assert results == [] and kwargs["button"].text == "Not available in inline mode"
    monkeypatch.setattr(inlined.bot.family_link, "has_paid", lambda user_id: user_id == PERSON_mode)
    results, kwargs = _ask(inlined, link)
    assert kwargs["button"] is None and results[0].id == "fetch"


# ── a link sent again ────────────────────────────────────────────────────────

def test_a_repeated_link_answered_from_what_is_kept_is_not_counted(db, picker):
    bot, _ = picker
    db.init_db()
    with connect() as conn:
        conn.execute(f"DELETE FROM {db.DB_SCHEMA}.download_events")
        conn.commit()

    def used():
        return db.download_allowance(PERSON_mode)["day"]

    db.record_download(PERSON_mode), db.record_download(PERSON_mode)
    asyncio.run(bot._uncount_repeat(PERSON_mode))
    assert used() == 2

    async def repeated():
        bot._REPEAT.set(True)
        await bot._uncount_repeat(PERSON_mode)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bot, "uncount_download", db.uncount_download)
        asyncio.run(repeated())
    assert used() == 1


def test_a_donation_in_another_bot_lifts_the_daily_limit_too(db, monkeypatch):
    bot = load("download", "bot")
    db.init_db()
    monkeypatch.setattr(db, "DOWNLOADS_PER_DAY", 1)
    monkeypatch.setattr(bot, "download_allowance", db.download_allowance)
    monkeypatch.setattr(bot.family_link, "has_paid", lambda user_id: False)
    db.record_download(PERSON_mode + 1)
    assert not bot._allowance_of(PERSON_mode + 1)["allowed"]
    monkeypatch.setattr(bot.family_link, "has_paid", lambda user_id: True)
    allowance = bot._allowance_of(PERSON_mode + 1)
    assert allowance["allowed"] and allowance["donor"] and allowance["day_max"] == 4


# ── the technical survey ─────────────────────────────────────────────────────

@pytest.fixture()
def survey(family, monkeypatch):
    features = load("download", "shared_features")
    link = features.family_link
    for name, value in (("_enabled", True), ("_bot_id", "downloaderbot")):
        monkeypatch.setattr(link, name, value)
    monkeypatch.setattr(features, "_account_day", None)
    monkeypatch.setattr(features, "_accounts", {})
    monkeypatch.setattr(features, "_account_days", [])
    monkeypatch.setattr(features, "is_not_counted", lambda user_id: user_id == 1)
    with connect() as conn:
        conn.execute(f"DELETE FROM {link.FAMILY_SCHEMA}.daily_stats")
        conn.commit()
    features.take_stats()
    return features


def _stored(link):
    with connect() as conn:
        return {(str(day), metric, key): n for day, metric, key, n in conn.execute(
            f"SELECT day, metric, key, n FROM {link.FAMILY_SCHEMA}.daily_stats").fetchall()}


def test_the_most_one_account_uses_is_kept_and_not_whose(survey, monkeypatch):
    days = [dt.date(2026, 12, 25)]
    monkeypatch.setattr(survey, "_utc_today", lambda: days[-1])
    for user, n in ((10, 3), (11, 12), (12, 1), (1, 500)):
        for _ in range(n):
            survey.note_account(user, "downloads")
    survey.note_account(10, "kb_in", 900)
    survey._flush_stats_now()
    stored = _stored(survey.family_link)
    assert {key[1:]: n for key, n in stored.items()} == {("most_by_one", "downloads"): 12, ("most_by_one", "kb_in"): 900}
    # The next day: yesterday's numbers in full, under yesterday.
    days.append(dt.date(2026, 12, 26))
    survey.note_account(10, "downloads", 2)
    survey._flush_stats_now()
    stored = {key: n for key, n in _stored(survey.family_link).items() if key[0] == "2026-12-25"}
    assert stored[("2026-12-25", "most_by_one", "downloads")] == 12
    assert stored[("2026-12-25", "accounts_by_downloads", "<=1")] == 1
    assert stored[("2026-12-25", "accounts_by_downloads", "<=3")] == 1
    assert stored[("2026-12-25", "accounts_by_downloads", "<=19")] == 1


def test_the_operator_reads_it_with_survey(survey):
    manager = load("manager", "bot")
    for metric, key, n in (("kb_in", "private", 3 * 1024), ("kb_in", "group", 1024), ("kb_out", "private", 2048),
                           ("sent_by", "private:fetched", 4), ("took_s", ">180", 1), ("took_s", "<=5", 2),
                           ("memory_mb", "used", 220), ("memory_mb", "cached_files", 30), ("memory_mb", "samples", 2),
                           ("link_site", "tiktok", 4)):
        survey.note_stat(metric, key, n)
    survey.note_account(77, "downloads", 9)
    survey._flush_stats_now()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(manager.family_link, "_enabled", True)
        report, plain = manager._survey_report(7), manager._stats_report(7)
    assert "Traffic: 4.0 MB in, 2.0 MB out" in report and "private: 3.0 MB in (75%), 2.0 MB out (100%)" in report
    assert "Most by one account in a day: 9 downloads" in report and "<=5: 2 · >180: 1" in report
    assert "110 MB used and 15 MB of cached files" in report and "77" not in report
    assert "tiktok" in plain and "took_s" not in plain and "tiktok" not in report


# ── memory given back ────────────────────────────────────────────────────────

def test_cached_files_are_let_go_only_when_there_are_many(monkeypatch, tmp_path):
    resources = load("download", "resources")
    image, volume = tmp_path / "image", tmp_path / "volume"
    volume.mkdir()
    (volume / "big").write_bytes(b"x" * 100_000), (volume / "small").write_bytes(b"x")
    image.write_text("/usr/bin/first\n/no/such/file\n")
    forgotten, cached = [], [4]
    monkeypatch.setattr(resources, "IMAGE_FILES", image)
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    monkeypatch.setattr(resources, "memory_cache_mb", lambda: cached[0])
    forget = resources._forget_files
    monkeypatch.setattr(resources, "_forget_files", lambda paths: (forgotten.append(paths), forget(paths)))
    assert resources.drop_file_cache() == 0 and forgotten == []
    cached[0] = 300
    assert resources.drop_file_cache() == 0 and len(forgotten) == 3
    assert any(path.endswith("resources.py") for path in forgotten[0])
    assert forgotten[1] == [str(volume / "big")] and forgotten[2] == ["/usr/bin/first", "/no/such/file"]
    monkeypatch.setattr(resources, "memory_cache_mb", lambda: None)
    assert resources.drop_file_cache() == 0 and len(forgotten) == 3


def test_telegram_loads_without_the_passport_package():
    import subprocess
    import sys
    done = subprocess.run([sys.executable, "-c", (
        "import sys, main; main.load_telegram_without_passport(); import telegram.ext\n"
        "assert not [name for name in sys.modules if name.startswith('cryptography')]\n"
        "import cryptography.hazmat.primitives.ciphers.aead")], cwd=os.path.dirname(os.path.dirname(__file__)),
        capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# ── an X refusal, a stored copy, /cancel ──

TWEET = "https://x.com/a/status/1234567890"
SPAWN = load("download", "bot")._spawn_download


def _no_free_ones(bot, monkeypatch):
    monkeypatch.setattr(bot.large_files, "FREE_COUNT", 0)
    monkeypatch.setattr(bot, "get_lossless_enabled", lambda _user: False)
    monkeypatch.setattr(bot, "get_large_files_enabled", lambda _user: True)


def _nothing_worked(bot, platform, kind):
    return bot.resolvers.NothingWorked(platform, {"route": bot.resolvers.ProviderFailed("no", kind=kind)})


def _stored_310(bot_db, store, link, size, lossless=False, platform="tiktok"):
    bot_db.sent_files_put(store.post_key(platform, link, lossless), store.encode_items([("video", VIDEO_ID)]), size)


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
    _stored_310(free.db, store, TWEET, 60 * MB, platform="twitter")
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
    _stored_310(free.db, store, TIKTOK + "#bestpaid", 1900 * MB, lossless=True)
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
    _stored_310(free.db, store, TIKTOK, 397 * MB)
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


# ── saved cookies ──

video_copies = load("download", "video")

HEADER = "# Netscape HTTP Cookie File\n"


def cookie_line(name, value):
    return f".example.com\tTRUE\t/\tTRUE\t2000000000\t{name}\t{value}\n"


class FakeYoutubeDL:
    seen = []
    writes = {}

    def __init__(self, opts):
        self.opts = opts
        FakeYoutubeDL.seen.append(opts.get("cookiefile"))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        path = self.opts.get("cookiefile")
        if path:
            with open(path, "w") as out:
                out.write(FakeYoutubeDL.writes.get(threading.current_thread().name, HEADER + cookie_line("SID", "new")))
        return False


class FakeModule:
    YoutubeDL = FakeYoutubeDL


def saved(tmp_path):
    path = tmp_path / "yt_cookies.txt"
    path.write_text(HEADER + cookie_line("SID", "old"))
    path.chmod(0o600)
    return path


def test_each_run_gets_its_own_copy_and_a_refreshed_one_is_saved_back(tmp_path):
    path = saved(tmp_path)
    FakeYoutubeDL.seen.clear()
    with video_copies._ydl(FakeModule, {"cookiefile": str(path)}):
        pass
    assert FakeYoutubeDL.seen[0] != str(path)
    assert "new" in path.read_text() and (path.stat().st_mode & 0o777) == 0o600
    assert not [p for p in tmp_path.iterdir() if p.name != "yt_cookies.txt"]  # nothing staged left behind


def test_a_garbled_write_back_never_replaces_the_saved_cookies(tmp_path):
    path = saved(tmp_path)
    FakeYoutubeDL.writes = {threading.current_thread().name: ""}
    try:
        with video_copies._ydl(FakeModule, {"cookiefile": str(path)}):
            pass
    finally:
        FakeYoutubeDL.writes = {}
    assert "old" in path.read_text()


def test_runs_ending_together_leave_one_whole_file(tmp_path):
    path = saved(tmp_path)
    FakeYoutubeDL.writes = {f"run{i}": HEADER + cookie_line("SID", f"v{i}") * 200 for i in range(8)}
    barrier = threading.Barrier(8)

    def one():
        with video_copies._ydl(FakeModule, {"cookiefile": str(path)}):
            barrier.wait()

    threads = [threading.Thread(target=one, name=f"run{i}") for i in range(8)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        FakeYoutubeDL.writes = {}
    text = path.read_text()
    assert text in {HEADER + cookie_line("SID", f"v{i}") * 200 for i in range(8)}


def test_without_cookies_yt_dlp_is_given_none(tmp_path):
    FakeYoutubeDL.seen.clear()
    with video_copies._ydl(FakeModule, {}):
        pass
    assert FakeYoutubeDL.seen == [None]


def test_a_refusal_with_cookies_in_use_tells_the_operator_once(tmp_path, monkeypatch):
    site = unadvertised()[0]
    sf = load("download", "shared_features")
    events = []
    sf.set_event_hook(lambda level, kind, msg, details=None, keep=False: events.append((level, kind, msg)))
    monkeypatch.setitem(video_copies.SITE_COOKIEFILES, site, str(saved(tmp_path)))
    monkeypatch.setattr(video_copies, "_cookie_alerted_at", {})
    try:
        for _ in range(3):
            assert isinstance(video_copies._blocked(Exception("Sign in to confirm you're not a bot"), site),
                              video_copies.BlockedBySource)
    finally:
        sf.set_event_hook(None)
    assert [(level, kind) for level, kind, _ in events] == [("warning", "cookies")]
    assert site not in events[0][2]  # the site is not named, even to the operator


def test_a_refusal_without_cookies_is_not_about_cookies(monkeypatch):
    site = unadvertised()[0]
    sf = load("download", "shared_features")
    events = []
    sf.set_event_hook(lambda *args, **kwargs: events.append(args))
    monkeypatch.setitem(video_copies.SITE_COOKIEFILES, site, None)
    monkeypatch.setattr(video_copies, "_cookie_alerted_at", {})
    monkeypatch.delenv("DBOT_YT_COOKIES", raising=False)
    monkeypatch.delenv("DBOT_COOKIES", raising=False)
    monkeypatch.setattr(video_copies, "COOKIEFILE", None)
    try:
        video_copies._blocked(Exception("Sign in to confirm you're not a bot"), site)
    finally:
        sf.set_event_hook(None)
    assert events == []


# ── a link read afresh ──

SITE_read, SHORT_read, MEDIA_read = unadvertised()

LINK_read = f"https://www.{SITE_read}.com/watch?v=abcdefghijk"
FORMATS = {"duration": 600, "formats": [
    {"format_id": "134", "vcodec": "avc1.4d401e", "acodec": "none", "height": 360, "filesize": 3 * MB},
    {"format_id": "136", "vcodec": "avc1.4d401f", "acodec": "none", "height": 720, "filesize": 30 * MB},
    {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 129, "filesize": 2 * MB},
]}


class _FakeYDL:
    log = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        self.log.append(("extract", download, self.opts.get("format")))
        return dict(FORMATS, webpage_url=url)

    def process_ie_result(self, info, download=False):
        self.log.append(("process", download, self.opts.get("format")))
        return info

    def prepare_filename(self, info):
        return self.opts["outtmpl"].replace("%(ext)s", "mp4")


@pytest.mark.parametrize("url,second", [(LINK_read, ("extract", True, "136+140")),
                                        ("https://www.instagram.com/reel/abc/", ("process", True, "136+140"))])
def test_the_fetch_reads_that_site_afresh_and_others_as_before(tmp_path, url, second):
    video = load(DOWNLOAD, "video")
    _FakeYDL.log = []
    out = str(tmp_path / "x.%(ext)s")
    (tmp_path / "x.mp4").write_bytes(b"0")
    video._download(mock.Mock(YoutubeDL=_FakeYDL), url, 48, out, None, None, 720, True)
    assert _FakeYDL.log == [("extract", False, video._format_selector(48)), second]


def test_a_pick_from_the_picker_is_fetched_from_a_fresh_read(tmp_path):
    video = load(DOWNLOAD, "video")
    video._remember_read(LINK_read, dict(FORMATS))
    _FakeYDL.log = []
    out = str(tmp_path / "y.%(ext)s")
    (tmp_path / "y.mp4").write_bytes(b"0")
    video._download(mock.Mock(YoutubeDL=_FakeYDL), LINK_read, 48, out, None, None, 720, True)
    assert _FakeYDL.log == [("extract", True, "136+140")]


@pytest.mark.parametrize("url,site", [
    ("https://www.instagram.com/reel/abc/", "instagram"),
    ("https://scontent-fra5-1.cdninstagram.com/v/t51.jpg", "instagram"),
    ("https://www.tiktok.com/@a/video/1", "tiktok"),
    ("https://v16-webapp.tiktokcdn.com/x/video.mp4", "tiktok"),
    ("https://www.reddit.com/r/instagram/comments/abc/x/", "reddit"),
    ("https://v.redd.it/abc123", "reddit"),
    ("https://x.com/a/status/1", "twitter"),
    ("https://mobile.twitter.com/a/status/1", "twitter"),
    ("https://example.org/?next=https://twitter.com/a", "other"),
    ("https://evil.example/x.com/a", "other"),
    ("https://pin.it/abc", "pinterest"),
    ("https://br.pinterest.com/pin/1/", "pinterest"),
    ("not a link", "other"),
])
def test_a_link_s_site_is_read_from_its_host(url, site):
    assert load(DOWNLOAD, "video")._site_of(url) == site


def test_the_unadvertised_site_and_its_short_links_keep_their_site():
    video = load(DOWNLOAD, "video")
    assert video._site_of(f"https://www.{SITE_read}.com/watch?v=abcdefghijk") == SITE_read
    assert video._site_of(f"https://{SHORT_read}/abcdefghijk") == SITE_read
    assert video._site_of(f"https://www.reddit.com/r/{SITE_read}/comments/x/") == "reddit"


# ── the relays ──

SITE_relays, SHORT_relays, MEDIA_relays = unadvertised()

resolvers_relays = load("download", "resolvers")
platforms = load("download", "platforms")
net = load("download", "net")

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096
WATCH = f"https://www.{SITE_relays}.com/watch?v=jNQXAC9IVRw"


@pytest.fixture
def work_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(resolvers_relays, "_WORK_DIR", str(tmp_path))
    monkeypatch.setattr(resolvers_relays, "_cobalt_last_good", None)
    monkeypatch.setattr(resolvers_relays, "_invidious_last_good", None)
    return tmp_path


@pytest.mark.usefixtures("work_dir")
@pytest.mark.parametrize("pasted", [
    f"https://www.{SITE_relays}.com/watch?v=jNQXAC9IVRw",
    f"https://{SHORT_relays}/jNQXAC9IVRw?si=AbCdEf123",
    f"https://www.{SITE_relays}.com/watch?app=desktop&v=jNQXAC9IVRw",
    f"https://{SITE_relays}.com/watch?list=PLx&v=jNQXAC9IVRw&index=2",
    f"https://m.{SITE_relays}.com/watch?v=jNQXAC9IVRw&t=5s",
    f"https://music.{SITE_relays}.com/watch?v=jNQXAC9IVRw&list=RDAMVM",
    f"https://www.{SITE_relays}.com/shorts/jNQXAC9IVRw?feature=share",
    f"https://www.{SITE_relays}.com/live/jNQXAC9IVRw",
    f"https://www.{SITE_relays}.com/embed/jNQXAC9IVRw?start=3",
    f"look: https://{SHORT_relays}/jNQXAC9IVRw.",
])
def test_every_pasted_shape_is_one_link(pasted):
    assert platforms.detect_platform(pasted) == (SITE_relays, WATCH)


@pytest.mark.usefixtures("work_dir")
@pytest.mark.parametrize("pasted", [
    f"https://www.{SITE_relays}.com/@somebody", f"https://www.{SITE_relays}.com/playlist?list=PLx",
    f"https://www.{SITE_relays}.com/watch?list=PLx", f"https://www.{SITE_relays}.com/results?search_query=v=1",
])
def test_what_is_not_one_video_is_not_taken(pasted):
    assert platforms.detect_platform(pasted) is None


def _cobalt(monkeypatch, tunnels, hosts=("https://one.example", "https://two.example")):
    """Two instances that both answer with a tunnel; `tunnels` says what each tunnel sends: bytes, or an exception."""
    calls = {"asked": [], "fetched": []}
    monkeypatch.setattr(resolvers_relays, "COBALT_INSTANCES", list(hosts))

    async def one(host, url, platform, key, quality=None):
        calls["asked"].append((host, quality))
        return resolvers_relays.Resolved(platform, "cobalt", [resolvers_relays.MediaItem(
            "video", url=f"{host}/tunnel?q={quality}", filename=f"{SITE_relays}.mp4")])

    async def stream_to_file(url, path, limit=0, headers=None):
        calls["fetched"].append(url)
        sent = tunnels(url)
        if isinstance(sent, BaseException):
            raise sent
        with open(path, "wb") as out:
            out.write(sent)
        return len(sent)

    monkeypatch.setattr(resolvers_relays, "_cobalt_one", one)
    monkeypatch.setattr(resolvers_relays.net, "stream_to_file", stream_to_file)
    return calls


@pytest.mark.usefixtures("work_dir")
def test_an_instance_whose_tunnel_sends_nothing_is_passed_over(monkeypatch, work_dir):
    calls = _cobalt(monkeypatch, lambda url: b"" if "one.example" in url else MP4)
    found = asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert [host for host, _ in calls["asked"]] == ["https://one.example", "https://two.example"]
    assert found.items[0].path and open(found.items[0].path, "rb").read() == MP4
    assert os.listdir(work_dir) == [os.path.basename(found.items[0].path)]     # the empty file is gone
    assert resolvers_relays._cobalt_last_good == "https://two.example"


@pytest.mark.usefixtures("work_dir")
def test_a_page_in_place_of_a_video_is_not_a_video(monkeypatch, work_dir):
    _cobalt(monkeypatch, lambda url: b"<html>" + b"x" * 5000)
    with pytest.raises(resolvers_relays.ProviderFailed) as failed:
        asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert failed.value.kind == "blocked" and os.listdir(work_dir) == []


@pytest.mark.usefixtures("work_dir")
def test_a_file_over_the_ceiling_is_asked_for_smaller(monkeypatch, work_dir):
    calls = _cobalt(monkeypatch, lambda url: net.TooLarge("too big") if "q=1080" in url else MP4)
    found = asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert calls["asked"] == [("https://one.example", "1080"), ("https://one.example", "720")]
    assert found.items[0].path


@pytest.mark.usefixtures("work_dir")
def test_over_the_ceiling_at_every_height_is_too_big_and_ends_the_route(monkeypatch, work_dir):
    calls = _cobalt(monkeypatch, lambda url: net.TooLarge("too big"))
    with pytest.raises(resolvers_relays.ProviderFailed) as failed:
        asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert failed.value.kind == "too_big"
    assert [quality for _, quality in calls["asked"]] == ["1080", "720", "480", "360"]     # one instance only
    assert os.listdir(work_dir) == []


@pytest.mark.usefixtures("work_dir")
def test_a_size_no_lower_height_could_fit_ends_the_route_at_once(monkeypatch, work_dir):
    limit = resolvers_relays._limit_bytes()
    calls = _cobalt(monkeypatch, lambda url: net.TooLarge("too big", size=limit * 20))
    with pytest.raises(resolvers_relays.ProviderFailed) as failed:
        asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert failed.value.kind == "too_big"
    assert [quality for _, quality in calls["asked"]] == ["1080"]


@pytest.mark.usefixtures("work_dir")
def test_only_the_heights_that_could_fit_are_asked_for(monkeypatch, work_dir):
    limit = resolvers_relays._limit_bytes()
    calls = _cobalt(monkeypatch, lambda url: net.TooLarge("too big", size=limit * 3) if "q=1080" in url else MP4)
    found = asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert [quality for _, quality in calls["asked"]] == ["1080", "480"]      # 720 would be 1.33x the ceiling
    assert found.items[0].path


def _status(code, headers=None):
    request = httpx.Request("GET", "https://one.example/tunnel")
    return httpx.HTTPStatusError(str(code), request=request,
                                 response=httpx.Response(code, headers=headers or {}, request=request))


@pytest.fixture
def waited(monkeypatch):
    seconds = []

    async def sleep(delay, *args, **kwargs):
        seconds.append(delay)

    monkeypatch.setattr(resolvers_relays.asyncio, "sleep", sleep)
    return seconds


@pytest.mark.usefixtures("work_dir")
def test_a_tunnel_that_answers_429_is_asked_once_more_after_its_wait(monkeypatch, work_dir, waited):
    answers = [_status(429, {"Retry-After": "3"}), MP4]
    calls = _cobalt(monkeypatch, lambda url: answers.pop(0), hosts=("https://one.example",))
    found = asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert waited == [3.0] and len(calls["fetched"]) == 2
    assert open(found.items[0].path, "rb").read() == MP4


@pytest.mark.usefixtures("work_dir")
def test_a_second_429_or_a_long_wait_passes_the_instance_over(monkeypatch, work_dir, waited):
    calls = _cobalt(monkeypatch, lambda url: _status(429) if "one.example" in url else MP4)
    asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert waited == [resolvers_relays.COBALT_RETRY_AFTER_DEFAULT_S]
    assert sum("one.example" in url for url in calls["fetched"]) == 2
    assert resolvers_relays._cobalt_last_good == "https://two.example"

    waited.clear()
    monkeypatch.setattr(resolvers_relays, "_cobalt_last_good", None)
    _cobalt(monkeypatch, lambda url: _status(429, {"Retry-After": "600"}) if "one.example" in url else MP4)
    asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert waited == [] and resolvers_relays._cobalt_last_good == "https://two.example"


@pytest.mark.usefixtures("work_dir")
def test_another_status_is_not_waited_for(monkeypatch, work_dir, waited):
    _cobalt(monkeypatch, lambda url: _status(403) if "one.example" in url else MP4)
    asyncio.run(resolvers_relays._cobalt_provider(SITE_relays)(WATCH))
    assert waited == [] and resolvers_relays._cobalt_last_good == "https://two.example"


@pytest.mark.usefixtures("work_dir")
def test_one_exact_height_is_not_walked_down(monkeypatch):
    token = resolvers_relays._HEIGHT.set((1080, True))
    try:
        assert resolvers_relays._cobalt_qualities() == ["1080"]
    finally:
        resolvers_relays._HEIGHT.reset(token)
    assert resolvers_relays._cobalt_qualities() == ["1080", "720", "480", "360"]
    free = resolvers_relays._FREE.set(True)
    try:
        assert resolvers_relays._cobalt_qualities() == ["720", "480", "360"]
    finally:
        resolvers_relays._FREE.reset(free)


@pytest.mark.usefixtures("work_dir")
def test_asking_whether_a_post_is_there_fetches_no_file(monkeypatch, work_dir):
    calls = _cobalt(monkeypatch, lambda url: MP4)
    monkeypatch.setattr(resolvers_relays, "PROVIDERS", {SITE_relays: [(f"cobalt:{SITE_relays}", resolvers_relays._cobalt_provider(SITE_relays))]})
    assert asyncio.run(resolvers_relays.lookup(SITE_relays, WATCH)) == "present"
    assert calls["fetched"] == [] and os.listdir(work_dir) == []
    assert resolvers_relays._LOOKUP.get() is False


@pytest.mark.usefixtures("work_dir")
def test_a_route_check_asks_and_reads_the_first_bytes_only(monkeypatch, work_dir):
    calls = _cobalt(monkeypatch, lambda url: MP4)
    fn = resolvers_relays._cobalt_provider(SITE_relays)
    row = asyncio.run(resolvers_relays.probe_route(f"cobalt:{SITE_relays}", fn, WATCH, timeout=5))
    assert row["ok"] and calls["fetched"] == [] and os.listdir(work_dir) == []
    assert resolvers_relays._LOOKUP.get() is False

    def handler(request):
        return httpx.Response(200, content=b"" if "one.example" in str(request.url) else MP4)

    async def checked():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monkeypatch.setattr(net, "client", lambda: client)
            return await resolvers_relays.probe_route(f"cobalt:{SITE_relays}", fn, WATCH, fetch=True, timeout=5)

    # The instance asked first answers, and its tunnel sends nothing: the check says so.
    assert asyncio.run(checked())["fetched"] == "fetch failed: it sent nothing"
    monkeypatch.setattr(resolvers_relays, "COBALT_INSTANCES", ["https://two.example"])
    assert asyncio.run(checked())["fetched"].startswith(f"{len(MP4):,} bytes")


@pytest.mark.usefixtures("work_dir")
def test_a_fetch_that_is_cancelled_leaves_no_file(monkeypatch, work_dir):
    async def stream_to_file(url, path, limit=0, headers=None):
        with open(path, "wb") as out:
            out.write(MP4)
        await asyncio.sleep(30)

    monkeypatch.setattr(resolvers_relays.net, "stream_to_file", stream_to_file)

    async def scenario():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(resolvers_relays._take("https://one.example/tunnel", "mp4", 10 ** 6), timeout=0.05)

    asyncio.run(scenario())
    assert os.listdir(work_dir) == []


@pytest.mark.usefixtures("work_dir")
def test_the_routes_that_fetch_get_time_for_it():
    assert resolvers_relays._timeout_for(f"cobalt:{SITE_relays}") == resolvers_relays.COBALT_TIMEOUT_S
    assert resolvers_relays._timeout_for(f"invidious:{SITE_relays}") == resolvers_relays.INVIDIOUS_TIMEOUT_S
    assert resolvers_relays._timeout_for("tikwm") == resolvers_relays.PROVIDER_TIMEOUT_S
    token = resolvers_relays._LOOKUP.set(True)
    try:
        assert resolvers_relays._timeout_for(f"cobalt:{SITE_relays}") == resolvers_relays.PROVIDER_TIMEOUT_S
    finally:
        resolvers_relays._LOOKUP.reset(token)
    assert [name for name, _ in resolvers_relays.PROVIDERS[SITE_relays]] == \
        [f"ytdlp:{SITE_relays}", f"cobalt:{SITE_relays}", f"invidious:{SITE_relays}"]


@pytest.mark.usefixtures("work_dir")
def test_a_guessed_length_well_past_the_ceiling_is_refused_unread(monkeypatch, tmp_path):
    read = []

    def handler(request):
        async def body():
            read.append(1)
            yield MP4

        guessed = request.url.params["guess"]
        return httpx.Response(200, headers={"Estimated-Content-Length": guessed}, content=body())

    async def fetch(guess):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monkeypatch.setattr(net, "client", lambda: client)
            return await net.stream_to_file(f"https://one.example/tunnel?guess={guess}",
                                            str(tmp_path / "out.mp4"), limit=10_000)

    with pytest.raises(net.TooLarge):
        asyncio.run(fetch(50_000))
    assert read == []
    assert asyncio.run(fetch(11_000)) == len(MP4)        # a guess a little over is only a guess


def _fmt_relays(itag, kind, clen, size=None, bitrate=0, tags=None, host="https://inv.example"):
    url = f"{host}/videoplayback?itag={itag}&host=rr1---sn.{MEDIA_relays}"
    if tags:
        url += f"&xtags={tags}"
    fmt = {"itag": str(itag), "type": kind, "clen": str(clen), "bitrate": str(bitrate), "url": url}
    if size:
        fmt["size"] = size
    return fmt


AVC, AAC = 'video/mp4; codecs="avc1.4D401F"', 'audio/mp4; codecs="mp4a.40.2"'
FORMATS_relays = [
    _fmt_relays(160, AVC, 2_000_000, "256x144"), _fmt_relays(134, AVC, 8_000_000, "640x360"),
    _fmt_relays(136, AVC, 26_000_000, "1280x720"), _fmt_relays(137, AVC, 80_000_000, "1920x1080"),
    _fmt_relays(248, 'video/webm; codecs="vp9"', 20_000_000, "1920x1080"),
    _fmt_relays(399, 'video/mp4; codecs="av01.0.08M.08"', 15_000_000, "1920x1080"),
    _fmt_relays(139, 'audio/mp4; codecs="mp4a.40.5"', 1_300_000, bitrate=50_000, tags="acont%3Doriginal%3Alang%3Den"),
    _fmt_relays(140, AAC, 3_400_000, bitrate=130_000, tags="acont%3Ddubbed-auto%3Alang%3Dde"),
    _fmt_relays(140, AAC, 3_449_447, bitrate=130_000, tags="acont%3Doriginal%3Alang%3Den"),
    _fmt_relays(251, 'audio/webm; codecs="opus"', 3_000_000, bitrate=140_000),
]


@pytest.mark.usefixtures("work_dir")
def test_the_tallest_h264_that_fits_with_the_videos_own_sound():
    picture, sound = resolvers_relays._invidious_pick(FORMATS_relays, 48 * MB)
    assert picture["itag"] == "136" and sound["clen"] == "3449447"
    picture, _ = resolvers_relays._invidious_pick(FORMATS_relays, 2000 * MB)
    assert picture["itag"] == "137"
    picture, _ = resolvers_relays._invidious_pick(FORMATS_relays, 2000 * MB, max_height=720)
    assert picture["itag"] == "136"
    picture, _ = resolvers_relays._invidious_pick(FORMATS_relays, 12 * MB)
    assert picture["itag"] == "134"
    picture, _ = resolvers_relays._invidious_pick(FORMATS_relays, 2000 * MB, height=360, exact=True)
    assert picture["itag"] == "134"
    picture, _ = resolvers_relays._invidious_pick(FORMATS_relays, 2000 * MB, height=480)       # a cap: the best under it
    assert picture["itag"] == "134"


@pytest.mark.usefixtures("work_dir")
def test_nothing_that_fits_is_too_big_and_nothing_usable_is_an_error():
    with pytest.raises(resolvers_relays.ProviderFailed) as failed:
        resolvers_relays._invidious_pick(FORMATS_relays, 4 * MB)
    assert failed.value.kind == "too_big"
    for formats in ([], [f for f in FORMATS_relays if "audio/mp4" not in f["type"]],
                    [f for f in FORMATS_relays if "avc1" not in f["type"]]):
        with pytest.raises(resolvers_relays.ProviderFailed) as failed:
            resolvers_relays._invidious_pick(formats, 48 * MB)
        assert failed.value.kind == "error"
    with pytest.raises(resolvers_relays.ProviderFailed) as failed:
        resolvers_relays._invidious_pick(FORMATS_relays, 48 * MB, height=480, exact=True)
    assert failed.value.kind == "error"


@pytest.mark.usefixtures("work_dir")
def test_a_tall_video_is_measured_by_its_height():
    assert resolvers_relays._invidious_height({"size": "720x1280", "resolution": "1280p", "qualityLabel": "720p"}) == 1280
    assert resolvers_relays._invidious_height({"resolution": "360p"}) == 360
    assert resolvers_relays._invidious_height({}) == 0


@pytest.mark.usefixtures("work_dir")
def test_only_open_https_instances_are_taken_from_the_directory():
    listed = [
        ["a.example", {"type": "https", "api": True, "uri": "https://a.example/"}],
        ["b.example", {"type": "https", "api": False, "uri": "https://b.example"}],
        ["c.onion", {"type": "onion", "api": True, "uri": "http://c.onion"}],
        ["d.example", {"type": "https", "api": True, "uri": "https://d.example/path"}],
        ["e.example", {"type": "https", "api": None, "uri": "https://e.example"}],
        ["f.example", {"type": "https", "api": True, "uri": "https://f.example:8443"}],
        "nonsense", ["g.example"],
    ]
    assert resolvers_relays._invidious_from_directory(listed) == ["https://a.example", "https://f.example:8443"]
    assert resolvers_relays._invidious_from_directory({"not": "a list"}) == []
    many = [[f"h{n}", {"type": "https", "api": True, "uri": f"https://h{n}.example"}] for n in range(20)]
    assert len(resolvers_relays._invidious_from_directory(many)) == resolvers_relays.INVIDIOUS_DIRECTORY_MAX


@pytest.mark.usefixtures("work_dir")
def test_a_file_is_only_ever_asked_of_the_instance_itself():
    local = resolvers_relays._invidious_local
    assert local("https://inv.example", f"https://inv.example/videoplayback?itag=18&host=rr1.{MEDIA_relays}") \
        == f"https://inv.example/videoplayback?itag=18&host=rr1.{MEDIA_relays}"
    assert local("https://inv.example", f"https://rr1---sn.{MEDIA_relays}/videoplayback?itag=18&x=1") \
        == f"https://inv.example/videoplayback?itag=18&x=1&host=rr1---sn.{MEDIA_relays}"
    assert local("https://inv.example", "https://169.254.169.254/videoplayback?itag=18") \
        == "https://inv.example/videoplayback?itag=18"
    for odd in ("https://inv.example/latest/meta-data?x=1", "https://inv.example/videoplayback", "file:///etc/passwd"):
        with pytest.raises(resolvers_relays.ProviderFailed):
            local("https://inv.example", odd)


class _Answer:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPError(f"HTTP {self.status_code}")


def _invidious(monkeypatch, answers, files=None, hosts=("https://inv.example",)):
    """Instances whose API answers `answers[host]` and whose files are `files(url)`."""
    calls = {"asked": [], "fetched": [], "joined": 0}
    monkeypatch.setattr(resolvers_relays, "INVIDIOUS_INSTANCES", list(hosts))
    monkeypatch.setattr(resolvers_relays, "INVIDIOUS_DIRECTORY", "")

    async def get(url, **kwargs):
        calls["asked"].append(url)
        return answers[url.split("/api/")[0]]

    async def stream_to_file(url, path, limit=0, headers=None):
        calls["fetched"].append(url)
        sent = files(url) if files else None
        if isinstance(sent, BaseException):
            raise sent
        size = 26_000_000 if "itag=136" in url else 3_449_447 if "itag=140" in url else 8_000_000
        with open(path, "wb") as out:
            out.write(MP4 if sent is None else sent)
            if sent is None:
                out.truncate(size)
        return size

    async def mux(picture, sound, out):
        calls["joined"] += 1
        with open(out, "wb") as handle:
            handle.write(MP4)

    monkeypatch.setattr(resolvers_relays, "_get", get)
    monkeypatch.setattr(resolvers_relays.net, "stream_to_file", stream_to_file)
    monkeypatch.setattr(resolvers_relays, "_mux", mux)
    return calls


def _video(**changes):
    return _Answer(200, {"lengthSeconds": 213, "liveNow": False, "adaptiveFormats": FORMATS_relays, **changes})


@pytest.mark.usefixtures("work_dir")
def test_picture_and_sound_are_fetched_from_the_instance_and_joined(monkeypatch, work_dir):
    calls = _invidious(monkeypatch, {"https://inv.example": _video()})
    found = asyncio.run(resolvers_relays._invidious_provider(SITE_relays)(WATCH))
    assert calls["asked"] == ["https://inv.example/api/v1/videos/jNQXAC9IVRw"]
    assert sorted(calls["fetched"]) == sorted([
        f"https://inv.example/videoplayback?itag=136&host=rr1---sn.{MEDIA_relays}",
        f"https://inv.example/videoplayback?itag=140&host=rr1---sn.{MEDIA_relays}&xtags=acont%3Doriginal%3Alang%3Den"])
    assert calls["joined"] == 1 and found.provider == "invidious"
    assert os.listdir(work_dir) == [os.path.basename(found.items[0].path)]     # the two parts are gone


@pytest.mark.usefixtures("work_dir")
def test_the_next_instance_is_asked_when_one_is_blocked_or_cuts_the_file_short(monkeypatch, work_dir):
    calls = _invidious(
        monkeypatch,
        {"https://a.example": _Answer(403, ValueError("not json")),
         "https://b.example": _video(), "https://c.example": _video()},
        files=lambda url: MP4 if "b.example" in url else None,           # b sends 4 KB of a 26 MB file
        hosts=("https://a.example", "https://b.example", "https://c.example"))
    found = asyncio.run(resolvers_relays._invidious_provider(SITE_relays)(WATCH))
    assert [url.split("/api/")[0] for url in calls["asked"]] == \
        ["https://a.example", "https://b.example", "https://c.example"]
    assert found.items[0].path and resolvers_relays._invidious_last_good == "https://c.example"
    assert len(os.listdir(work_dir)) == 1


@pytest.mark.usefixtures("work_dir")
def test_what_an_instance_says_about_a_video(monkeypatch, work_dir):
    for answer, kind in ((_Answer(404, {"error": "Video unavailable"}), "missing"),
                         (_Answer(200, {"error": "Sign in to confirm you're not a bot"}), "blocked"),
                         (_Answer(429, {"error": "Too many requests"}), "blocked"),
                         (_Answer(500, {"error": "Something broke"}), "error"),
                         (_video(liveNow=True), "missing"),
                         (_video(lengthSeconds=10 ** 6), "too_big"),
                         (_video(adaptiveFormats=[]), "error")):
        calls = _invidious(monkeypatch, {"https://inv.example": answer})
        with pytest.raises(resolvers_relays.ProviderFailed) as failed:
            asyncio.run(resolvers_relays._invidious_provider(SITE_relays)(WATCH))
        assert failed.value.kind == kind, (answer._data, failed.value)
        assert calls["fetched"] == [] and os.listdir(work_dir) == []


@pytest.mark.usefixtures("work_dir")
def test_one_failed_part_stops_the_other_and_leaves_nothing(monkeypatch, work_dir):
    _invidious(monkeypatch, {"https://inv.example": _video()},
               files=lambda url: httpx.ReadError("cut") if "itag=140" in url else None)
    with pytest.raises(resolvers_relays.ProviderFailed):
        asyncio.run(resolvers_relays._invidious_provider(SITE_relays)(WATCH))
    assert os.listdir(work_dir) == []


@pytest.mark.usefixtures("work_dir")
def test_lookup_asks_the_instance_and_fetches_nothing(monkeypatch, work_dir):
    calls = _invidious(monkeypatch, {"https://inv.example": _video()})
    monkeypatch.setattr(resolvers_relays, "PROVIDERS",
                        {SITE_relays: [(f"invidious:{SITE_relays}", resolvers_relays._invidious_provider(SITE_relays))]})
    assert asyncio.run(resolvers_relays.lookup(SITE_relays, WATCH)) == "present"
    assert calls["fetched"] == [] and calls["joined"] == 0


@pytest.mark.usefixtures("work_dir")
def test_the_directory_adds_instances_behind_the_configured_ones(monkeypatch):
    monkeypatch.setattr(resolvers_relays, "INVIDIOUS_INSTANCES", ["https://mine.example"])
    monkeypatch.setattr(resolvers_relays, "INVIDIOUS_DIRECTORY", "https://directory.example/instances.json")
    monkeypatch.setattr(resolvers_relays, "_invidious_listed", [])
    monkeypatch.setattr(resolvers_relays, "_invidious_listed_next", 0.0)
    asked = []

    async def get(url, **kwargs):
        asked.append(url)
        if len(asked) > 1:
            raise httpx.ConnectError("down")
        return _Answer(200, [["a", {"type": "https", "api": True, "uri": "https://a.example"}],
                             ["m", {"type": "https", "api": True, "uri": "https://mine.example"}]])

    monkeypatch.setattr(resolvers_relays, "_get", get)
    assert asyncio.run(resolvers_relays._invidious_hosts()) == ["https://mine.example", "https://a.example"]
    assert asyncio.run(resolvers_relays._invidious_hosts()) == ["https://mine.example", "https://a.example"]
    assert len(asked) == 1                                   # not read again for hours
    monkeypatch.setattr(resolvers_relays, "_invidious_listed_next", 0.0)
    assert asyncio.run(resolvers_relays._invidious_hosts()) == ["https://mine.example", "https://a.example"]
    assert len(asked) == 2                                   # unreadable: the list from last time stays


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


@pytest.mark.usefixtures("work_dir")
@needs_ffmpeg
def test_ffmpeg_joins_a_picture_and_a_sound_into_one_mp4(tmp_path):
    picture, sound, out = (str(tmp_path / name) for name in ("p.mp4", "s.m4a", "out.mp4"))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=1",
                    "-c:v", "mpeg4", "-an", picture], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:a", "aac", "-vn", sound], check=True)
    asyncio.run(resolvers_relays._mux(picture, sound, out))
    assert resolvers_relays._looks_like_video(out)
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", out],
                             capture_output=True, text=True, check=True).stdout.split()
    assert sorted(streams) == ["audio", "video"]


@pytest.mark.usefixtures("work_dir")
@needs_ffmpeg
def test_a_playlist_sent_as_a_video_makes_ffmpeg_open_nothing(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("the data key\n")
    playlist = tmp_path / "p.mp4"
    playlist.write_text(f"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:1.0,\nfile://{secret}\n#EXT-X-ENDLIST\n")
    sound = str(tmp_path / "s.m4a")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:a", "aac", "-vn", sound], check=True)
    assert not resolvers_relays._looks_like_video(str(playlist))        # refused before ffmpeg is started...
    with pytest.raises(resolvers_relays.ProviderFailed):                # ...and by ffmpeg itself, told it is MP4
        asyncio.run(resolvers_relays._mux(str(playlist), sound, str(tmp_path / "out.mp4")))
