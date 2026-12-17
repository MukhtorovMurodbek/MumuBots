# What this bot converts, what it converts it to, and what this particular
# host can actually do.
#
# Three things live here and nothing else -- no conversion code, no Telegram,
# no database. `convert_utils.py` and the two `*_convert.py` modules do the
# work; `bot.py` builds the buttons; this file is the single place that answers
# "is .heic a thing the bot takes, and if so what can it become".
#
# ## Why the answer is not a constant
#
# Every backend past Pillow is optional. `pymupdf` is what reads a PDF or an
# EPUB, `pillow-heif` is what reads an iPhone photo, `openpyxl` is what reads a
# spreadsheet, and ffmpeg is a system binary that may be built without the
# encoder a particular target needs. Any of them can be missing -- on a
# developer's laptop, on a host whose build failed halfway, on a slimmer image
# somebody deploys later.
#
# A bot that advertised a format it could not produce would take somebody's
# Stars and hand back an exception, so the matrix below is **declared in full
# and then filtered by what imports**. `probe()` runs once at startup and the
# menu, `/formats`, and the invoice all read the filtered view. Nothing that
# cannot run is ever offered, and nothing has to be edited to say so.
#
# ## The shape of the matrix
#
# A file has an **extension**, which normalises to a **format** (`.jpeg` and
# `.jfif` are both `jpg`), which belongs to a **category** (image, video,
# audio, document, data, subtitle). Targets are looked up per format first and
# per category second, because within one category the answers genuinely
# differ: an EPUB converts to a PDF and a PDF does not convert to an EPUB.
from __future__ import annotations

import importlib.util
import logging
import os
import shutil
import subprocess

logger = logging.getLogger(__name__)


IMAGE = "image"
VIDEO = "video"
AUDIO = "audio"
DOCUMENT = "document"
DATA = "data"
SUBTITLE = "subtitle"
ARCHIVE = "archive"
PRESENTATION = "presentation"

CATEGORIES = (IMAGE, VIDEO, AUDIO, DOCUMENT, PRESENTATION, DATA, SUBTITLE, ARCHIVE)


ALIASES = {
    "jpeg": "jpg", "jpe": "jpg", "jfif": "jpg",
    "tif": "tiff",
    "dib": "bmp",
    "j2c": "jp2", "jpf": "jp2", "jpx": "jp2",
    "pgm": "ppm", "pbm": "ppm", "pnm": "ppm",
    "yml": "yaml",
    "markdown": "md", "mdown": "md",
    "htm": "html", "xhtml": "html",
    "ssa": "ass",
    "oga": "ogg",
    "mpeg": "mpg", "m2v": "mpg",
    "mts": "m2ts",
    "aif": "aiff", "aifc": "aiff",
    "text": "txt",
    "tbz": "tbz2", "tb2": "tbz2", "taz": "tgz",
    # ---- Categories ----
    # Seven, and they are user-visible: /formats has a button per category and the
    # conversion menu groups by them. Vector graphics (svg) live in `image`
    # deliberately -- svg answers the same question a png does ("a picture"), and
    # splitting it out would give /formats a category with one member in it.
    #
    # ---- Extensions in, formats out ----
    # ALIASES collapses the spellings of one format onto one name. It runs before
    # anything else looks at an extension, so the rest of this file -- and every
    # TARGETS list, every button, every price line -- deals in one spelling per
    # format. `.jpeg` and `.jpg` must not be offered as two separate targets.
    #
    # A slide show is the same file as its deck; PowerPoint only opens it differently.
    "pps": "ppt", "ppsx": "pptx", "pptm": "pptx",
}

# An archive's name ends in two extensions, and only the pair says what it is:
# `photos.tar.gz` is not "a .gz". ConvertBot names them by the one-word form
# (tgz, tbz2, txz) because every format name here is a single plain word that
# ends up in a file name and a callback -- see tests/test_untrusted_names.py.
COMPOUND_EXTENSIONS = (("tar.gz", "tgz"), ("tar.bz2", "tbz2"), ("tar.xz", "txz"))


# `photos.TAR.GZ` -> `tgz`; None when the name does not end in one.
def compound_extension(filename: "str | None") -> "str | None":
    lowered = (filename or "").lower()
    for ending, name in COMPOUND_EXTENSIONS:
        if lowered.endswith("." + ending):
            return name
    return None


