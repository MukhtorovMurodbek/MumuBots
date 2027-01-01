# ConvertBot.
import asyncio
import hashlib
import hmac
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote, urlencode

import httpx
import pytest
from PIL import Image
from telegram import Chat, Message
from telegram.error import BadRequest, Forbidden, TimedOut

from conftest import ROOT, load


# ── how long an animation is ──

formats = load("convert", "formats")
formats.probe()
convert_utils = load("convert", "convert_utils")
convert_worker = load("convert", "convert_worker")
bot = load("convert", "bot")
cv_i18n = load("convert", "i18n")


def _encoders():
    if shutil.which("ffmpeg") is None:
        return set()
    listing = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return {line.split()[1] for line in listing.splitlines() if len(line.split()) >= 2}


ENCODERS = _encoders()


def needs(*encoders):
    missing = shutil.which("ffprobe") is None or not set(encoders) <= ENCODERS
    return pytest.mark.skipif(missing, reason=f"ffmpeg/ffprobe with {', '.join(encoders)} is not here")


@pytest.fixture
def fresh(monkeypatch):
    convert_utils._lengths.clear()
    monkeypatch.setattr(convert_utils, "PROGRESS", None)
    yield
    convert_utils._lengths.clear()


def _live_webm(path, seconds, offset=0):
    # -live 1 writes no duration, as a browser's MediaRecorder does.
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:rate=30",
                    "-t", str(seconds), "-c:v", "libvpx-vp9", "-b:v", "200k", "-deadline", "realtime",
                    "-output_ts_offset", str(offset), "-f", "webm", "-live", "1", str(path)], check=True)
    return path


def _voice_webm(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-t", str(seconds), "-c:a", "libopus", "-f", "webm", "-live", "1", str(path)], check=True)
    return path


def _mp4(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:rate=30",
                    "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _stated(path):
    return subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                           str(path)], capture_output=True, text=True).stdout.strip()


def _frames(path):
    with Image.open(path) as picture:
        return getattr(picture, "n_frames", 1)


def _gif(clip, tmp_path, src_ext):
    work = tmp_path / "out"
    work.mkdir(exist_ok=True)
    return convert_utils.convert([clip], src_ext, "gif", work, "converted").path


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ── the measurement ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("fresh")
@needs("libvpx-vp9")
def test_a_clip_whose_timestamps_start_late_is_measured_by_its_span(tmp_path, monkeypatch):
    clip = _live_webm(tmp_path / "cut.webm", 3, offset=1000)
    assert _stated(clip) == "N/A"
    length = convert_utils.media_length(clip)
    # 1003 seconds, the end of the last packet.
    assert 2.9 <= length.seconds <= 3.1 and length.picture is True
    totals = []
    monkeypatch.setattr(convert_utils, "PROGRESS", lambda done, total: totals.append(total))
    gif = _gif(clip, tmp_path, "webm")
    assert totals and all(2.9 <= total <= 3.1 for total in totals)
    assert 40 <= _frames(gif) <= 46


@pytest.mark.usefixtures("fresh")
@needs("libopus")
def test_a_recording_with_sound_only_is_not_an_animation(tmp_path):
    voice = _voice_webm(tmp_path / "voice.webm", 5)
    assert _stated(voice) == "N/A"
    length = convert_utils.media_length(voice)
    assert length.picture is False and 4.9 <= length.seconds <= 5.1
    with pytest.raises(convert_utils.ConversionError, match="sound only"):
        _gif(voice, tmp_path, "webm")


def _fake_subprocess(run=None, popen=None):
    return SimpleNamespace(run=run or subprocess.run, Popen=popen or subprocess.Popen,
                           TimeoutExpired=subprocess.TimeoutExpired, PIPE=subprocess.PIPE,
                           DEVNULL=subprocess.DEVNULL)


