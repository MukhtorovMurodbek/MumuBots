"""3.0.0: GIF, WebP and APNG fit inside 480 by 480 and are never enlarged (until then: 480 wide, so a
phone's upright video became 480x853), and a GIF's palette is spent on a pattern that compresses and on
the part of each frame that changed. Reported 2026-11-30: a 2 MB video came back as a 14 MB GIF."""
import shutil
import subprocess

import pytest
from PIL import Image

from conftest import load

formats = load("convert_bot", "formats")
formats.probe()
convert_utils = load("convert_bot", "convert_utils")

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed here")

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


@pytest.mark.parametrize("target", ["gif", "webp", "apng"])
def test_an_upright_phone_video_fits_the_box(tmp_path, target):
    src = _clip(tmp_path / "upright.mp4", "720x1280", seconds=1)
    width, height = _size(_convert(src, target, tmp_path))
    assert (width, height) == (270, 480)


@pytest.mark.parametrize("target", ["gif", "webp", "apng"])
def test_a_sideways_video_is_as_before_and_a_small_one_is_not_enlarged(tmp_path, target):
    wide = _clip(tmp_path / "wide.mp4", "1280x720", seconds=1)
    assert _size(_convert(wide, target, tmp_path)) == (480, 270)
    small = _clip(tmp_path / "small.mp4", "320x180", seconds=1)
    work = tmp_path / "small"
    work.mkdir()
    assert _size(convert_utils.convert([small], "mp4", target, work, "converted").path) == (320, 180)


def test_the_gif_is_far_smaller_than_before(tmp_path):
    src = _clip(tmp_path / "upright.mp4", "720x1280", seconds=2)
    new = _convert(src, "gif", tmp_path).stat().st_size
    old_path = tmp_path / "old.gif"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", OLD_GIF, "-loop", "0", str(old_path)],
                   check=True)
    assert new < old_path.stat().st_size / 2.5


def test_hdr_tonemapping_still_lands_between_the_scale_and_the_palette():
    args = convert_utils._tonemapped(convert_utils._FFMPEG_ARGS["gif"], "gif")
    chain = args[args.index("-vf") + 1]
    assert chain.startswith(convert_utils._ANIMATED_SCALE + "," + convert_utils._TONEMAP + ",")
    assert chain.endswith(convert_utils._GIF_PALETTE)


def test_the_quote_expects_a_smaller_gif():
    assert convert_utils.estimate_output_bytes("mp4", "gif", 2_000_000) == 6_000_000


def _has_vp9():
    if shutil.which("ffprobe") is None:
        return False
    listing = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return any(line.split()[1:2] == ["libvpx-vp9"] for line in listing.splitlines())


needs_vp9 = pytest.mark.skipif(not _has_vp9(), reason="ffprobe or ffmpeg's libvpx-vp9 is not installed here")


def _live_webm(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=360x640:rate=30",
                    "-t", str(seconds), "-c:v", "libvpx-vp9", "-b:v", "300k", "-deadline", "realtime",
                    "-f", "webm", "-live", "1", str(path)], check=True)
    return path


@needs_vp9
def test_a_webm_without_a_stated_length_is_measured(tmp_path):
    """A browser's recording (MediaRecorder) states no duration; 2.2.2 still made a GIF of it."""
    clip = _live_webm(tmp_path / "recorded.webm", 3)
    stated = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                             str(clip)], capture_output=True, text=True).stdout.strip()
    assert stated == "N/A"
    assert 2.9 <= convert_utils.animation_seconds([clip]) <= 3.1
    work = tmp_path / "gif"
    work.mkdir()
    gif = convert_utils.convert([clip], "webm", "gif", work, "converted").path
    assert _size(gif) == (270, 480)


@needs_vp9
def test_a_long_webm_without_a_stated_length_is_still_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_utils, "ANIMATION_MAX_SECONDS", 2.0)
    clip = _live_webm(tmp_path / "recorded.webm", 3)
    work = tmp_path / "gif"
    work.mkdir()
    with pytest.raises(convert_utils.ConversionError, match="too long to become an animation"):
        convert_utils.convert([clip], "webm", "gif", work, "converted")