# Camera RAW, which is a picture to the person who sent it and arrives with an
# extension of the maker's choosing. All of them are `image` sources and share
# one list of targets (TARGETS_BY_FORMAT): see raw_convert.py.
RAW_FORMATS = ("dng", "cr2", "cr3", "nef", "arw", "raf", "orf", "rw2")

# What each category takes IN. Not the same as what it puts out: this bot
# reads a .psd and a .mobi and writes neither, which is the normal shape of
# a converter -- reading a format is somebody else's library problem and
# writing one is a design decision.
SOURCES = {
    IMAGE: (
        "png", "jpg", "webp", "bmp", "tiff", "ico", "cur",
        "heic", "heif", "avif", "jp2", "psd", "tga", "pcx", "dds",
        "ppm", "sgi", "xbm", "xpm", "icns", "qoi", "blp", "im", "svg",
        *RAW_FORMATS,
    ),
    VIDEO: (
        "mp4", "mov", "m4v", "avi", "webm", "mkv", "flv", "wmv",
        "ts", "m2ts", "mpg", "3gp", "ogv", "asf", "gif", "apng",
    ),
    AUDIO: (
        "mp3", "wav", "ogg", "opus", "m4a", "aac", "flac", "aiff",
        "wma", "amr", "ac3", "mp2", "au", "caf", "w64", "voc",
    ),
    DOCUMENT: (
        "pdf", "docx", "doc", "odt", "rtf", "epub", "mobi", "fb2", "cbz", "xps", "md",
        "txt", "html",
    ),
    PRESENTATION: ("pptx", "ppt", "odp"),
    DATA: ("csv", "tsv", "json", "yaml", "xlsx", "xls", "ods", "xml"),
    SUBTITLE: ("srt", "vtt", "ass"),
    # tgz, tbz2 and txz are .tar.gz, .tar.bz2 and .tar.xz -- see
    # COMPOUND_EXTENSIONS. RAR is read and never written: the format's own
    # tools are not free software and nobody needs a RAR made for them.
    ARCHIVE: ("zip", "tar", "tgz", "tbz2", "txz", "7z", "rar"),
}

# The reverse index, built once.
CATEGORY_OF: dict[str, str] = {}
for _category, _exts in SOURCES.items():
    for _ext in _exts:
        CATEGORY_OF.setdefault(_ext, _category)

# GIF, WEBP and APNG are each two different files wearing one extension: a
# single frame, which is a picture, and an animation, which is a video with no
# sound. Guessing from the extension is wrong in both directions and both
# wrong answers are bad ones -- offering PNG for a five-second animation
# throws away every frame but the first, silently, and refusing PDF for a
# one-frame GIF withholds a conversion that would have worked.
#
# So the file is asked instead. `convert_utils.gif_is_animated()` reads the
# header (cheap: Pillow does not decode the frames) and the answer is passed
# to `category_of()` and `targets_for()` as `animated=`. GIF_IS_VIDEO is only
# the fallback for when nobody looked, and it points at the safe direction:
# keeping frames that turn out not to exist costs nothing, losing frames that
# do costs the whole file.
ANIMATED_CAPABLE = ("gif", "webp", "apng")
GIF_IS_VIDEO = True

# What an animation converts to, whichever of the three it arrived as. PNG and
# JPG are on it deliberately -- "just the picture" is a real request,
# and ffmpeg answers it with the first frame.
ANIMATED_TARGETS = ("mp4", "webm", "gif", "webp", "apng", "mkv", "mov", "png", "jpg")