@pytest.mark.usefixtures("fresh")
def test_a_header_that_runs_out_of_time_is_not_read_twice(tmp_path, monkeypatch):
    clip = tmp_path / "slow.webm"
    clip.write_bytes(b"\x1a\x45\xdf\xa3")
    opened = []

    def slow(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    def popen(cmd, **kwargs):
        opened.append(cmd)
        raise AssertionError("the packets were read after the header ran out of time")

    monkeypatch.setattr(convert_utils, "subprocess", _fake_subprocess(slow, popen))
    assert convert_utils.media_length(clip) == convert_utils.UNMEASURED
    assert opened == []


@pytest.mark.usefixtures("fresh")
def test_a_packet_read_is_stopped_at_the_deadline(tmp_path, monkeypatch):
    clip = tmp_path / "busy.webm"
    clip.write_bytes(b"\x1a\x45\xdf\xa3")

    def silent(cmd, **kwargs):
        # ffprobe busy on a file without writing a line.
        return subprocess.Popen(["sleep", "30"], **kwargs)

    monkeypatch.setattr(convert_utils, "subprocess", _fake_subprocess(popen=silent))
    started = time.monotonic()
    assert convert_utils._packet_span(clip, "v:0", started + 0.5) is None
    assert time.monotonic() - started < 5


# ── a length that cannot be read ────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("fresh")
@needs("libx264")
@pytest.mark.parametrize("known", [None, 0.5])
def test_a_video_whose_length_cannot_be_trusted_becomes_its_first_seconds(tmp_path, monkeypatch, known):
    # None: nothing could be read, so there is no progress bar; 0.5: the progress bar's run.
    monkeypatch.setattr(convert_utils, "ANIMATION_MAX_SECONDS", 1.0)
    monkeypatch.setattr(convert_utils, "_measure", lambda path, deadline: convert_utils.Length(known, True))
    monkeypatch.setattr(convert_utils, "PROGRESS", lambda done, total: None)
    clip = _mp4(tmp_path / "long.mp4", 3)
    gif = _gif(clip, tmp_path, "mp4")
    assert 14 <= _frames(gif) <= 16


# ── measured once ───────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("fresh")
@needs("libvpx-vp9")
def test_a_file_is_measured_once_by_the_menu_and_not_again_by_the_worker(tmp_path, monkeypatch):
    clip = _live_webm(tmp_path / "recorded.webm", 3)
    probes = []

    def counted(real):
        def call(cmd, **kwargs):
            if any("format=duration:stream=codec_type" in part or "packet=pts_time" in part for part in cmd):
                probes.append(cmd)
            return real(cmd, **kwargs)
        return call

    monkeypatch.setattr(convert_utils, "subprocess",
                        _fake_subprocess(counted(subprocess.run), counted(subprocess.Popen)))
    lengths = [list(length) for length in convert_utils.animation_lengths([clip])]
    assert len(probes) == 2  # the header, then the packets
    # The worker is another process: nothing remembered but what the job carries.
    convert_utils._lengths.clear()
    probes.clear()
    convert_worker._seed_lengths(convert_utils, {"in_paths": [str(clip)], "lengths": json.loads(json.dumps(lengths))})
    totals = []
    monkeypatch.setattr(convert_utils, "PROGRESS", lambda done, total: totals.append(total))
    _gif(clip, tmp_path, "webm")
    assert probes == []
    assert totals and all(2.9 <= total <= 3.1 for total in totals)


@pytest.mark.usefixtures("fresh")
def test_the_worker_leaves_out_what_is_not_a_measurement(tmp_path):
    clip = tmp_path / "a.webm"
    clip.write_bytes(b"x")
    for lengths in ([[True, True]], [["3", None]], [[3.0, "yes"]], [[-1.0, True]], [[3.0]], [[3.0, True], [3.0, True]]):
        convert_utils._lengths.clear()
        convert_worker._seed_lengths(convert_utils, {"in_paths": [str(clip)], "lengths": lengths})
        assert convert_utils._lengths == {}, lengths
    convert_worker._seed_lengths(convert_utils, {"in_paths": [str(clip)], "lengths": [[None, None]]})
    assert list(convert_utils._lengths.values()) == [convert_utils.UNMEASURED]


@pytest.mark.usefixtures("fresh")
@needs("libx264")
@pytest.mark.parametrize("carried, refused", [([[1000.0, True]], "too long"), ([[None, False]], "sound only")])
def test_the_worker_process_takes_the_menu_s_measurement(tmp_path, carried, refused):
    clip = _mp4(tmp_path / "in.mp4", 3)
    job = {"in_paths": [str(clip)], "src_ext": "mp4", "target_ext": "gif", "work_dir": str(tmp_path),
           "stem": "carried", "max_pixels": 50_000_000, "max_memory_mb": 0, "lengths": carried}
    done = subprocess.run([sys.executable, "-u", str(ROOT / "main.py"), "--module", "convert.convert_worker",
                           json.dumps(job)], capture_output=True, text=True, timeout=300, cwd=str(ROOT))
    outcome = json.loads([line for line in done.stdout.splitlines() if line.strip()][-1])
    assert not outcome["ok"] and outcome["kind"] == "refused" and refused in outcome["message"], outcome


@pytest.mark.usefixtures("fresh")
@needs("libx264")
def test_the_job_carries_the_menu_s_measurement_to_the_worker(tmp_path):
    # The whole way: jobs.Job -> run_worker's payload -> the worker process.
    jobs = load("convert", "jobs")
    clip = _mp4(tmp_path / "in.mp4", 3)
    job = jobs.Job(user_id=1, chat_id=1, paths=[str(clip)], src_ext="mp4", target_ext="gif", size=1, price=0,
                   lang="en", lengths=[[1000.0, True]])
    outcome = run(jobs.run_worker(job, tmp_path, "carried", 120))
    assert not outcome.ok and outcome.kind == "refused" and "too long" in outcome.message, outcome


# ── the format menu ─────────────────────────────────────────────────────────────────────────────

def _menu(monkeypatch, paths, src_ext):
    monkeypatch.setattr(bot.i18n, "get_lang", mock.AsyncMock(return_value="en"))
    replies = []

    async def reply_text(text, **kwargs):
        replies.append(text)
    message = SimpleNamespace(chat_id=1, reply_text=reply_text)
    context = SimpleNamespace(user_data={}, bot=SimpleNamespace())
    run(bot._present_conversion_options(message, context, SimpleNamespace(id=1, username=None),
                                        [str(path) for path in paths], src_ext))
    return context.user_data.get("convert"), replies


def _note(key, formats_=("GIF", "WEBP", "APNG"), **values):
    return cv_i18n.t("en", key, formats=", ".join(formats_), **values)


@pytest.mark.usefixtures("fresh")
@needs("libopus")
def test_the_menu_does_not_offer_animations_for_sound_only(tmp_path, monkeypatch):
    voice = _voice_webm(tmp_path / "voice.webm", 5)
    state, replies = _menu(monkeypatch, [voice], "webm")
    animations = [target for target in convert_utils.ANIMATION_TARGETS if target in formats.targets_for("webm")]
    assert state["no_picture"] == animations and state["too_long"] == []
    assert not set(animations) & set(bot._offered_targets(state))
    assert _note("animation_no_picture_note", [t.upper() for t in animations]) in replies[-1]
    seconds, picture = state["lengths"][0]
    assert picture is False and 4.9 <= seconds <= 5.1

    answers = []

    async def answer(text=None, **kwargs):
        answers.append(text)
    query = SimpleNamespace(data="fmt:gif", answer=answer, message=SimpleNamespace(chat_id=1))
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1))
    run(bot.convert_format_chosen(update, SimpleNamespace(user_data={"convert": state})))
    assert answers == [cv_i18n.t("en", "animation_no_picture_alert")]


@pytest.mark.usefixtures("fresh")
@needs("libx264")
def test_the_menu_offers_animations_when_the_length_cannot_be_read(tmp_path, monkeypatch):
    clip = _mp4(tmp_path / "in.mp4", 3)
    monkeypatch.setattr(convert_utils, "_measure", lambda path, deadline: convert_utils.Length(None, True))
    state, replies = _menu(monkeypatch, [clip], "mp4")
    animations = [target for target in convert_utils.ANIMATION_TARGETS if target in formats.targets_for("mp4")]
    assert state["too_long"] == [] and state["no_picture"] == []
    assert set(animations) <= set(bot._offered_targets(state))
    assert _note("animation_length_unknown_note", [t.upper() for t in animations],
                 seconds=round(convert_utils.ANIMATION_MAX_SECONDS)) in replies[-1]
    assert state["lengths"] == [[None, True]]


@pytest.mark.usefixtures("fresh")
@needs("libx264")
def test_a_video_known_to_be_too_long_is_still_held_back(tmp_path, monkeypatch):
    clip = _mp4(tmp_path / "in.mp4", 3)
    monkeypatch.setattr(convert_utils, "ANIMATION_MAX_SECONDS", 2.0)
    state, replies = _menu(monkeypatch, [clip], "mp4")
    animations = [target for target in convert_utils.ANIMATION_TARGETS if target in formats.targets_for("mp4")]
    assert state["too_long"] == animations and state["no_picture"] == []
    assert _note("animation_too_long_note", [t.upper() for t in animations], seconds=2) in replies[-1]


# ── how large an animation is made ──

formats.probe()

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed here")

OLD_GIF = "fps=15,scale=480:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse"


