"""DownloaderBot's "Best available" (3.0.0): the highest resolution up to 2160p, then frame rate, then bitrate,
any codec, the best sound with no cap, always sent as a file; the groups' old "Best" is now "Auto"; and a
Details button that reads the delivered file."""
import asyncio
import contextlib
import shutil
import subprocess

import pytest

from conftest import load
from test_quality_picker import (LINK, MB, REAL, SHORT, SITE, FakeLive, _fmt, context_for, found_card, offered,
                                 picker, update_for)

assert picker and FakeLive

DOWNLOADER = "downloader_bot"


@pytest.fixture()
def video():
    return load(DOWNLOADER, "video")


@pytest.fixture()
def resolvers():
    return load(DOWNLOADER, "resolvers")


def test_best_takes_the_tallest_picture_and_the_richest_sound(video):
    chosen, size, picture = video.best_of(SHORT, 200 * MB)
    assert chosen == "401+251" and size == 91 * MB and video.quality_of(picture) == 2160


def test_best_steps_down_only_to_fit_the_budget(video):
    chosen, size, picture = video.best_of(SHORT, 48 * MB)
    assert video.quality_of(picture) == 1080 and size <= 48 * MB * video.SIZE_MARGIN
    assert video.best_of({"duration": 10, "formats": [_fmt("1", 720, 1280, size=90 * MB,
                                                           acodec="mp4a")]}, 48 * MB) is None


def test_best_prefers_frame_rate_then_bitrate_and_standard_range(video):
    info = {"duration": 60, "formats": [
        _fmt("a", 1440, 2560, vcodec="vp9", size=40 * MB, fps=30, tbr=9000),
        _fmt("b", 1440, 2560, vcodec="vp9", size=60 * MB, fps=60, tbr=8000, dynamic_range="HDR10"),
        _fmt("c", 1440, 2560, vcodec="vp9", size=50 * MB, fps=60, tbr=7000, dynamic_range="SDR"),
        _fmt("s", vcodec="none", acodec="opus", size=MB, abr=160),
    ]}
    assert video.best_of(info, 500 * MB)[0] == "c+s"


def test_best_never_goes_over_its_height_trusts_a_stated_size_and_skips_compressed_or_dubbed_sound(video, monkeypatch):
    monkeypatch.setattr(video, "BEST_MAX_HEIGHT", 1440)
    assert video.quality_of(video.best_of(SHORT, 500 * MB)[2]) == 1080
    chosen, _, _ = video.best_of(REAL, 500 * MB)
    assert chosen == "137+140-20"


def test_the_choice_says_whether_it_is_free(video):
    assert video.best_choice(SHORT, 48 * MB, 0)[0] == 1080
    quality, fps, size, free = video.best_choice(SHORT, 48 * MB, 2000 * MB)
    assert (quality, size, free) == (2160, 91 * MB, False)
    assert video.choices_of(SHORT, 48 * MB, 2000 * MB)["best"] == (quality, fps, size, free)


def test_the_marks_travel_and_come_off(picker):
    bot, _ = picker
    assert bot._split_best(LINK + "#best") == (LINK, True, False)
    assert bot._split_best(LINK + "#bestpaid") == (LINK, True, True)
    assert bot._split_choice(LINK + "#bestpaid") == (LINK, None, False, False)
    assert bot._with_group_quality(LINK, "best") == LINK + "#best"
    assert bot._with_group_quality(LINK, 0) == LINK
    assert bot._with_group_quality(LINK, 480) == LINK + "#upto480"


def test_groups_and_channels_keep_best_and_auto():
    groups, channels = load(DOWNLOADER, "groups"), load(DOWNLOADER, "channels")
    for module in (groups, channels):
        changed = module.apply(module.normalize({}), "q", "best")
        assert changed["quality"] == "best" and module.normalize(changed)["quality"] == "best"
        assert module.normalize({"quality": 0})["quality"] == 0
        assert module.apply(changed, "q", "720")["quality"] == 720
        assert module.apply(changed, "q", "worst") is None


def test_the_group_settings_show_best_available_and_auto(picker):
    bot, _ = picker
    groups = load(DOWNLOADER, "groups")
    _, markup = bot._group_settings_view("en", dict(groups.normalize({}), quality="best"))
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "• 🏆 Best available (as a file)" in labels and "Auto" in labels and "720p" in labels


def test_the_card_puts_best_first_with_its_note(picker, resolvers, monkeypatch):
    bot, seen = picker
    found = found_card(resolvers)
    found.best = (2160, 60, 300 * MB, False)
    offered(bot, monkeypatch, found)
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE, LINK))
    _, _, kwargs = update.effective_message.calls[-1]
    rows = kwargs["reply_markup"].inline_keyboard
    assert rows[0][0].text == "🏆 Best available · 2160p60 · 300 MB ⚡"
    assert "Can only be sent as a file." in kwargs["caption"] and "⚡" in kwargs["caption"]
    token = next(iter(context.user_data["picks"]))
    asyncio.run(bot.pick_callback(update_for(data=f"pick:{token}:b"), context))
    asyncio.run(seen["work"][-1]())
    assert seen["sent"][-1][1] == LINK + "#bestpaid" and "pick.best" in seen["taps"]