TARGETS_BY_CATEGORY = {
    # ---- What converts to what ----
    # Order is the order the buttons appear in, and it is by demand rather than
    # alphabetical: whatever most people came for is first, and POPULAR_COUNT
    # below cuts each list where the rest stops being worth a first screen.
    #
    # The last two read the text in the picture (ocr_convert.py): they are
    # past POPULAR_COUNT, so they sit in "More formats", and they are only
    # offered where the host has the language data (the "ocr" requirement).
    IMAGE: (
        "png", "jpg", "webp", "pdf", "ico", "tiff",
        "bmp", "gif", "avif", "heic", "jp2", "tga", "ppm", "qoi", "icns",
        "txt", "ocrpdf",
    ),
    VIDEO: (
        "mp4", "webm", "gif", "mp3", "mkv", "mov",
        "avi", "webp", "apng", "m4a", "aac", "ogg", "opus", "wav", "flac",
    ),
    AUDIO: (
        "mp3", "m4a", "ogg", "wav", "flac", "opus",
        "aac", "aiff", "wma", "ac3",
    ),
    DATA: (
        "json", "csv", "xlsx", "yaml", "md", "html",
        "tsv", "pdf", "txt",
    ),
    SUBTITLE: ("srt", "vtt", "ass", "txt"),
    # ZIP first: it is what a phone can open, which is most of why anybody
    # sends an archive here. RAR is a source only, so it is not in this list.
    ARCHIVE: ("zip", "7z", "tgz", "tar", "txz", "tbz2"),
    # Slides (LibreOffice Impress): the decks to each other, PDF to hand in, a picture per slide,
    # or the words alone.
    PRESENTATION: ("pdf", "pptx", "ppt", "odp", "png", "jpg", "txt"),
# DOCUMENT has no category-wide answer worth having: see below.
}

# The per-format overrides, which for documents *are* the rule. A PDF and an
# EPUB are both documents and share almost no targets: one is a finished
# page, the other is reflowable text, and the arrow between them only points
# one way.
TARGETS_BY_FORMAT = {
    # pptx/odp: editable slides through LibreOffice's PDF import (FORMAT_NEEDS / TARGET_NEEDS).
    # xlsx/xls (3.0.0): the PDF's tables as a spreadsheet (doc_convert.py, "PDF tables to a spreadsheet").
    # XLSX is third, so it is among the first six buttons; searchable PDF (ocrpdf) moved to "More formats"
    # with it, as PDF to Excel is asked for far more often. XLS, the old format, is last.
    "pdf": ("docx", "pptx", "xlsx", "png", "jpg", "txt", "ocrpdf", "html", "webp", "svg", "tiff", "odp", "xls"),
    "epub": ("pdf", "docx", "txt", "html", "png", "jpg"),
    "mobi": ("pdf", "docx", "txt", "html", "png", "jpg"),
    "fb2": ("pdf", "docx", "txt", "html", "png", "jpg"),
    "xps": ("pdf", "docx", "txt", "html", "png", "jpg"),
    "cbz": ("pdf", "png", "jpg"),
    # Word and OpenDocument text through LibreOffice (2.1.7); docx to md/html keeps mammoth.
    "docx": ("pdf", "odt", "doc", "html", "md", "txt", "rtf", "png", "jpg"),
    "doc": ("pdf", "docx", "odt", "txt", "rtf", "html", "png", "jpg"),
    "odt": ("pdf", "docx", "doc", "txt", "rtf", "html", "png", "jpg"),
    "rtf": ("pdf", "docx", "doc", "odt", "txt", "html"),
    "xlsx": ("json", "csv", "ods", "xls", "yaml", "md", "html", "tsv", "pdf", "txt"),
    "xls": ("xlsx", "csv", "ods", "pdf", "json", "html", "md", "yaml", "tsv", "txt"),
    "ods": ("xlsx", "csv", "xls", "pdf", "json", "html", "md", "yaml", "tsv", "txt"),
    "md": ("pdf", "docx", "html", "txt"),
    "html": ("pdf", "docx", "txt", "png", "jpg"),
    "txt": ("pdf", "docx", "html"),
    # An SVG is a picture, so it sits in the image category, but it is drawn
    # by the PDF engine rather than by Pillow, and it has no business being
    # offered "convert to ICO at whatever size is guessed".
    "svg": ("png", "pdf", "jpg", "webp"),
    # A raw photo is developed into a picture; there is no PDF of one, and no
    # ICO of a 24-megapixel negative. TIFF is 16 bits per channel, for editing.
    **{raw: ("jpg", "png", "webp", "avif", "heic", "tiff") for raw in RAW_FORMATS},
    # An animated source keeps its frames. A still target here would quietly
    # discard all but the first, which is the one mistake that looks like it
    # worked.
    "gif": ("mp4", "webm", "webp", "apng", "png", "jpg"),
    "apng": ("gif", "mp4", "webm", "webp", "png"),
    # Lossless in, lossless out first: somebody sending a FLAC is usually not
    # looking for a 128 kbps MP3.
    "flac": ("wav", "aiff", "mp3", "m4a", "ogg", "opus", "aac"),
    "wav": ("mp3", "flac", "m4a", "ogg", "opus", "aiff", "aac"),
    "xml": ("json", "yaml", "md", "html", "txt", "pdf"),
}