def _clip(path, size, seconds=2, grain=10):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"mandelbrot=s={size}:rate=30",
                    "-vf", f"noise=alls={grain}:allf=t+u,format=yuv420p", "-t", str(seconds),
                    "-c:v", "libx264", "-b:v", "3M", str(path)], check=True)
    return path


def _size(path):
    with Image.open(path) as picture:
        return picture.size


def _convert(src, target, folder):
    work = folder / f"out-{target}"
    work.mkdir()
    return convert_utils.convert([src], "mp4", target, work, "converted").path


@needs_ffmpeg
@pytest.mark.parametrize("target", ["gif", "webp", "apng"])
def test_an_upright_phone_video_fits_the_box(tmp_path, target):
    src = _clip(tmp_path / "upright.mp4", "720x1280", seconds=1)
    width, height = _size(_convert(src, target, tmp_path))
    assert (width, height) == (270, 480)


@needs_ffmpeg
@pytest.mark.parametrize("target", ["gif", "webp", "apng"])
def test_a_sideways_video_is_as_before_and_a_small_one_is_not_enlarged(tmp_path, target):
    wide = _clip(tmp_path / "wide.mp4", "1280x720", seconds=1)
    assert _size(_convert(wide, target, tmp_path)) == (480, 270)
    small = _clip(tmp_path / "small.mp4", "320x180", seconds=1)
    work = tmp_path / "small"
    work.mkdir()
    assert _size(convert_utils.convert([small], "mp4", target, work, "converted").path) == (320, 180)


@needs_ffmpeg
def test_the_gif_is_far_smaller_than_before(tmp_path):
    src = _clip(tmp_path / "upright.mp4", "720x1280", seconds=2)
    new = _convert(src, "gif", tmp_path).stat().st_size
    old_path = tmp_path / "old.gif"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", OLD_GIF, "-loop", "0", str(old_path)],
                   check=True)
    assert new < old_path.stat().st_size / 2.5


@needs_ffmpeg
def test_hdr_tonemapping_still_lands_between_the_scale_and_the_palette():
    args = convert_utils._tonemapped(convert_utils._FFMPEG_ARGS["gif"], "gif")
    chain = args[args.index("-vf") + 1]
    assert chain.startswith(convert_utils._ANIMATED_SCALE + "," + convert_utils._TONEMAP + ",")
    assert chain.endswith(convert_utils._GIF_PALETTE)


@needs_ffmpeg
def test_the_quote_expects_a_smaller_gif():
    assert convert_utils.estimate_output_bytes("mp4", "gif", 2_000_000) == 6_000_000


def _has_vp9():
    if shutil.which("ffprobe") is None:
        return False
    listing = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return any(line.split()[1:2] == ["libvpx-vp9"] for line in listing.splitlines())


needs_vp9 = pytest.mark.skipif(not _has_vp9(), reason="ffprobe or ffmpeg's libvpx-vp9 is not installed here")


def _live_webm_size(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=360x640:rate=30",
                    "-t", str(seconds), "-c:v", "libvpx-vp9", "-b:v", "300k", "-deadline", "realtime",
                    "-f", "webm", "-live", "1", str(path)], check=True)
    return path


@needs_ffmpeg
@needs_vp9
def test_a_webm_without_a_stated_length_is_measured(tmp_path):
    clip = _live_webm_size(tmp_path / "recorded.webm", 3)
    stated = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                             str(clip)], capture_output=True, text=True).stdout.strip()
    assert stated == "N/A"
    assert 2.9 <= convert_utils.animation_seconds([clip]) <= 3.1
    work = tmp_path / "gif"
    work.mkdir()
    gif = convert_utils.convert([clip], "webm", "gif", work, "converted").path
    assert _size(gif) == (270, 480)


@needs_ffmpeg
@needs_vp9
def test_a_long_webm_without_a_stated_length_is_still_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_utils, "ANIMATION_MAX_SECONDS", 2.0)
    clip = _live_webm_size(tmp_path / "recorded.webm", 3)
    work = tmp_path / "gif"
    work.mkdir()
    with pytest.raises(convert_utils.ConversionError, match="too long to become an animation"):
        convert_utils.convert([clip], "webm", "gif", work, "converted")


# ── office files, the first download, the worker ──

formats.probe()
office = load("convert", "office_convert")
jobs = load("convert", "jobs")
cv_i18n_download = load("convert", "i18n")
dl_i18n = load("download", "i18n")


HAS_OFFICE = office.soffice_path() is not None
needs_office = pytest.mark.skipif(not HAS_OFFICE, reason="LibreOffice is not installed here")

