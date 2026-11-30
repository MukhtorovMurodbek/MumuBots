"""2026-12-01, from the review of 9875fb2 (a WebM that states no length is measured from its packets).
The length is the span of the packets, not the end of the last one, and ffprobe's output is read line by
line. A header that runs out of time is not read twice. A file with sound only is not offered GIF, WebP or
APNG. A video whose length cannot be read is offered them again, as in 2.2.2, and becomes at most its
first ANIMATION_MAX_SECONDS. A file is measured once, by the menu, and not again by the worker."""
import asyncio
import json
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from PIL import Image

from conftest import ROOT, load

formats = load("convert_bot", "formats")
formats.probe()
convert_utils = load("convert_bot", "convert_utils")
convert_worker = load("convert_bot", "convert_worker")
bot = load("convert_bot", "bot")
cv_i18n = load("convert_bot", "i18n")


def _encoders():
    if shutil.which("ffmpeg") is None:
        return set()
    listing = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return {line.split()[1] for line in listing.splitlines() if len(line.split()) >= 2}


ENCODERS = _encoders()


def needs(*encoders):
    missing = shutil.which("ffprobe") is None or not set(encoders) <= ENCODERS
    return pytest.mark.skipif(missing, reason=f"ffmpeg/ffprobe with {', '.join(encoders)} is not here")


@pytest.fixture(autouse=True)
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

@needs("libvpx-vp9")
def test_a_clip_whose_timestamps_start_late_is_measured_by_its_span(tmp_path, monkeypatch):
    clip = _live_webm(tmp_path / "cut.webm", 3, offset=1000)
    assert _stated(clip) == "N/A"
    length = convert_utils.media_length(clip)
    # Until 2026-12-01: 1003 seconds, the end of the last packet.
    assert 2.9 <= length.seconds <= 3.1 and length.picture is True
    totals = []
    monkeypatch.setattr(convert_utils, "PROGRESS", lambda done, total: totals.append(total))
    gif = _gif(clip, tmp_path, "webm")
    assert totals and all(2.9 <= total <= 3.1 for total in totals)
    assert 40 <= _frames(gif) <= 46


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

@needs("libx264")
@pytest.mark.parametrize("known", [None, 0.5])
def test_a_video_whose_length_cannot_be_trusted_becomes_its_first_seconds(tmp_path, monkeypatch, known):
    # None: nothing could be read, so there is no progress bar; 0.5: the progress bar's run. Either way
    # what is read stops at ANIMATION_MAX_SECONDS.
    monkeypatch.setattr(convert_utils, "ANIMATION_MAX_SECONDS", 1.0)
    monkeypatch.setattr(convert_utils, "_measure", lambda path, deadline: convert_utils.Length(known, True))
    monkeypatch.setattr(convert_utils, "PROGRESS", lambda done, total: None)
    clip = _mp4(tmp_path / "long.mp4", 3)
    gif = _gif(clip, tmp_path, "mp4")
    assert 14 <= _frames(gif) <= 16


# ── measured once ───────────────────────────────────────────────────────────────────────────────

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


def test_the_worker_leaves_out_what_is_not_a_measurement(tmp_path):
    clip = tmp_path / "a.webm"
    clip.write_bytes(b"x")
    for lengths in ([[True, True]], [["3", None]], [[3.0, "yes"]], [[-1.0, True]], [[3.0]], [[3.0, True], [3.0, True]]):
        convert_utils._lengths.clear()
        convert_worker._seed_lengths(convert_utils, {"in_paths": [str(clip)], "lengths": lengths})
        assert convert_utils._lengths == {}, lengths
    convert_worker._seed_lengths(convert_utils, {"in_paths": [str(clip)], "lengths": [[None, None]]})
    assert list(convert_utils._lengths.values()) == [convert_utils.UNMEASURED]


@needs("libx264")
@pytest.mark.parametrize("carried, refused", [([[1000.0, True]], "too long"), ([[None, False]], "sound only")])
def test_the_worker_process_takes_the_menu_s_measurement(tmp_path, carried, refused):
    # A 3-second clip that the menu measured otherwise: the worker refuses it on the menu's word,
    # which shows it did not read the file again.
    clip = _mp4(tmp_path / "in.mp4", 3)
    job = {"in_paths": [str(clip)], "src_ext": "mp4", "target_ext": "gif", "work_dir": str(tmp_path),
           "stem": "carried", "max_pixels": 50_000_000, "max_memory_mb": 0, "lengths": carried}
    done = subprocess.run([sys.executable, "-u", str(ROOT / "main.py"), "--module", "convert_bot.convert_worker",
                           json.dumps(job)], capture_output=True, text=True, timeout=300, cwd=str(ROOT))
    outcome = json.loads([line for line in done.stdout.splitlines() if line.strip()][-1])
    assert not outcome["ok"] and outcome["kind"] == "refused" and refused in outcome["message"], outcome


@needs("libx264")
def test_the_job_carries_the_menu_s_measurement_to_the_worker(tmp_path):
    # The whole way: jobs.Job -> run_worker's payload -> the worker process.
    jobs = load("convert_bot", "jobs")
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


@needs("libx264")
def test_a_video_known_to_be_too_long_is_still_held_back(tmp_path, monkeypatch):
    clip = _mp4(tmp_path / "in.mp4", 3)
    monkeypatch.setattr(convert_utils, "ANIMATION_MAX_SECONDS", 2.0)
    state, replies = _menu(monkeypatch, [clip], "mp4")
    animations = [target for target in convert_utils.ANIMATION_TARGETS if target in formats.targets_for("mp4")]
    assert state["too_long"] == animations and state["no_picture"] == []
    assert _note("animation_too_long_note", [t.upper() for t in animations], seconds=2) in replies[-1]