# What each format shows before "More formats". Six is what fits two rows of
# three on a phone without the message itself scrolling, and the seventh
# onwards is where the tail of every list starts.
POPULAR_COUNT = 6


FORMAT_NEEDS = {
    "heic": ("heif",), "heif": ("heif",),
    "avif": ("avif",),
    "jp2": ("jp2",),
    "pdf": ("mupdf",), "svg": ("mupdf",),
    "epub": ("mupdf",), "mobi": ("mupdf",), "fb2": ("mupdf",),
    "cbz": ("mupdf",), "xps": ("mupdf",),
    "docx": ("mammoth",),
    "md": ("markdown",),
    "html": ("mupdf",),
    "xlsx": ("openpyxl",),
    "yaml": ("yaml",),
    "xml": ("xml",),
    "7z": ("bsdtar",), "rar": ("bsdtar",),
    **{raw: ("rawpy",) for raw in RAW_FORMATS},
    # ---- What each format needs to exist at all ----
    # The keys are requirement names; probe() fills in which ones are met.
    #
    # heif      pillow-heif, for HEIC/HEIF -- which is what an iPhone photo is.
    # avif      AVIF, native in Pillow 11+ and via pillow-heif before that.
    # jp2       JPEG 2000, which needs Pillow built against OpenJPEG.
    # mupdf     PyMuPDF: PDF, EPUB, MOBI, FB2, CBZ, XPS, SVG, and HTML or text
    #           rendered onto a page.
    # mammoth   .docx to semantic HTML, which mupdf then renders. Reading a
    #           .docx, not writing one.
    # pydocx    python-docx, which is what *writes* a .docx. A different
    #           library from mammoth and a different direction -- which is why
    #           DOCX appears in TARGET_NEEDS as well as in FORMAT_NEEDS.
    # markdown  Markdown to HTML, likewise.
    # openpyxl  .xlsx.
    # yaml      PyYAML.
    # xml       defusedxml -- the *safe* XML parser, and the only one this bot
    #           will point at a stranger's file. See data_convert.py.
    # ffmpeg    the binary, on PATH, with the encoder the target needs.
    # rawpy     LibRaw, which develops a camera raw photo (and brings numpy).
    # bsdtar    libarchive's tar: reads 7z and RAR, writes 7z. ZIP and TAR are
    #           Python's own and need nothing.
    # ocr       text recognition (ocr_convert.py): PyMuPDF, whose MuPDF links the
    #           Tesseract engine (`Pixmap.pdfocr_tobytes`), and the language data
    #           in TESSDATA_PREFIX. There is no tesseract binary to look for.
    #           Without it no OCR target is offered, and a PDF of scanned pages
    #           is refused as before.
    #
    # Pillow itself is a hard dependency: without it the bot does not import, so
    # it is not listed against anything.
    #
    # A format needs the same thing whichever side of the arrow it is on, with
    # one exception -- TARGET_NEEDS below.
    #
    # A pseudo-target (the searchable PDF; its file is `<name>.pdf`): never a
    # source, so this is only ever read for the target side.
    "ocrpdf": ("ocr",),

    **{office: ("office",) for office in ("pptx", "ppt", "odp", "doc", "odt", "rtf", "xls", "ods")},
}