def run_download(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ── the download ────────────────────────────────────────────────────────────────────────────────

class FakeFile:
    def __init__(self, failures=0):
        self.file_path = ""
        self.failures = failures
        self.calls = []

    async def download_to_drive(self, custom_path=None, **timeouts):
        self.calls.append(timeouts)
        if self.failures:
            self.failures -= 1
            raise TimedOut()
        Path(custom_path).write_bytes(b"deck")


def fake_context(get_file):
    return SimpleNamespace(bot=SimpleNamespace(get_file=get_file))


@pytest.fixture
def no_waiting(monkeypatch):
    real_sleep = asyncio.sleep

    async def instant(seconds, *args, **kwargs):
        return await real_sleep(0)
    monkeypatch.setattr(bot.asyncio, "sleep", instant)


@pytest.mark.usefixtures("no_waiting")
def test_first_getfile_timeout_is_tried_again(tmp_path):
    tg_file = FakeFile()
    answers = [TimedOut(), tg_file]
    seen = []

    async def get_file(file_id, **kwargs):
        seen.append(kwargs)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    path = tmp_path / "in.pptx"
    run_download(bot._download_bot_api(fake_context(get_file), SimpleNamespace(file_id="x"), path, 90_000, None, "en"))
    assert path.read_bytes() == b"deck"
    assert len(seen) == 2
    # getFile waits for the Bot API server to fetch an uncached file, not the library's 5 s.
    assert all(call["read_timeout"] >= 60 for call in seen)
    assert tg_file.calls[0]["read_timeout"] >= 60


@pytest.mark.usefixtures("no_waiting")
def test_download_timeout_is_tried_again(tmp_path):
    tg_file = FakeFile(failures=1)

    async def get_file(file_id, **kwargs):
        return tg_file

    path = tmp_path / "in.pdf"
    run_download(bot._download_bot_api(fake_context(get_file), SimpleNamespace(file_id="x"), path, 1000, None, "en"))
    assert path.read_bytes() == b"deck" and len(tg_file.calls) == 2


@pytest.mark.usefixtures("no_waiting")
def test_gives_up_after_three_tries(tmp_path):
    calls = []

    async def get_file(file_id, **kwargs):
        calls.append(1)
        raise TimedOut()

    with pytest.raises(TimedOut):
        run_download(bot._download_bot_api(fake_context(get_file), SimpleNamespace(file_id="x"),
                                  tmp_path / "f", 10, None, "en"))
    assert len(calls) == bot.DOWNLOAD_TRIES == 3


@pytest.mark.usefixtures("no_waiting")
def test_a_refusal_is_not_tried_again(tmp_path):
    calls = []

    async def get_file(file_id, **kwargs):
        calls.append(1)
        raise BadRequest("File is too big")

    with pytest.raises(BadRequest):
        run_download(bot._download_bot_api(fake_context(get_file), SimpleNamespace(file_id="x"),
                                  tmp_path / "f", 10, None, "en"))
    assert len(calls) == 1


def _update(file_name):
    replies = []

    async def reply_text(text, **kwargs):
        replies.append(text)
    document = SimpleNamespace(file_name=file_name, mime_type="", file_size=90_000, file_id="x")
    message = SimpleNamespace(animation=None, document=document, photo=None, video=None, audio=None,
                              voice=None, chat_id=1, reply_text=reply_text, media_group_id=None)
    update = SimpleNamespace(message=message, effective_user=SimpleNamespace(id=1))
    return update, replies


@pytest.mark.usefixtures("no_waiting")
def test_unsupported_file_is_refused_before_downloading(monkeypatch):
    monkeypatch.setattr(bot.i18n, "get_lang", mock.AsyncMock(return_value="en"))
    get_file = mock.AsyncMock()
    update, replies = _update("song.xyz")
    context = SimpleNamespace(bot=SimpleNamespace(get_file=get_file), user_data={})
    run_download(bot.convert_receive_file(update, context))
    assert get_file.await_count == 0
    assert replies and '".xyz" isn\'t a supported format' in replies[0]


@pytest.mark.usefixtures("no_waiting")
def test_office_file_is_refused_before_downloading_without_libreoffice(monkeypatch):
    monkeypatch.setattr(bot.i18n, "get_lang", mock.AsyncMock(return_value="en"))
    monkeypatch.setattr(formats, "_MET", formats._MET - {"office", "pdfimport"})
    get_file = mock.AsyncMock()
    update, replies = _update("slides.pptx")
    run_download(bot.convert_receive_file(update, SimpleNamespace(bot=SimpleNamespace(get_file=get_file), user_data={})))
    assert get_file.await_count == 0 and '".pptx" isn' in replies[0]


# ── "try again" ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("no_waiting")
@pytest.mark.parametrize("lang,words", [("en", "again"), ("uz", "qayta"), ("ru", "ещё раз")])
def test_passing_failures_say_try_again(lang, words):
    for key in ("download_failed", "job_reason_crash", "job_reason_send_failed"):
        text = cv_i18n_download.t(lang, key, error="Timed out")
        assert words in text.lower(), (lang, key, text)
    assert words in dl_i18n.t(lang, "download_failed", error="Timed out").lower()


@pytest.mark.usefixtures("no_waiting")
def test_lasting_refusals_do_not_say_try_again():
    assert "again" not in cv_i18n_download.t("en", "unsupported_format", ext="xyz").lower()


# ── formats ─────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("no_waiting")
@needs_office
def test_office_targets():
    assert formats.category_of("pptx") == formats.PRESENTATION
    assert formats.category_of("pps") == formats.PRESENTATION  # a slide show is a deck
    assert set(formats.targets_for("pptx")) >= {"pdf", "ppt", "odp", "png", "jpg"}
    assert set(formats.targets_for("ppt")) >= {"pdf", "pptx"}
    assert "pptx" in formats.targets_for("pdf")
    assert "pptx" in formats.popular_targets("pdf")
    assert set(formats.targets_for("doc")) >= {"pdf", "docx", "odt"}
    assert set(formats.targets_for("docx")) >= {"pdf", "doc", "odt"}
    assert set(formats.targets_for("xls")) >= {"xlsx", "csv", "pdf", "ods"}
    assert set(formats.targets_for("xlsx")) >= {"xls", "ods", "csv"}
    for ext in ("pptx", "ppt", "odp", "doc", "odt", "rtf", "xls", "ods"):
        assert bot.i18n.t("en", f"category_{formats.category_of(ext)}")


@pytest.mark.usefixtures("no_waiting")
def test_without_libreoffice_nothing_office_is_offered(monkeypatch):
    monkeypatch.setattr(formats, "_MET", formats._MET - {"office", "pdfimport"})
    for ext in ("pptx", "ppt", "odp", "doc", "odt", "rtf", "xls", "ods"):
        assert not formats.is_supported_source(ext) and formats.targets_for(ext) == []
    assert "pptx" not in formats.targets_for("pdf")
    assert {"doc", "odt", "rtf"}.isdisjoint(formats.targets_for("docx"))
    assert "pdf" in formats.targets_for("docx")  # the old way still works
    assert not office.handles("docx", "pdf")


@pytest.mark.usefixtures("no_waiting")
def test_every_office_pair_has_a_price():
    for src in ("pptx", "ppt", "odp", "doc", "odt", "rtf", "xls", "ods"):
        for target in formats.declared_targets(src):
            credits, out_bytes = convert_utils.price_for_job(src, target, 8 * 1024 * 1024)
            assert credits >= 0 and out_bytes > 0


# ── LibreOffice ─────────────────────────────────────────────────────────────────────────────────

def _slides_pdf(path, pages=3):
    import pymupdf
    doc = pymupdf.open()
    for number in range(1, pages + 1):
        page = doc.new_page(width=960, height=540)
        page.insert_text((60, 120), f"Lecture slide {number}", fontsize=36)
    doc.save(path)
    doc.close()


def _convert_download(src, src_ext, target_ext, folder):
    work = folder / f"w-{src_ext}-{target_ext}"
    work.mkdir()
    result = convert_utils.convert([src], src_ext, target_ext, work, "converted")
    leftovers = sorted(p.name for p in work.iterdir() if p != result.path)
    assert leftovers == [], leftovers
    return result


def _pdf_text(path):
    import pymupdf
    with pymupdf.open(path) as doc:
        return doc.page_count, " ".join(page.get_text() for page in doc)


@pytest.mark.usefixtures("no_waiting")
@needs_office
def test_ppt_pptx_pdf_round_trip(tmp_path):
    _slides_pdf(tmp_path / "lecture.pdf")
    pptx = _convert_download(tmp_path / "lecture.pdf", "pdf", "pptx", tmp_path).path
    ppt = _convert_download(pptx, "pptx", "ppt", tmp_path).path
    pptx_again = _convert_download(ppt, "ppt", "pptx", tmp_path).path
    odp = _convert_download(pptx_again, "pptx", "odp", tmp_path).path
    pdf = _convert_download(odp, "odp", "pdf", tmp_path).path
    pages, text = _pdf_text(pdf)
    assert pages == 3 and "Lecture slide 3" in text
    pictures = _convert_download(ppt, "ppt", "png", tmp_path)
    assert pictures.zipped and pictures.items == 3
    assert "Lecture slide 2" in _convert_download(pptx, "pptx", "txt", tmp_path).path.read_text()


@pytest.mark.usefixtures("no_waiting")
@needs_office
def test_word_and_excel(tmp_path):
    (tmp_path / "essay.html").write_text("<h1>Essay</h1><p>Salom, привет, 안녕하세요</p>", encoding="utf-8")
    work = tmp_path / "make"
    work.mkdir()
    odt = office.soffice(tmp_path / "essay.html", "html", "odt", work)
    doc = _convert_download(odt, "odt", "doc", tmp_path).path
    docx = _convert_download(doc, "doc", "docx", tmp_path).path
    pdf = _convert_download(docx, "docx", "pdf", tmp_path).path  # LibreOffice now, Word's layout
    assert "привет" in _pdf_text(pdf)[1]
    assert "Essay" in _convert_download(docx, "docx", "rtf", tmp_path).path.read_text(errors="replace")

    import openpyxl
    book = openpyxl.Workbook()
    book.active.append(["name", "score"])
    book.active.append(["Ali", 90])
    book.save(tmp_path / "marks.xlsx")
    xls = _convert_download(tmp_path / "marks.xlsx", "xlsx", "xls", tmp_path).path
    ods = _convert_download(xls, "xls", "ods", tmp_path).path
    assert "Ali,90" in _convert_download(ods, "ods", "csv", tmp_path).path.read_text()
    assert json.loads(_convert_download(xls, "xls", "json", tmp_path).path.read_text())


@pytest.mark.usefixtures("no_waiting")
@needs_office
def test_a_file_libreoffice_cannot_open_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_run", lambda *args, **kwargs: None)  # exits 0, writes nothing
    (tmp_path / "x.ppt").write_bytes(b"\x00" * 10)
    with pytest.raises(convert_utils.ConversionError, match="couldn't open"):
        office.soffice(tmp_path / "x.ppt", "ppt", "pdf", tmp_path)


@pytest.mark.usefixtures("no_waiting")
@needs_office
@pytest.mark.parametrize("memory_mb", [0, 3072])
def test_through_the_worker_process(tmp_path, memory_mb):
    """The way jobs.py runs a conversion: a process of its own, perhaps with a memory cap."""
    _slides_pdf(tmp_path / "lecture.pdf", pages=2)
    job = {"in_paths": [str(tmp_path / "lecture.pdf")], "src_ext": "pdf", "target_ext": "pptx",
           "work_dir": str(tmp_path), "stem": "deck", "max_pixels": 1_000_000, "max_memory_mb": memory_mb}
    done = subprocess.run([sys.executable, "-u", str(jobs.WORKER), *jobs.WORKER_ARGS, json.dumps(job)],
                          cwd=str(jobs.HERE), capture_output=True, timeout=180)
    outcome = jobs._parse(done.returncode, done.stdout, done.stderr)
    assert outcome.ok, (outcome.kind, outcome.message, done.stderr[-2000:])
    assert Path(outcome.path).name == "deck.pptx" and outcome.bytes > 0
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("office-")] == []


