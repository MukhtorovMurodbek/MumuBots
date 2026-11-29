"""3.0.0: GIF, WebP and APNG fit inside 480 by 480 and are never enlarged (until then: 480 wide, so a
phone's upright video became 480x853), and a GIF's palette is spent on a pattern that compresses and on
the part of each frame that changed. Reported 2026-11-30: a 2 MB video came back as a 14 MB GIF."""
import shutil
import subprocess

import pytest

from conftest import load

formats = load("convert_bot", "formats")
formats.probe()
convert_utils = load("convert_bot", "convert_utils")

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="ffmpeg is not installed here")

OLD_GIF = "fps=15,scale=480:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse"


def _clip(path, size, seconds=2, grain=10):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"mandelbrot=s={size}:rate=30",
                    "-vf", f"noise=alls={grain}:allf=t+u,format=yuv420p", "-t", str(seconds),
                    "-c:v", "libx264", "-b:v", "3M", str(path)], check=True)
    return path


def _size(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    width, height = out.stdout.strip().split(",")[:2]
    return int(width), int(height)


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