# The one place a format's requirement depends on which side it is on. Every
# still image Pillow can open, it can also write straight into a PDF page --
# no PDF engine involved, because there is no PDF being *read*. Without this
# override, a host with no PyMuPDF would refuse the single most asked-for
# conversion in the bot for no reason at all.
TARGET_NEEDS = {
    (IMAGE, "pdf"): (),
    # Reading a .docx is mammoth's job; writing one is python-docx's, and the
    # text to put in it comes from the PDF engine. A host with mammoth and no
    # python-docx reads .docx files and does not offer DOCX as a target, which
    # is exactly what this table is for.
    (DOCUMENT, "docx"): ("pydocx", "mupdf"),
    # The words in a picture come from the text recognition; the words in a
    # PDF (FORMAT_NEEDS has no "txt" entry) come from the PDF engine alone,
    # which is why a scanned PDF still converts to TXT where there is no OCR.
    (IMAGE, "txt"): ("ocr",),

    # A PDF opened as slides needs LibreOffice's PDF import as well.
    (DOCUMENT, "pptx"): ("office", "pdfimport"),
    (DOCUMENT, "odp"): ("office", "pdfimport"),
    (DOCUMENT, "xlsx"): ("mupdf", "openpyxl"),
    (DOCUMENT, "xls"): ("mupdf", "openpyxl", "office"),
}

# Formats that are only reachable through ffmpeg, and the encoder each one
# needs. nixpkgs' ffmpeg carries all of these, but a leaner build somewhere
# else may not, and "Unknown encoder 'libopus'" is not a message any user
# should have to read. Probed once, at startup, from `ffmpeg -encoders`.
ENCODERS = {
    "mp4": "libx264", "mkv": "libx264", "mov": "libx264", "avi": "libx264",
    "webm": "libvpx-vp9",
    "gif": "gif", "apng": "apng", "webp": "libwebp",
    "mp3": "libmp3lame", "ogg": "libvorbis", "opus": "libopus",
    "m4a": "aac", "aac": "aac", "flac": "flac", "wav": "pcm_s16le",
    "aiff": "pcm_s16be", "wma": "wmav2", "ac3": "ac3",
    "srt": "srt", "vtt": "webvtt", "ass": "ass",
}

# Which categories go through ffmpeg at all. A format named in ENCODERS is
# still Pillow's job when the source is a still image -- webp and gif are in
# both worlds.
FFMPEG_CATEGORIES = (VIDEO, AUDIO, SUBTITLE)


_MET: set[str] = set()
_ENCODERS_PRESENT: set[str] = set()
_PROBED = False


def _module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _pillow_feature(name: str) -> bool:
    try:
        from PIL import features
        return bool(features.check(name))
    except Exception:
        return False


# ---- What this host turned out to have ----
#
# libarchive's tar, which reads 7z and RAR and writes 7z: `bsdtar` where it
# is installed as that (Debian's libarchive-tools), and on Windows the
# system's own tar.exe, which is the same program. CBOT_BSDTAR names one
# explicitly. GNU tar is not it, and is never mistaken for it.
def bsdtar_path() -> "str | None":
    explicit = os.environ.get("CBOT_BSDTAR")
    if explicit and os.path.isfile(explicit):
        return explicit
    found = shutil.which("bsdtar")
    if found:
        return found
    if os.name == "nt":
        candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe")
        if os.path.isfile(candidate):
            return candidate
    return None


# The encoder names this ffmpeg was built with.
#
# One subprocess, once, at startup. If it fails -- no ffmpeg, a build with
# no `-encoders`, a host that took too long -- the answer is the empty set,
# which turns every ffmpeg target off rather than promising one.
def _ffmpeg_encoders() -> set[str]:
    if not shutil.which("ffmpeg"):
        return set()
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=20,
        )
    except Exception:
        logger.warning("Could not ask ffmpeg what it can encode; ffmpeg targets are off.")
        return set()
    names = set()
    for line in proc.stdout.splitlines():
        parts = line.split()
        # Every entry is "FLAGS name description"; the header lines above the
        # separator have no six-character flag field to match.
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return names


# Whether text can be recognised here: PyMuPDF with Tesseract in it, and the
# language data on disk (ocr_convert.available). Imported here, not above:
# ocr_convert imports convert_utils, which imports this module.
def _ocr_available() -> bool:
    try:
        import ocr_convert
        return bool(ocr_convert.available())
    except Exception:
        logger.debug("Text recognition is not available", exc_info=True)
        return False