def test_a_card_without_best_refuses_a_best_tap(picker, resolvers, monkeypatch):
    bot, seen = picker
    offered(bot, monkeypatch, found_card(resolvers))
    update, context = update_for(), context_for()
    asyncio.run(bot._offer_choices(update, context, SITE, LINK))
    token = next(iter(context.user_data["picks"]))
    tap = update_for(data=f"pick:{token}:b")
    asyncio.run(bot.pick_callback(tap, context))
    assert not seen.get("work") and "pick.expired" in seen["taps"]


def test_best_is_fetched_as_best_and_sent_as_a_file_with_no_switch_back(picker, resolvers, monkeypatch, tmp_path):
    bot, seen = picker
    path = tmp_path / "x.mp4"
    path.write_bytes(b"\0" * 64)
    asked = {}

    async def resolve(platform, url, max_mb=None, height=None, exact=False, sound=False, best=False):
        asked.update(url=url, best=best)
        return resolvers.Resolved(SITE, "ytdlp", [resolvers.MediaItem("video", path=str(path), filename="x.mp4")])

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
    assert asyncio.run(bot._resolve_and_send(update, context, SITE, LINK + "#best"))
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
    assert asyncio.run(bot._resolve_and_send(update_for(), context_for(), SITE, LINK + "#bestpaid"))
    assert went == [LINK + "#bestpaid"]


FFPROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 640, "height": 360, "avg_frame_rate": "30000/1001",
         "bit_rate": "800000", "disposition": {"attached_pic": 0}},
        {"codec_type": "audio", "codec_name": "aac", "bit_rate": "128000", "disposition": {"attached_pic": 0}},
    ],
    "format": {"size": str(5 * MB), "bit_rate": "930000"},
}


def test_details_fit_a_button_and_read_back(video):
    code = video.details_from_ffprobe(FFPROBE, ".mp4")
    assert code == "dt:640x360:29.97:800:h264:128:aac:mp4:5120" and len(code) <= 64
    assert video.parse_details(code) == {"size": "640×360", "fps": "29.97", "video_kbps": 800,
                                         "video_codec": "h264", "audio_kbps": 128, "audio_codec": "aac",
                                         "format": "mp4", "kb": 5120}
    assert video.parse_details("dt:nonsense") is None and video.parse_details("redo:x") is None


def test_details_work_out_a_missing_picture_rate_and_skip_cover_art(video):
    data = {"streams": [{"codec_type": "video", "codec_name": "mjpeg", "width": 300, "height": 300,
                         "disposition": {"attached_pic": 1}},
                        {"codec_type": "video", "codec_name": "vp9", "width": 3840, "height": 2160,
                         "avg_frame_rate": "60/1", "disposition": {"attached_pic": 0}},
                        {"codec_type": "audio", "codec_name": "opus", "bit_rate": "160000"}],
            "format": {"size": str(300 * MB), "bit_rate": "20160000"}}
    found = video.parse_details(video.details_from_ffprobe(data, ".webm"))
    assert found["video_codec"] == "vp9" and found["video_kbps"] == 20000 and found["size"] == "3840×2160"
    sound_only = video.details_from_ffprobe({"streams": [data["streams"][2]], "format": {}}, ".m4a")
    assert video.parse_details(sound_only)["size"] is None


def test_the_details_alert_is_short_and_translated(picker):
    bot, _ = picker
    found = bot.video.parse_details("dt:3840x2160:60:20000:vp9:0:-:webm:307200")
    text = bot._details_text("ru", found)
    assert text == "📐 3840×2160 · 60 fps\n🎞 VP9 · 20.0 Мбит/с\n🔇 Без звука\n📦 WEBM · 300 МБ" and len(text) <= 200


@pytest.mark.skipif(not shutil.which("ffprobe") or not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_details_from_a_real_file(video, tmp_path):
    path = tmp_path / "t.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-c:a", "aac",
                    str(path)], check=True)
    found = video.parse_details(asyncio.run(video.details(str(path))))
    assert found["size"] == "320×240" and found["fps"] == "25" and found["audio_codec"] == "aac"
    assert found["format"] == "mp4"


def test_a_paid_best_that_arrives_small_is_sent_free(picker, resolvers, monkeypatch, tmp_path):
    bot, _ = picker
    path = tmp_path / "x.mp4"
    path.write_bytes(b"\0" * 1024)
    sent, asked = [], {}

    async def resolve(platform, url, max_mb=None, height=None, exact=False, sound=False, best=False):
        asked.update(url=url, best=best, max_mb=max_mb)
        return resolvers.Resolved(SITE, "ytdlp", [resolvers.MediaItem("video", path=str(path), filename="x.mp4")])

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
    assert asyncio.run(bot._large_download(update_for(), context_for(), status, "en", SITE, LINK + "#bestpaid"))
    assert asked["best"] is True and asked["url"] == LINK and sent == [True] and status.deleted
