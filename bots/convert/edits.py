# What can be done to a file on its way to the new format: a part of it, a quarter turn, a crop, another speed, no sound.
# Chosen on the tools page (tools_app.py), checked here, and applied in the worker (convert_utils.py).
import math
from typing import NamedTuple

import formats

SPEEDS = (0.5, 1.0, 1.5, 2.0, 4.0)
SHORTEST_S = 0.1
SMALLEST_SIDE = 0.02


class Edit(NamedTuple):
    cut: "tuple[float, float] | None" = None
    # quarter turns, clockwise
    turn: int = 0
    # left, top, width and height as parts of the turned picture
    crop: "tuple[float, float, float, float] | None" = None
    speed: float = 1.0
    mute: bool = False

    # How long the result plays, from the length of the file.
    def seconds(self, whole: "float | None") -> "float | None":
        part = self.cut[1] - self.cut[0] if self.cut else whole
        return part / self.speed if part else None

    # The size of a picture this wide and high once turned and cropped.
    def size(self, width: int, height: int) -> "tuple[int, int]":
        if self.turn % 2:
            width, height = height, width
        if self.crop:
            width, height = max(1, round(width * self.crop[2])), max(1, round(height * self.crop[3]))
        return width, height


NONE = Edit()


# Which kind of editing a file takes, or None: a camera's raw photo and an SVG are only converted, and ffmpeg cannot
# read a moving WebP.
def kind_of(src_ext: str, animated: "bool | None" = None) -> "str | None":
    kind = formats.category_of(src_ext, animated)
    if kind == formats.IMAGE:
        return None if src_ext in formats.RAW_FORMATS or src_ext == "svg" else kind
    if kind == formats.VIDEO:
        return None if src_ext == "webp" else kind
    return kind if kind == formats.AUDIO else None


# Whether an edited file of this kind can be written as `target`. The file's own format counts too.
def writes(kind: "str | None", target: str) -> bool:
    import convert_utils
    if kind == formats.IMAGE:
        return target == "pdf" or target in convert_utils.WRITABLE_IMAGES
    return kind in (formats.VIDEO, formats.AUDIO) and target in convert_utils.WRITABLE_MEDIA


# A page's {"cut", "turn", "crop", "speed", "mute"} as an Edit, or ValueError. `whole`: the file's length, if known.
def read(sent, kind: "str | None", whole: "float | None" = None) -> Edit:
    if not sent:
        return NONE
    try:
        cut, crop = sent.get("cut"), sent.get("crop")
        turn, speed, mute = int(sent.get("turn") or 0) % 4, float(sent.get("speed") or 1), sent.get("mute") is True
        if cut is not None:
            start, end = (round(float(at), 2) for at in cut)
            if whole:
                end = min(end, whole)
            if not (math.isfinite(start) and math.isfinite(end) and 0 <= start and end - start >= SHORTEST_S - 0.01):
                raise ValueError("cut")
            cut = None if whole and start == 0 and end >= whole - 0.02 else (start, end)
        if crop is not None:
            x, y, width, height = (round(float(part), 5) for part in crop)
            if not (0 <= x and 0 <= y and width >= SMALLEST_SIDE and height >= SMALLEST_SIDE
                    and x + width <= 1.0001 and y + height <= 1.0001):
                raise ValueError("crop")
            crop = None if width > 0.999 and height > 0.999 else (x, y, min(width, 1 - x), min(height, 1 - y))
    except (AttributeError, TypeError, OverflowError) as exc:
        raise ValueError(str(exc)) from None
    if speed not in SPEEDS:
        raise ValueError("speed")
    edit = Edit(cut, turn, crop, speed, mute)
    moving, seen = kind in (formats.VIDEO, formats.AUDIO), kind in (formats.VIDEO, formats.IMAGE)
    if ((cut or speed != 1) and not moving) or ((turn or crop) and not seen) or (mute and kind != formats.VIDEO):
        raise ValueError("not for this kind of file")
    return edit


# ---- applying it ----
# ffmpeg's arguments with the edit in front of the filters they already have.
def ffmpeg_args(args: list, edit: Edit, target_ext: str) -> list:
    args, chain = list(args), []
    if "-vn" not in args:
        chain += ["transpose=clock"] * edit.turn if edit.turn < 3 else ["transpose=cclock"]
        if edit.crop:
            x, y, width, height = edit.crop
            chain.append(f"crop=iw*{width:g}:ih*{height:g}:iw*{x:g}:ih*{y:g}")
        if edit.speed != 1:
            chain.append(f"setpts=PTS/{edit.speed:g}")
        if edit.speed > 1:
            # Not two to four times the frames a second as well.
            chain.append("fps='min(source_fps,60)'")
    if chain and "-vf" in args:
        at = args.index("-vf") + 1
        args[at] = ",".join([*chain, args[at]])
    elif chain:
        args += ["-vf", ",".join(chain)]
    if edit.cut or edit.speed != 1:
        # Subtitles keep their old times.
        args.append("-sn")
    if edit.mute and "-vn" not in args and "-an" not in args:
        args.append("-an")
    elif edit.speed != 1 and "-an" not in args and target_ext != "gif":
        # atempo is at its best between half and twice.
        args += ["-af", "atempo=2,atempo=2" if edit.speed == 4 else f"atempo={edit.speed:g}"]
    return args


# The same on a Pillow picture.
def picture(img, edit: Edit):
    from PIL import Image
    if edit.turn:
        img = img.transpose((None, Image.Transpose.ROTATE_270, Image.Transpose.ROTATE_180,
                             Image.Transpose.ROTATE_90)[edit.turn])
    if edit.crop:
        x, y, _, _ = edit.crop
        width, height = Edit(crop=edit.crop).size(*img.size)
        left, top = min(round(img.width * x), img.width - width), min(round(img.height * y), img.height - height)
        img = img.crop((left, top, left + width, top + height))
    return img