# Work out what this host can do. Idempotent; called once from main().
def probe() -> set[str]:
    global _PROBED, _MET, _ENCODERS_PRESENT
    found = set()
    if _module("pillow_heif"):
        found.add("heif")
    if _pillow_feature("avif") or _module("pillow_heif"):
        found.add("avif")
    if _pillow_feature("jpg_2000"):
        found.add("jp2")
    for requirement, module in (
        ("mupdf", "pymupdf"), ("mammoth", "mammoth"), ("markdown", "markdown"),
        ("openpyxl", "openpyxl"), ("yaml", "yaml"), ("xml", "defusedxml"),
        ("pydocx", "docx"), ("rawpy", "rawpy"),
    ):
        if _module(module):
            found.add(requirement)
    if bsdtar_path():
        found.add("bsdtar")
    if _ocr_available():
        found.add("ocr")
    try:
        import office_convert
        if office_convert.soffice_path():
            found.add("office")
            if office_convert.has_pdf_import():
                found.add("pdfimport")
    except Exception:
        logger.debug("LibreOffice could not be looked for", exc_info=True)
    _ENCODERS_PRESENT = _ffmpeg_encoders()
    if _ENCODERS_PRESENT:
        found.add("ffmpeg")
    _MET = found
    _PROBED = True
    logger.info(
        "Converters available: %s; %d ffmpeg encoders.",
        ", ".join(sorted(found)) or "Pillow only", len(_ENCODERS_PRESENT),
    )
    absent = [name for name in ("mupdf", "heif", "openpyxl", "yaml", "markdown", "mammoth",
                                "pydocx", "bsdtar", "rawpy", "ocr", "office")
              if name not in found]
    if absent:
        logger.warning(
            "Not installed, so those formats are not offered: %s. "
            "pip install -r requirements.txt (LibreOffice: the Dockerfile) puts them back.", ", ".join(absent),
        )
    return found


def _ensure_probed() -> None:
    if not _PROBED:
        probe()


def met(requirement: str) -> bool:
    _ensure_probed()
    return requirement in _MET


def _needs_are_met(needs) -> bool:
    _ensure_probed()
    return all(need in _MET for need in needs)


# True unless ffmpeg is the one who would have to write this and cannot.
def _encoder_ok(category: str, target: str) -> bool:
    if category not in FFMPEG_CATEGORIES:
        return True
    encoder = ENCODERS.get(target)
    if encoder is None:
        # written by Python, not by ffmpeg (e.g. txt)
        return True
    return encoder in _ENCODERS_PRESENT


# ---- The questions the rest of the bot asks ----
#
# `.JPEG` -> `jpg`. The only way an extension should ever enter.
def normalise(ext: str | None) -> str:
    if not ext:
        return ""
    ext = ext.lower().lstrip(".").strip()
    return ALIASES.get(ext, ext)


# Which category a source file belongs to, or None if it is not one the bot reads.
#
# `animated` is the answer for the three extensions that can be either; pass
# it whenever the file is on disk to be looked at. Without it a GIF is
# answered as video and a WEBP as an image, which are the defaults that lose
# the least when they are wrong.
def category_of(ext: str, animated: bool | None = None) -> str | None:
    ext = normalise(ext)
    if ext in ANIMATED_CAPABLE and animated is not None:
        return VIDEO if animated else IMAGE
    if ext == "gif":
        return VIDEO if GIF_IS_VIDEO else IMAGE
    return CATEGORY_OF.get(ext)


def is_supported_source(ext: str) -> bool:
    ext = normalise(ext)
    if category_of(ext) is None:
        return False
    return _needs_are_met(FORMAT_NEEDS.get(ext, ()))


# Everything this format converts to on a host that has everything.
#
# The unfiltered view: what the tests check, and what nothing user-facing
# should use.
def declared_targets(ext: str, animated: bool | None = None) -> tuple[str, ...]:
    ext = normalise(ext)
    if ext in ANIMATED_CAPABLE and animated is not None:
        listed = ANIMATED_TARGETS if animated else TARGETS_BY_CATEGORY[IMAGE]
    else:
        listed = TARGETS_BY_FORMAT.get(ext)
        if listed is None:
            listed = TARGETS_BY_CATEGORY.get(category_of(ext), ())
    return tuple(target for target in listed if target != ext)