# ── what LibreOffice is given, and what it may reach ────────────────────────────────────────────

@pytest.mark.usefixtures("no_waiting")
@needs_office
def test_libreoffice_gets_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("CBOT_TOKEN", "123:secret")
    monkeypatch.setenv("DATABASE_URL", "postgres://secret")
    seen = {}
    real = office.subprocess.run

    def spy(command, **kwargs):
        seen.update(kwargs.get("env") or {})
        return real(command, **kwargs)
    monkeypatch.setattr(office.subprocess, "run", spy)
    _slides_pdf(tmp_path / "s.pdf", pages=1)
    _convert_download(tmp_path / "s.pdf", "pdf", "pptx", tmp_path)
    assert seen and "CBOT_TOKEN" not in seen and "DATABASE_URL" not in seen
    assert not any("secret" in value for value in seen.values())


@pytest.mark.usefixtures("no_waiting")
@needs_office
def test_a_document_reaches_no_file_and_no_address(tmp_path):
    import http.server
    import threading
    secret = tmp_path / "secret.txt"
    secret.write_text("CANARY-SECRET-TEXT")
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    flat = f'''<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.text">
<office:body><office:text><text:p>Visible text</text:p>
<text:section text:name="S1"><text:section-source xlink:href="{secret.as_uri()}" xlink:type="simple" text:filter-name="Text"/><text:p>placeholder</text:p></text:section>
<text:p><draw:frame svg:width="2cm" svg:height="2cm" text:anchor-type="as-char"><draw:image xlink:href="http://127.0.0.1:{port}/pixel.png" xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/></draw:frame></text:p>
</office:text></office:body></office:document>'''
    try:
        # Under each name: LibreOffice goes by the content, not the extension.
        for ext in ("odt", "pptx", "rtf"):
            source = tmp_path / f"links.{ext}"
            source.write_text(flat)
            for target in ("pdf", "txt"):
                result = _convert_download(source, ext, target, tmp_path)
                text = _pdf_text(result.path)[1] if target == "pdf" else result.path.read_text(errors="replace")
                assert "Visible text" in text and "CANARY" not in text, (ext, target)
        assert hits == []
    finally:
        server.shutdown()


@pytest.mark.usefixtures("no_waiting")
@needs_office
def test_word_pages_as_pictures_come_from_libreoffice(tmp_path):
    assert office.handles("docx", "png") and office.handles("docx", "jpg")
    assert not office.handles("docx", "md") and not office.handles("docx", "html")


# ── the operator's accounts are not counted ──────────────────────────────────────────────────────────

