# Resize/convert arbitrary images into Telegram static-sticker-compliant PNGs.
from io import BytesIO

from PIL import Image

STICKER_SIDE = 512

# Pillow's own guard against decompression bombs.
Image.MAX_IMAGE_PIXELS = 40_000_000


# The picture the way up it was taken, from its EXIF Orientation tag.
def _upright(img):
    try:
        orientation = img.getexif().get(0x0112, 1)
    except Exception:
        return img
    if orientation not in (2, 3, 4, 5, 6, 7, 8):
        return img
    from PIL import ImageOps
    turned = ImageOps.exif_transpose(img)
    if turned is not img:
        img.close()
    return turned


# Blocking (Pillow decodes and resamples in-process).
def to_sticker_png(image_bytes: bytes) -> BytesIO:
    img = Image.open(BytesIO(image_bytes))

    # For a JPEG this asks libjpeg to decode straight to a smaller size, which it can do almost for free. No effect on
    # formats that don't support it.
    img.draft("RGB", (STICKER_SIDE, STICKER_SIDE))

    # A photo sent as a file keeps its rotation in a tag, which Pillow does not apply.
    img = _upright(img)

    w, h = img.size
    if w >= h:
        new_w = STICKER_SIDE
        new_h = max(1, round(h * STICKER_SIDE / w))
    else:
        new_h = STICKER_SIDE
        new_w = max(1, round(w * STICKER_SIDE / h))

    img = img.resize((new_w, new_h), Image.LANCZOS)
    if img.mode != "RGBA":
        img = img.convert("RGBA")

    out = BytesIO()
    img.save(out, format="PNG")
    img.close()
    out.seek(0)
    out.name = "sticker.png"
    return out