# Everything this format converts to *here*. What the buttons are built
# from, and the list a chosen format is checked against before anything
# runs.
def targets_for(ext: str, animated: bool | None = None) -> list[str]:
    ext = normalise(ext)
    category = category_of(ext, animated)
    if category is None or not is_supported_source(ext):
        return []
    out = []
    for target in declared_targets(ext, animated):
        needs = TARGET_NEEDS.get((category, target), FORMAT_NEEDS.get(target, ()))
        if _needs_are_met(needs) and _encoder_ok(category, target):
            out.append(target)
    return out


# The first screenful. A short list stays whole -- there is no point in
# hiding two buttons behind a button.
def popular_targets(ext: str, animated: bool | None = None) -> list[str]:
    targets = targets_for(ext, animated)
    if len(targets) <= POPULAR_COUNT + 2:
        return targets
    return targets[:POPULAR_COUNT]


# Every extension of this category this host can read, in the order it
# is declared -- which is roughly by how common it is.
def supported_sources(category: str) -> list[str]:
    return [ext for ext in SOURCES.get(category, ())
            if category_of(ext) == category and is_supported_source(ext)]


# Every format this host can write, for sources of this category.
#
# In the category's own declared order first, so that /formats reads by
# demand like the buttons do, and anything a single format adds on its own
# (an EPUB's PDF, a GIF's MP4) after it.
def supported_targets(category: str) -> list[str]:
    seen = []
    for source in supported_sources(category):
        for target in targets_for(source):
            if target not in seen:
                seen.append(target)
    declared = [target for target in TARGETS_BY_CATEGORY.get(category, ()) if target in seen]
    return declared + [target for target in seen if target not in declared]


# (formats in, formats out, source-to-target pairs) -- for /formats,
# which should not contain a number somebody has to remember to update.
def counts() -> tuple[int, int, int]:
    sources, targets, pairs = set(), set(), 0
    for category in CATEGORIES:
        for source in supported_sources(category):
            available = targets_for(source)
            if not available:
                continue
            sources.add(source)
            targets.update(available)
            pairs += len(available)
    return len(sources), len(targets), pairs


# `png`, `.PNG`, `png file`, `image/png` -> `png`, when it is known.
#
# Used by `/formats <thing>` and by the catch-all handler, so that somebody
# who just types "heic" at the bot gets an answer rather than a form letter.
def find_format(text: str) -> str | None:
    if not text:
        return None
    word = text.strip().lower().rsplit("/", 1)[-1].strip().lstrip(".")
    word = word.split()[0] if word.split() else ""
    word = normalise(word)
    return word if word in CATEGORY_OF else None


MAX_PAGES = int(os.environ.get("CONVERT_MAX_PAGES") or 200)
MAX_ROWS = int(os.environ.get("CONVERT_MAX_ROWS") or 100_000)
MAX_CELLS = int(os.environ.get("CONVERT_MAX_CELLS") or 2_000_000)
# ---- What a conversion is allowed to cost in work rather than in bytes ----
# The price is calculated from the file size, and size is a poor proxy for
# work here in a way it was not when this bot only did images and ffmpeg: a
# 900 KB PDF can be four hundred pages, and rendering all of them is minutes
# of CPU sold for the free tier. These are the ceilings that stop the gap
# between "small file" and "small job" from becoming everybody else's
# problem, and they are the reason the pricing model did not have to change.
#
# The largest a single page may be once it is drawn as a picture, in
# megapixels. A page's size is written into the file, so a 500-byte PDF can
# ask for one nine thousand points on a side -- 350 megapixels, and a gigabyte
# to draw, which MuPDF does without complaint and a 1 GB container does not
# survive (measured 2026-09-29; MuPDF refuses from about 9,500 points). 100 is
# 66 by 66 inches at the 150 dpi pages are drawn at; an A0 poster is 35.
MAX_PAGE_MEGAPIXELS = int(os.environ.get("CONVERT_MAX_PAGE_MEGAPIXELS") or 100)
# How many files one batch may hold. Telegram caps an album at 10; a longer
# run of separate messages is collected the same way, and this is where it
# stops.
MAX_BATCH = int(os.environ.get("CONVERT_MAX_BATCH") or 20)