@pytest.mark.usefixtures("no_waiting")
def test_owner_accounts_are_left_out_of_taps_stats_and_usage(monkeypatch):
    sf = sys.modules[bot.track_activity.__module__]
    monkeypatch.setenv("ADMIN_ID", "111")
    monkeypatch.setenv("STATS_IGNORE_IDS", "222, 333")
    monkeypatch.setattr(sf, "_not_counted_ids", None)
    monkeypatch.setattr(sf.live_message, "note_update", lambda update: None)
    monkeypatch.setattr(sf, "remember_chat_lang", lambda *a: None)
    monkeypatch.setattr(sf.family_link, "_bot_id", "convertbot", raising=False)
    sf.take_taps(), sf.take_stats()
    assert sf.not_counted_ids() >= {111, 222, 333}

    def update(uid):
        return SimpleNamespace(effective_user=SimpleNamespace(id=uid), callback_query=SimpleNamespace(data="convfmt:pdf"))

    async def handled(uid):
        # One task for several updates, as python-telegram-bot does without concurrent updates.
        await sf.track_activity(update(uid), SimpleNamespace(user_data={}, application=None))
        sf.note_stat("conversion", "pptx>pdf")

    async def some_updates():
        before = sf._usage_updates
        for uid in (111, 222, 444, 333, 555):
            await handled(uid)
        return sf._usage_updates - before

    counted_updates = run_download(some_updates())
    assert counted_updates == 2
    assert sf.take_taps() == {"convfmt:pdf": 2}
    assert sf.take_stats() == {("conversion", "pptx>pdf"): 2, ("updates_from", "private"): 2}
    assert not ({111, 222, 333} & sf._usage_users) and {444, 555} <= sf._usage_users


# ── tables of a PDF into a spreadsheet ──

formats.probe()
doc_convert = load("convert", "doc_convert")
cv_i18n_tables = load("convert", "i18n")

pymupdf = pytest.importorskip("pymupdf")
openpyxl = pytest.importorskip("openpyxl")

HAS_OFFICE_tables = office.soffice_path() is not None
needs_office_tables = pytest.mark.skipif(not HAS_OFFICE_tables, reason="LibreOffice is not installed here")

RULED = [["Name", "Score", "ID"], ["Ali", "90", "007"], ["Bobur", "85.5", '=HYPERLINK("x")'],
         ["Kim", "-3", "12"]]


def _ruled_pdf(path, rows=RULED, prose_page=True):
    doc = pymupdf.open()
    page = doc.new_page()
    x0, y0, width, height = 72, 100, 120, 24
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            page.draw_rect(pymupdf.Rect(x0 + c * width, y0 + r * height, x0 + (c + 1) * width,
                                        y0 + (r + 1) * height), color=(0, 0, 0), width=0.8)
            page.insert_text((x0 + c * width + 4, y0 + r * height + 16), text, fontsize=11)
    if prose_page:
        doc.new_page().insert_text((72, 100), "A page of prose with no table on it.", fontsize=11)
    doc.save(path)
    doc.close()


def _unruled_pdf(path):
    doc = pymupdf.open()
    page = doc.new_page()
    for r, row in enumerate([["Item", "Qty", "Price"], ["Pen", "2", "1.50"], ["Book", "1", "12.00"],
                             ["Bag", "3", "20"]]):
        for c, text in enumerate(row):
            page.insert_text((72 + c * 150, 100 + r * 20), text, fontsize=11)
    doc.save(path)
    doc.close()


def _convert_tables(src, target_ext, folder):
    work = folder / f"w-{target_ext}"
    work.mkdir()
    result = convert_utils.convert([src], "pdf", target_ext, work, "converted")
    leftovers = sorted(p.name for p in work.iterdir() if p != result.path)
    assert leftovers == [], leftovers
    return result


def _cells(path):
    book = openpyxl.load_workbook(path)
    return {sheet.title: [[cell.value for cell in row] for row in sheet.iter_rows()] for sheet in book.worksheets}


def test_pdf_offers_xlsx_among_the_first_buttons_and_xls_further_on():
    assert "xlsx" in formats.targets_for("pdf")
    assert "xlsx" in formats.popular_targets("pdf")
    assert ("xls" in formats.targets_for("pdf")) == HAS_OFFICE_tables
    assert "xls" not in formats.popular_targets("pdf")
    assert {"docx", "png", "jpg", "txt"} <= set(formats.popular_targets("pdf"))
    for kept in ("docx", "png", "jpg", "txt", "html", "webp", "svg", "tiff"):
        assert kept in formats.targets_for("pdf")


def test_other_documents_do_not_offer_a_spreadsheet():
    for ext in ("epub", "docx", "md", "html", "txt"):
        assert "xlsx" not in formats.targets_for(ext) and "xls" not in formats.targets_for(ext)


def test_without_libreoffice_xlsx_stays_and_xls_goes(monkeypatch):
    monkeypatch.setattr(formats, "_MET", formats._MET - {"office", "pdfimport"})
    assert "xlsx" in formats.targets_for("pdf")
    assert "xls" not in formats.targets_for("pdf")


def test_a_ruled_table(tmp_path):
    _ruled_pdf(tmp_path / "marks.pdf")
    sheets = _cells(_convert_tables(tmp_path / "marks.pdf", "xlsx", tmp_path).path)
    assert list(sheets) == ["Page 1"]
    assert sheets["Page 1"] == [["Name", "Score", "ID"], ["Ali", 90, "007"], ["Bobur", 85.5, '=HYPERLINK("x")'],
                                ["Kim", -3, 12]]


def test_a_formula_in_a_strangers_pdf_stays_text(tmp_path):
    _ruled_pdf(tmp_path / "marks.pdf")
    book = openpyxl.load_workbook(_convert_tables(tmp_path / "marks.pdf", "xlsx", tmp_path).path)
    cell = book["Page 1"]["C3"]
    assert cell.value == '=HYPERLINK("x")' and cell.data_type == "s"


def test_a_table_without_lines(tmp_path):
    _unruled_pdf(tmp_path / "shop.pdf")
    sheets = _cells(_convert_tables(tmp_path / "shop.pdf", "xlsx", tmp_path).path)
    assert sheets["Page 1"] == [["Item", "Qty", "Price"], ["Pen", 2, 1.5], ["Book", 1, 12], ["Bag", 3, 20]]


def test_numbers_and_text():
    value = doc_convert._table_value
    assert value("90") == 90 and value("-3") == -3 and value("85.5") == 85.5 and value("0") == 0
    assert value("0.25") == 0.25
    for kept in ("007", "+998901112233", "1,234", "1 234", "12.", "1234567890123456", "", "N/A"):
        assert value(kept) == kept
    assert value(None) == "" and value("  42 ") == 42


def test_two_pages_two_sheets_and_two_tables_on_one_page(tmp_path):
    doc = pymupdf.open()
    for number in (1, 2):
        page = doc.new_page()
        for top in ((100, 400) if number == 1 else (100,)):
            for r, row in enumerate([["k", "v"], [f"p{number}", str(top)]]):
                for c, text in enumerate(row):
                    page.draw_rect(pymupdf.Rect(72 + c * 100, top + r * 24, 172 + c * 100, top + (r + 1) * 24),
                                   color=(0, 0, 0), width=0.8)
                    page.insert_text((76 + c * 100, top + r * 24 + 16), text, fontsize=11)
    doc.save(tmp_path / "two.pdf")
    doc.close()
    sheets = _cells(_convert_tables(tmp_path / "two.pdf", "xlsx", tmp_path).path)
    assert list(sheets) == ["Page 1", "Page 2"]
    assert sheets["Page 1"] == [["k", "v"], ["p1", 100], [None, None], ["k", "v"], ["p1", 400]]
    assert sheets["Page 2"] == [["k", "v"], ["p2", 100]]


def test_a_pdf_without_tables_is_refused_with_a_pointer(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "Only a sentence.", fontsize=11)
    doc.save(tmp_path / "prose.pdf")
    doc.close()
    with pytest.raises(convert_utils.ConversionError, match="No tables were found.*DOCX or TXT"):
        convert_utils.convert([tmp_path / "prose.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_paragraphs_are_not_mistaken_for_a_table(tmp_path):
    doc = pymupdf.open()
    text = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor "
            "incididunt ut labore et dolore magna aliqua. " * 3 + "\n\n") * 8
    for _ in range(25):
        doc.new_page().insert_textbox(pymupdf.Rect(60, 60, 540, 780), text, fontsize=10)
    doc.save(tmp_path / "essay.pdf")
    doc.close()
    with pytest.raises(convert_utils.ConversionError, match="No tables were found"):
        convert_utils.convert([tmp_path / "essay.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_scanned_pages_are_refused_with_a_pointer(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "scan.pdf")
    doc.close()
    with pytest.raises(convert_utils.ConversionError, match="scanned pages"):
        convert_utils.convert([tmp_path / "scan.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_the_row_limit_holds(tmp_path, monkeypatch):
    monkeypatch.setattr(formats, "MAX_ROWS", 3)
    _ruled_pdf(tmp_path / "marks.pdf")
    with pytest.raises(convert_utils.ConversionError, match="row limit"):
        convert_utils.convert([tmp_path / "marks.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_both_pairs_have_a_price():
    for target in ("xlsx", "xls"):
        credits, out_bytes = convert_utils.price_for_job("pdf", target, 8 * 1024 * 1024, pages=10)
        assert credits >= 0 and out_bytes > 0
    assert convert_utils.price_for_job("pdf", "xlsx", 512 * 1024)[0] == 0


@pytest.mark.parametrize("lang,words", [("en", "PDF's tables"), ("uz", "PDF'dagi jadvallar"),
                                        ("ru", "Таблицы из PDF")])
def test_formats_list_names_it(lang, words):
    assert words in cv_i18n_tables.t(lang, "formats_highlights")


@needs_office_tables
def test_xls_through_libreoffice(tmp_path):
    _ruled_pdf(tmp_path / "marks.pdf")
    xls = _convert_tables(tmp_path / "marks.pdf", "xls", tmp_path).path
    assert xls.name == "converted.xls" and xls.read_bytes()[:4] == bytes.fromhex("d0cf11e0")
    work = tmp_path / "back"
    work.mkdir()
    csv = convert_utils.convert([xls], "xls", "csv", work, "back").path.read_text()
    assert "Ali,90,007" in csv and "Kim,-3,12" in csv


@needs_office_tables
def test_a_spreadsheet_printed_by_libreoffice_comes_back(tmp_path):
    book = openpyxl.Workbook()
    for row in (["Ism", "Ball", "Telefon"], ["Oʻtkir", 91, "0901234567"], ["Вера", 85.5, "+998901112233"],
                ["Ali", 70, "0907654321"]):
        book.active.append(row)
    book.save(tmp_path / "marks.xlsx")
    work = tmp_path / "print"
    work.mkdir()
    pdf = convert_utils.convert([tmp_path / "marks.xlsx"], "xlsx", "pdf", work, "marks").path
    sheets = _cells(_convert_tables(pdf, "xlsx", tmp_path).path)
    assert sheets["Page 1"] == [["Ism", "Ball", "Telefon"], ["Oʻtkir", 91, "0901234567"],
                                ["Вера", 85.5, "+998901112233"], ["Ali", 70, "0907654321"]]


@pytest.mark.parametrize("target", ["xlsx", pytest.param("xls", marks=needs_office_tables)])
def test_through_the_worker_process_tables(tmp_path, target):
    """The way jobs.py runs a conversion: a process of its own, answering on standard output."""
    _ruled_pdf(tmp_path / "marks.pdf")
    job = {"in_paths": [str(tmp_path / "marks.pdf")], "src_ext": "pdf", "target_ext": target,
           "work_dir": str(tmp_path), "stem": "marks", "max_pixels": 1_000_000, "max_memory_mb": 0}
    done = subprocess.run([sys.executable, "-u", str(jobs.WORKER), *jobs.WORKER_ARGS, json.dumps(job)],
                          cwd=str(jobs.HERE), capture_output=True, timeout=180)
    outcome = jobs._parse(done.returncode, done.stdout, done.stderr)
    assert outcome.ok, (outcome.kind, outcome.message, done.stderr[-2000:])
    assert Path(outcome.path).name == f"marks.{target}" and outcome.bytes > 0
    assert b"pymupdf_layout" not in done.stdout


# ── the tools page ──
edits = load("convert", "edits")
tools_app = load("convert", "tools_app")
mini_app = load("convert", "mini_app")


def test_an_edit_is_checked():
    assert edits.read(None, "video") == edits.read({"cut": [0, 9.99], "crop": [0, 0, 1, 1]}, "video", 10) == edits.NONE
    assert edits.read({"cut": [2, 99], "speed": 2}, "audio", 10).seconds(10) == 4
    for sent in ({"cut": [3, 3]}, {"cut": [-1, 3]}, {"cut": [0, "nan"]}, {"cut": 5}, {"crop": [0.5, 0, 0.6, 1]},
                 {"crop": [0, 0, 0, 1]}, {"speed": 3}, {"turn": "x"}, "text"):
        with pytest.raises(ValueError):
            edits.read(sent, "video", 10)
    for sent, kind in (({"cut": [0, 1]}, "image"), ({"turn": 1}, "audio"), ({"mute": True}, "audio"),
                       ({"turn": 1}, None)):
        with pytest.raises(ValueError):
            edits.read(sent, kind, 10)


@needs("libx264", "aac", "gif")
@pytest.mark.parametrize("target", ["mp4", "gif", "mp3", "jpg"])
def test_an_edited_clip(tmp_path, target):
    src = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=6", "-f", "lavfi", "-i",
                    "sine=d=6", "-pix_fmt", "yuv420p", str(src)], check=True)
    edit = edits.read({"cut": [1, 5], "turn": 1, "crop": [0, 0.5, 1, 0.5], "speed": 2, "mute": target == "mp4"}, "video", 6)
    out = convert_utils.convert([src], "mp4", target, tmp_path, "out", edit=edit).path
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out)],
                                      capture_output=True, text=True).stdout)
    kinds = [stream["codec_type"] for stream in probe["streams"]]
    assert kinds == (["audio"] if target == "mp3" else ["video"])
    if target != "mp3":
        assert (probe["streams"][0]["width"], probe["streams"][0]["height"]) == (180, 160)
    if target != "jpg":
        assert float(probe["format"]["duration"]) == pytest.approx(2, abs=0.15)


def test_an_edited_picture(tmp_path):
    img = Image.new("RGB", (40, 20), "red")
    img.paste("blue", (0, 0, 20, 20))
    img.save(tmp_path / "in.png")
    edit = edits.read({"turn": 1, "crop": [0, 0, 1, 0.5]}, "image")
    with Image.open(convert_utils.convert([tmp_path / "in.png"], "png", "png", tmp_path, "out", edit=edit).path) as out:
        # turned clockwise, the left half is on top
        assert out.size == (20, 20) and out.convert("RGB").getpixel((10, 10)) == (0, 0, 255)


def _signed(user_id, token="1:x"):
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": user_id, "first_name": "T"})}
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    lines = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    return urlencode({**fields, "hash": hmac.new(secret, lines.encode(), hashlib.sha256).hexdigest()})


@needs("libx264")
def test_a_file_is_uploaded_edited_and_handed_to_the_bot(tmp_path, monkeypatch):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setattr(mini_app, "PORT", port)
    monkeypatch.setattr(mini_app, "HOST", "127.0.0.1")
    monkeypatch.setattr(bot, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setenv("MINI_APP_URL", "https://tools.example")
    sent = []

    async def send_message(chat_id, text, **kwargs):
        if len(sent) == 0:
            sent.append(None)
            raise Forbidden("bot can't initiate conversation with a user")
        if len(sent) == 1:
            sent.append(None)
            raise TimedOut
        sent.append((chat_id, text))
        return Message(5, None, Chat(chat_id, "private"), text=text)
    user_data = {7: {"lang": "en"}, 8: {"lang": "en"}}
    application = SimpleNamespace(
        bot=SimpleNamespace(token="1:x", first_name="Mumu Convert", username="convert", send_message=send_message),
        update_queue=asyncio.Queue(), context_types=SimpleNamespace(
            context=lambda app, chat_id, user_id: SimpleNamespace(user_data=user_data[user_id], bot=app.bot)))
    monkeypatch.setattr(tools_app, "NEXT_PIECE_S", 0.1)
    _mp4(tmp_path / "in.mp4", 4)
    raw = (tmp_path / "in.mp4").read_bytes()

    async def through():
        await tools_app.start(application, bot)
        assert tools_app.url() == "https://tools.example/tools" and "Tools button" in bot.build_help_text("en")
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=60) as web:
            page = await web.get("/tools")
            assert page.status_code == 200 and "__" not in page.text

            async def ask(what, who=7, content=None, name="my clip.MP4", more=None, **body):
                headers = {"Authorization": f"tma {_signed(who)}", "X-File-Name": quote(name),
                           "X-File-Size": str(len(content or b"")), **(more or {})}
                return await web.post(f"/tools/{what}", headers=headers, **(
                    {"content": content} if content is not None else {"json": body}))
            assert (await web.post("/tools/hello")).status_code == 401
            assert (await ask("hello")).json()["bot"] == "Mumu Convert"
            assert (await ask("file", content=raw, name="a.exe")).status_code == 415
            assert (await ask("file", content=b"")).status_code == 400
            assert not list((tmp_path / "uploads").glob("*"))
            # one that breaks off gives its room back
            assert (await ask("file", content=raw[:9], more={"X-File-Size": str(len(raw))})).status_code == 200
            await asyncio.sleep(0.3)
            assert not jobs._reserved and not list((tmp_path / "uploads").glob("*"))
            monkeypatch.setattr(tools_app, "NEXT_PIECE_S", 60)
            # in pieces: one sent twice changes nothing, one out of turn is refused, and only its sender goes on with it
            size, half = {"X-File-Size": str(len(raw))}, len(raw) // 2
            begun = (await ask("file", content=raw[:half], more=size)).json()
            assert begun["got"] == half
            size["X-Upload"] = begun["upload"]
            assert (await ask("file", content=raw[:half], more={**size, "X-At": "0"})).json() == begun
            assert (await ask("file", content=b"x", more={**size, "X-At": str(half + 1)})).status_code == 400
            assert (await ask("file", who=8, content=raw[half:], more={**size, "X-At": str(half)})).status_code == 410
            found = (await ask("file", content=raw[half:], more={**size, "X-At": str(half)})).json()
            assert len(list((tmp_path / "uploads").glob("*"))) == 1 and not jobs._reserved
            assert Path(user_data[7]["convert"]["paths"][0]).read_bytes() == raw
            assert found["kind"] == "video" and found["seconds"] == pytest.approx(4, abs=0.2)
            assert found["targets"][0] == {"ext": "mp4", "label": "MP4", "edits": True}
            what = {"file": found["file"], "target": "mp4", "edit": {"cut": [1, 3], "turn": 1}}
            assert (await ask("quote", who=8, **what)).status_code == 410  # somebody else's file
            assert (await ask("quote", **{**what, "edit": {}})).status_code == 409  # nothing to do
            assert (await ask("quote", **{**what, "edit": {"speed": 9}})).status_code == 400
            price = (await ask("quote", **what)).json()["price"]
            assert (await ask("convert", **what, price=price + 1)).status_code == 409
            refused = await ask("convert", **what, price=price)
            assert refused.status_code == 403 and refused.json()["write"]
            assert (await ask("convert", **what, price=price)).status_code == 500
            for _ in range(2):  # a second tap changes nothing
                assert (await ask("convert", **what, price=price)).json() == {"ok": True}
        await tools_app.stop()
        assert tools_app.url() == ""
    run(through())
    assert sent[2:] == [(7, "my clip.MP4 → MP4")] and application.update_queue.qsize() == 1
    update = application.update_queue.get_nowait()
    assert update.callback_query.data == "convgo" and update.effective_user.id == 7
    state = user_data[7]["convert"]
    assert state["target_ext"] == "mp4" and state["edit"]["cut"] == (1, 3) and Path(state["paths"][0]).exists()
