# The yt-dlp provider: download a video with yt-dlp so the bot can re-send it.
#
# Since v1.2.1 this is one link in resolvers.py's chain rather than the whole
# download path, and it is deliberately *last* in every chain. yt-dlp makes the
# request from this container's own address, and a datacenter address is the thing Instagram and the unadvertised site object to -- so it is the route most likely to
# come back with a login page, and the only route that gets better the moment
# DBOT_<SITE>_COOKIES_FILE or DBOT_<SITE>_PROXY is set. It is also the only
# route that works for the unadvertised site at all, and the only one that muxes Reddit's
# separate DASH video and audio tracks.
#
# yt-dlp is imported lazily, inside download_video(). Importing it costs
# roughly 30-40 MB of resident memory and a second of startup for its
# several-hundred extractor modules, and a bot that goes a whole day without
# anyone pasting a link should not be paying that the whole time. The first
# download pays it once, and it stays loaded from then on.
import asyncio
import contextlib
import copy
import glob
import json
import logging
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time

import net
import platforms
import sandbox
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

# Telegram itself refuses uploads over 50 MB without a local Bot API server,
# so anything larger was always going to be downloaded and then thrown away.
# Telling yt-dlp up front turns "fill the container's disk, then fail" into
# "don't start". The default leaves headroom under that 50 MB ceiling.
MAX_DOWNLOAD_MB = int(os.environ.get("DBOT_MAX_DOWNLOAD_MB", "48"))

MAX_DURATION_S = int(os.environ.get("DBOT_MAX_DURATION_SECONDS", "10800"))

MAX_HEIGHT = int(os.environ.get("DBOT_MAX_HEIGHT") or 1080)
BEST_MAX_HEIGHT = int(os.environ.get("DBOT_BEST_MAX_HEIGHT") or 2160)
FRAGMENTS_AT_ONCE = max(1, int(os.environ.get("DBOT_YTDLP_FRAGMENTS") or 4))
SIZE_MARGIN = 0.96

SOCKET_TIMEOUT_S = int(os.environ.get("DBOT_SOCKET_TIMEOUT", "30"))

logger = logging.getLogger(__name__)

# Empty leaves the choice to yt-dlp, which keeps up with that site better than a fixed list:
# by late 2026 "tv" asked for a reload and "android_vr" links answered 403.
YT_PLAYER_CLIENTS = [
    c.strip() for c in (os.environ.get("DBOT_YT_PLAYER_CLIENTS") or "").split(",") if c.strip()
]

# A cookies.txt exported from a logged-in browser is the reliable answer, and
# it is deliberately not the default: it ties this bot to a real account, the
# cookies expire in days, and the account can be banned for it. One should come from a throwaway account -- never a personal one.
#
# DBOT_COOKIES_FILE applies to every site. The per-site ones win where they
# are set, because the two problems want different accounts: one account for the unadvertised site and an Instagram one for Instagram, and handing either site the
# other's cookie jar is worse than handing it none.
COOKIEFILE = os.environ.get("DBOT_COOKIES_FILE") or None
SITE_COOKIEFILES = {
    platforms.UNADVERTISED: os.environ.get("DBOT_YT_COOKIES_FILE") or None,
    "instagram": os.environ.get("DBOT_IG_COOKIES_FILE") or None,
    "tiktok": os.environ.get("DBOT_TT_COOKIES_FILE") or None,
    "twitter": os.environ.get("DBOT_TW_COOKIES_FILE") or None,
    "reddit": os.environ.get("DBOT_RD_COOKIES_FILE") or None,
}

# The same cookies.txt, pasted into a variable instead of left in a file. A
# host like Railway has environment variables and no convenient place to put a
# file, so a path-only setting meant cookies were, in practice, not an option
# there -- and cookies are the one thing that reliably gets the unadvertised site to stop
# asking a datacenter address to sign in. The text is written to a file only
# this process can read, once, the first time a download needs it; the
# *_COOKIES_FILE settings win where both are set. (From the unmerged cloud
# session of 2026-09-25, rewritten here.)
_COOKIE_TEXT_VARS = {platforms.UNADVERTISED: "DBOT_YT_COOKIES", "instagram": "DBOT_IG_COOKIES",
                     "tiktok": "DBOT_TT_COOKIES", "twitter": "DBOT_TW_COOKIES",
                     "reddit": "DBOT_RD_COOKIES", "other": "DBOT_COOKIES"}
_cookie_text_files: dict = {}
# Sites whose variable was read, found not to be a cookies.txt, and refused:
# site -> the text that was refused. Remembered so that the answer does not
# cost a re-check and a log line on every download, and keyed on the text so
# that a changed value is looked at again.
_cookie_text_refused: dict = {}


# Why `text` is not a cookies.txt, or None if it is one.
#
# yt-dlp reads every line that is not blank or a comment as a cookie of
# exactly seven tab-separated fields -- and when one is not, its error
# quotes the line, and the line is a session secret, and the error goes
# into the log (review, 2026-10-08). Pasting is how it happens: a browser
# or a form turns the tabs into spaces. So the check is made here first,
# and what it says contains no part of the text: numbers only.
#
# "#HttpOnly_" lines are cookies (the prefix is how the format marks
# them), not comments.
#
# Seven fields is not enough: confirmed with yt-dlp's own loader (the
# 2026.08.19 release), a domain whose flag disagrees with it, or an expiry
# that is not plain digits (-1, 1.89e9), makes the loader print the whole
# line, secret and all, in a warning or an exception. So each field is
# checked against what that loader accepts silently. A few of these
# (path, secure, name) would not print anything; they are refused anyway,
# because a line like that is not a cookie any site would take.
def _cookie_text_problem(text: str) -> "str | None":
    # Read the way yt-dlp reads the file: universal newlines, so a lone "\r"
    # ends a line too; and a byte-order mark at the start is not part of it.
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for number, line in enumerate(lines, 1):
        if not line.strip() or (line.strip().startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        line = line.removeprefix("#HttpOnly_")
        fields = line.split("\t")
        if len(fields) != 7:
            return (f"line {number} of {len(lines)} has {len(fields)} tab-separated field(s), not 7 "
                    "(were the tabs pasted as spaces?)")
        domain, flag, path, secure, expires, name, _value = fields
        # Fixed words only, never the field itself: it is part of a secret's line.
        if not domain:
            what = "an empty domain"
        elif flag != ("TRUE" if domain.startswith(".") else "FALSE"):
            what = "a subdomains flag (field 2) that does not match its domain"
        elif not path.startswith("/"):
            what = "a path (field 3) that does not start with /"
        elif secure not in ("TRUE", "FALSE"):
            what = "a secure flag (field 4) that is not TRUE or FALSE"
        elif not re.fullmatch(r"[0-9]*", expires):
            what = "an expiry (field 5) that is not digits"
        elif not name:
            what = "an empty name (field 6)"
        else:
            continue
        return f"line {number} of {len(lines)} has {what}"
    return None


# The header http.cookiejar looks for on a cookies.txt's first line.
_COOKIE_HEADER_RE = re.compile(r"#( Netscape)? HTTP Cookie File")


def _cookiefile_from_text(site: str) -> "str | None":
    var = _COOKIE_TEXT_VARS.get(site)
    text = os.environ.get(var) if var else None
    if not text or not text.strip():
        return None
    # A byte-order mark (a Windows editor's, a form's) in front of the first
    # line makes yt-dlp read that line as malformed: dropped, with a warning.
    text = text.removeprefix("\ufeff")
    if not text.strip():
        return None
    path = _cookie_text_files.get(site)
    if path and os.path.exists(path):
        return path
    if _cookie_text_refused.get(site) == os.environ.get(var):
        return None
    # Some hosts flatten a pasted multi-line value into one line with literal
    # "\n" and "\t" in it; yt-dlp would read that as one malformed cookie.
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\n", "\n").replace("\\t", "\t")
    problem = _cookie_text_problem(text)
    if problem:
        _cookie_text_refused[site] = os.environ.get(var)
        logger.warning("%s is not a cookies.txt: %s. Those cookies are not used.", var, problem)
        return None
    # yt-dlp refuses the WHOLE file, quietly as far as the operator can tell, unless
    # its very first line is the format's header (checked with its own loader,
    # 2026.08.19: no header, or a blank line before it, and no cookie is read).
    # A paste often starts at the first cookie, or with an empty line.
    text = text.lstrip("\r\n \t")
    if not _COOKIE_HEADER_RE.match(text):
        text = "# Netscape HTTP Cookie File\n" + text
    # mode 0600
    fd, path = tempfile.mkstemp(prefix=f"cookies-{site}-", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text if text.endswith("\n") else text + "\n")
    _cookie_text_files[site] = path
    return path


_cookie_lock = threading.Lock()
COOKIE_ALERT_EVERY_S = int(os.environ.get("DBOT_COOKIE_ALERT_EVERY_S", str(6 * 3600)))
_cookie_alerted_at: dict = {}


# A cookies.txt header and at least one line with the seven tab-separated
# fields. A copy that fails this is never saved back.
def _sound_cookies(data: bytes) -> bool:
    text = data.decode("utf-8", "replace")
    return bool(_COOKIE_HEADER_RE.match(text)) and any(
        line.count("\t") >= 6 for line in text.splitlines() if line and not line.startswith("# "))


def _cookie_copy(shared: str) -> "tuple[str, bytes]":
    with _cookie_lock, open(shared, "rb") as source:
        before = source.read()
    fd, private = tempfile.mkstemp(prefix="cookies-run-", suffix=".txt")
    with os.fdopen(fd, "wb") as out:
        out.write(before)
    return private, before


# A changed, sound copy replaces the saved file in one step: written beside
# it, synced, given the same permissions, then os.replace. Runs ending
# together each replace the file whole, so it is always one run's jar,
# the newest to finish. A file the bot cannot write (a read-only mount)
# is logged and left as it is; downloads go on with the old cookies.
def _fold_back(shared: str, private: str, before: bytes) -> None:
    try:
        with open(private, "rb") as source:
            after = source.read()
        if after == before or not _sound_cookies(after):
            return
        with _cookie_lock:
            folder = os.path.dirname(os.path.abspath(shared))
            fd, staged = tempfile.mkstemp(prefix=".cookies-", dir=folder)
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(after)
                    out.flush()
                    os.fsync(out.fileno())
                os.chmod(staged, os.stat(shared).st_mode & 0o777)
                os.replace(staged, shared)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(staged)
                raise
        logger.info("Refreshed cookies saved back")
    except OSError as exc:
        logger.warning("Refreshed cookies not saved back (%s)", type(exc).__name__)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(private)


# Every YoutubeDL is made here. With a cookie file, the run gets a private
# copy of it (_cookie_copy) and the saved file is only touched afterwards
# (_fold_back). yt-dlp writes its cookie jar back to the file it was given
# when the run ends, with a plain open(..., "w"): two downloads ending
# together could interleave their writes into the one file, and a container
# stopped mid-write would leave it empty. Either way the next download would
# run with no cookies at all, and nobody would know why.
@contextlib.contextmanager
def _ydl(yt_dlp, opts: dict):
    shared = opts.get("cookiefile")
    if not shared:
        with yt_dlp.YoutubeDL(opts) as ydl:
            yield ydl
        return
    private, before = _cookie_copy(shared)
    try:
        with yt_dlp.YoutubeDL({**opts, "cookiefile": private}) as ydl:
            yield ydl
    finally:
        _fold_back(shared, private, before)


# The site said "confirm you're not a bot" or asked for a login while saved
# cookies were in use: the cookies were probably logged out, and only fresh
# ones from a browser help. The operator is told once per
# DBOT_COOKIE_ALERT_EVERY_S (6 hours by default), and the site is not named
# in the alert.
def _cookies_refused(site: str, kind: str) -> None:
    if not cookiefile_for(site):
        return
    now = time.monotonic()
    if now - _cookie_alerted_at.get(site, -COOKIE_ALERT_EVERY_S) < COOKIE_ALERT_EVERY_S:
        return
    _cookie_alerted_at[site] = now
    label = "the video site" if site == platforms.UNADVERTISED else site
    logger.warning("Saved cookies for %s were refused (%s)", label, kind)
    with contextlib.suppress(Exception):
        import shared_features
        shared_features.emit_event(
            "warning", "cookies",
            f"Saved cookies for {label} were refused ({kind.replace('_', ' ')}). "
            "If it repeats, export fresh cookies onto the volume.")


# The cookie jar for this site: its own file, its own pasted text, then
# the every-site file, then the every-site text. None if there is none.
def cookiefile_for(site: str) -> "str | None":
    for candidate in (SITE_COOKIEFILES.get(site), _cookiefile_from_text(site),
                      COOKIEFILE, _cookiefile_from_text("other")):
        if candidate and os.path.exists(candidate):
            return candidate
    return None


# Where the request goes out from. The reason cookies are not always enough:
# these sites rate-limit by IP as well as by session, every cloud host's
# address is a known datacenter range, and a datacenter IP is most of why the
# server is challenged when a phone on the same link is not. A residential or
# mobile proxy is the robust answer and the only one that does not expire.
PROXY = os.environ.get("DBOT_PROXY") or None
SITE_PROXIES = {
    platforms.UNADVERTISED: os.environ.get("DBOT_YT_PROXY") or None,
    "instagram": os.environ.get("DBOT_IG_PROXY") or None,
    "tiktok": os.environ.get("DBOT_TT_PROXY") or None,
    "twitter": os.environ.get("DBOT_TW_PROXY") or None,
    "reddit": os.environ.get("DBOT_RD_PROXY") or None,
}

# What the "sign in" bot-check wall looks like coming back
# out of yt-dlp. Matched so the user gets a sentence instead of a stack of
# yt-dlp's documentation links.
BOT_CHECK_MARKERS = ("sign in to confirm", "confirm you're not a bot",
                     "confirm you are not a bot")

# And what a login wall looks like. Instagram stopped serving reels to
# anonymous callers from datacenter addresses, so this is now the *ordinary*
# outcome there rather than an edge case -- and until it was matched here the
# user got yt-dlp's raw text, complete with a link to its FAQ that Telegram
# then expanded into a full-width GitHub preview card. That reads as the bot
# having crashed and helpfully shown its documentation.
LOGIN_WALL_MARKERS = (
    "redirected to the login page",
    "rate-limit for accessing posts anonymously",
    "requested content is not available, rate-limit reached",
    "login required",
    "you need to log in",
    "use --cookies",
    "--cookies-from-browser",
)


def _on(host: str, *domains: str) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


# Which per-site cookie jar and proxy apply. The split matters: each site's problem wants an account on that site, and handing either site the other's cookies is worse
# than handing it none.
#
# Read from the link's host, never from the whole link (2026-11-18, after the first code scan of the new
# repository): matched anywhere, a Reddit post in r/instagram was taken for Instagram and given
# Instagram's cookies and proxy, and a link that merely carried "twitter.com" in its query was taken
# for X. A site's name inside the host still counts, so its media servers (cdninstagram.com,
# tiktokcdn.com) keep their site; the short hosts and X's are matched as whole domains.
def _site_of(url: str) -> str:
    try:
        host = (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return "other"
    for site in ("instagram", "tiktok", platforms.UNADVERTISED, "pinterest", "reddit"):
        if site in host:
            return site
    if _on(host, platforms.UNADVERTISED_SHORT_HOST):
        return platforms.UNADVERTISED
    if _on(host, "twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com"):
        return "twitter"
    if _on(host, "redd.it"):
        return "reddit"
    if _on(host, "pin.it"):
        return "pinterest"
    return "other"


# The site refused the server, not the link.
#
# `kind` says which way it refused, because the two want different
# sentences: "bot_check" is a challenge that may pass on a retry, and
# "login_required" will not pass on any retry -- it needs a credential this
# bot does not have, and saying "try again later" about it is a lie.
class BlockedBySource(Exception):
    def __init__(self, message: str, kind: str = "bot_check", site: str = "other"):
        super().__init__(message)
        self.kind = kind
        self.site = site


# The clip is over the size/duration ceiling. Message is user-facing.
class TooLarge(Exception):
    pass


# The clip is longer than this download may be (`max_seconds`: the free limit, free_limits.py).
class TooLong(Exception):
    pass


# yt-dlp's match_filter hook: runs on the *metadata*, before a single
# byte of media is fetched.
def _reject_long(info, *, incomplete):
    duration = info.get("duration")
    if duration and duration > MAX_DURATION_S:
        return (
            f"that clip is {int(duration) // 60} minutes long, and this bot "
            f"caps downloads at {MAX_DURATION_S // 60}"
        )
    return None


def _size_of(fmt: dict, duration) -> "int | None":
    for key in ("filesize", "filesize_approx"):
        value = fmt.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return int(value)
    rate = fmt.get("tbr")
    if isinstance(rate, (int, float)) and rate > 0 and duration:
        return int(rate * 125 * duration)
    return None


def _wanted(fmt: dict) -> bool:
    return (bool(fmt.get("format_id")) and fmt.get("ext") != "mhtml" and not fmt.get("has_drm")
            and "storyboard" not in str(fmt.get("format_note") or "").lower())


def _has(fmt: dict, kind: str) -> bool:
    return str(fmt.get(kind) or "none") != "none"


def _video_rank(fmt: dict) -> tuple:
    codec = str(fmt.get("vcodec") or "")
    plays = 2 if codec.startswith(("avc1", "h264")) else 1 if codec.startswith(("vp9", "vp09")) else 0
    return plays, min(quality_of(fmt), MAX_HEIGHT), fmt.get("tbr") or 0


def _audio_rank(fmt: dict) -> tuple:
    codec = str(fmt.get("acodec") or "")
    return (1 if codec.startswith(("mp4a", "aac")) else 0), min(fmt.get("abr") or fmt.get("tbr") or 0, 192)


# (rank, format id, bytes) of the best video (with audio) that fits the budget, or None.
# `height` caps the picture height (`exact`: that height and no other).
# `quality` caps the quality as people name it (`quality_of`), beside the height.
def _best(info: dict, budget_bytes: "float", height: "int | None" = None,
          exact: bool = False, quality: "int | None" = None) -> "tuple | None":
    duration = info.get("duration") or 0
    formats = _within([fmt for fmt in info.get("formats") or () if _wanted(fmt)], quality)
    room = budget_bytes * SIZE_MARGIN
    cap = MAX_HEIGHT if height is None else min(height, MAX_HEIGHT)
    if exact and height is not None:
        tall = lambda fmt: (fmt.get("height") or 0) == height
    elif height is None:
        # By the quality as people name it (3.1.0): by the height, an upright 1080x1920 clip came as 608x1080.
        tall = lambda fmt: quality_of(fmt) <= MAX_HEIGHT
    else:
        tall = lambda fmt: (fmt.get("height") or 0) <= cap
    audios = sorted((fmt for fmt in formats if _has(fmt, "acodec") and not _has(fmt, "vcodec")),
                    key=_audio_rank, reverse=True)
    best = None
    for fmt in formats:
        if not _has(fmt, "vcodec") or not tall(fmt):
            continue
        size = _size_of(fmt, duration)
        if size is None:
            continue
        if _has(fmt, "acodec"):
            choice = (_video_rank(fmt) + (1, 0), fmt["format_id"], size) if size <= room else None
        else:
            choice = None
            for audio in audios:
                extra = _size_of(audio, duration)
                if extra is not None and size + extra <= room:
                    choice = (_video_rank(fmt) + _audio_rank(audio),
                              f"{fmt['format_id']}+{audio['format_id']}", size + extra)
                    break
        if choice is not None and (best is None or choice[0] > best[0]):
            best = choice
    return best


def pick_format(info: dict, budget_bytes: int, height: "int | None" = None,
                exact: bool = False, quality: "int | None" = None) -> "str | None":
    best = _best(info, budget_bytes, height, exact, quality)
    return None if best is None else best[1]


# ---- The quality picker (private chats) ----
# A link whose versions can be listed gets a card first (bot.py's `_offer_choices`): a button per
# quality and its size. A choice is a quality as people name it -- the site's own label ("480p": it
# calls its 608x1080 versions that), else the shorter side of the picture, so a vertical 1080x1920 clip
# is "1080p" -- or AUDIO, the sound alone. The same name means the same thing everywhere: on the
# button, in the link's `#q720` mark, in the version fetched, and in the keys of the kept files. A
# group's cap (`#upto480`) is a different thing and still compares the picture's height
# (`_best`). Measured on a real short (2026-11-15): streamed copies with no stated size sit beside
# the plain files, so the plain file is preferred and its real size goes on the button; the sound has
# dubbed tracks and a compressed ("DRC") copy, so the video's own track is taken.
#
# Qualities under this are not offered; at most PICK_MAX_QUALITIES free ones (the tallest) go on a
# card, and the paid ones (over the free limit, where large files are set up) never push them off.
PICK_MIN_QUALITY = 240
PICK_MAX_QUALITIES = 5
AUDIO = "audio"


# The number in the site's own label ("720p60" is 720), or 0 when it gives none.
def _label_of(fmt: dict) -> int:
    label = re.match(r"(\d{3,4})p", str(fmt.get("format_note") or ""))
    return int(label.group(1)) if label else 0


# A version's quality as people name it: the site's label, else the shorter side.
def quality_of(fmt: dict) -> int:
    label = _label_of(fmt)
    if label:
        return label
    width, height = fmt.get("width") or 0, fmt.get("height") or 0
    return min(width, height) if width and height else height


# The versions of at most this quality, and the sound. A video that has none so small keeps its smallest:
# a cap says what to prefer, and the site's only version is not refused for it.
def _within(formats: list, quality: "int | None") -> list:
    if quality is None:
        return formats
    seen = [quality_of(fmt) for fmt in formats if _has(fmt, "vcodec")]
    if not seen:
        return formats
    cap = max([each for each in seen if each <= quality], default=min(seen))
    return [fmt for fmt in formats if not _has(fmt, "vcodec") or quality_of(fmt) <= cap]


# The video's own sound first (not a dubbed track, nor the dynamic-range-compressed copy), then as
# `_audio_rank`.
def _sound_rank(fmt: dict) -> tuple:
    own = (fmt.get("language_preference") or 0) >= 0
    compressed = "drc" in str(fmt.get("format_id") or "").lower()
    return (own, not compressed) + _audio_rank(fmt)


def _best_audio(formats) -> "dict | None":
    audios = [fmt for fmt in formats if _has(fmt, "acodec") and not _has(fmt, "vcodec")]
    return max(audios, key=_sound_rank) if audios else None


# The version to fetch for a quality: H.264 first (every Telegram app plays it), then one whose size
# is stated (a plain file, not a stream: the size on the button is then the real one).
def _picture_of(formats, quality: int) -> "dict | None":
    pictures = [fmt for fmt in formats if _has(fmt, "vcodec") and quality_of(fmt) == quality]
    return max(pictures, key=lambda fmt: (_video_rank(fmt)[0], bool(fmt.get("filesize")),
                                          _has(fmt, "acodec"), fmt.get("tbr") or 0)) if pictures else None


# (yt-dlp format id, size in bytes or None) for one choice, or None when the video has no such version.
def _choice_format(formats, choice, duration) -> "tuple[str, int | None] | None":
    audio = _best_audio(formats)
    if choice == AUDIO:
        return (audio["format_id"], _size_of(audio, duration)) if audio else None
    picture = _picture_of(formats, choice)
    if picture is None:
        return None
    size = _size_of(picture, duration)
    if _has(picture, "acodec"):
        return picture["format_id"], size
    if audio is None:
        return None
    extra = _size_of(audio, duration)
    return (f"{picture['format_id']}+{audio['format_id']}",
            size + extra if size is not None and extra is not None else None)


# What the card can offer for a video yt-dlp has read: `{"qualities": [(quality, bytes, free)],
# "audio": bytes or None}`. Only versions whose size is stated: a button has to say what it costs, and
# a version of unknown size could not be promised. Free ones fit the free limit; paid ones fit
# `paid_bytes` (0 where large files are not set up).
def choices_of(info: dict, free_bytes: int, paid_bytes: int = 0) -> dict:
    duration = info.get("duration") or 0
    formats = [fmt for fmt in info.get("formats") or () if _wanted(fmt)]
    free, paid = [], []
    pictures = [fmt for fmt in formats if _has(fmt, "vcodec")]
    # A wide film's streamed copies carry no label, and by their size "1080p" was offered again as "804p"
    # and "1072p" (TestBot, 2026-12-25): with labels there, only labelled versions are offered.
    labelled = [fmt for fmt in pictures if _label_of(fmt)]
    for quality in sorted({quality_of(fmt) for fmt in labelled or pictures}):
        if not PICK_MIN_QUALITY <= quality <= MAX_HEIGHT:
            continue
        chosen = _choice_format(formats, quality, duration)
        if not chosen or chosen[1] is None:
            continue
        if chosen[1] <= free_bytes * SIZE_MARGIN:
            free.append((quality, chosen[1], True))
        elif chosen[1] <= paid_bytes * SIZE_MARGIN:
            paid.append((quality, chosen[1], False))
    audio = _choice_format(formats, AUDIO, duration)
    fits = audio is not None and audio[1] is not None and audio[1] <= free_bytes * SIZE_MARGIN
    return {"qualities": free[-PICK_MAX_QUALITIES:] + paid[:PICK_MAX_QUALITIES],
            "audio": audio[1] if fits else None,
            "best": best_choice(info, free_bytes, paid_bytes)}


# The yt-dlp format id for what was picked; TooLarge when that version is not there or does not fit.
# `_download` uses it for every exact pick (`#q`), so what is fetched is what the button said.
def pick_choice(info: dict, choice, budget_bytes: int) -> str:
    duration = info.get("duration") or 0
    formats = [fmt for fmt in info.get("formats") or () if _wanted(fmt)]
    chosen = _choice_format(formats, choice, duration)
    what = "sound" if choice == AUDIO else f"{choice}p version"
    if chosen is None:
        raise TooLarge(f"The {what} of that video is not there any more.")
    if chosen[1] is not None and chosen[1] > budget_bytes * SIZE_MARGIN:
        raise TooLarge(f"The {what} is over this bot's {budget_bytes // (1024 * 1024)} MB limit.")
    return chosen[0]


BEST = "best"


def _standard_range(fmt: dict) -> bool:
    return str(fmt.get("dynamic_range") or "SDR").upper() == "SDR"


def _best_picture_rank(fmt: dict) -> tuple:
    return (quality_of(fmt), _standard_range(fmt), fmt.get("fps") or 0, bool(fmt.get("filesize")),
            fmt.get("tbr") or 0)


def _best_sound_rank(fmt: dict) -> tuple:
    own = (fmt.get("language_preference") or 0) >= 0
    compressed = "drc" in str(fmt.get("format_id") or "").lower()
    return own, not compressed, fmt.get("abr") or fmt.get("tbr") or 0


# Best available: (format, bytes, picture) for the best version within `budget_bytes`, or None. The
# picture by `_best_picture_rank` (the shorter side up to BEST_MAX_HEIGHT, standard range before HDR,
# frame rate, bitrate; any codec), each with the best sound that still fits (`_best_sound_rank`: the
# video's own language, not the volume-squashed "drc" copy, then bitrate, uncapped). A higher-bitrate
# At the same height and frame rate a version with a stated size wins over one whose size is only
# worked out from its declared bitrate (an HLS copy): on TestBot (2026-12-14) such a copy was estimated
# at 8.9 MB and came to 5.2 MB, and the estimate decides whether the button says ⚡.
def best_of(info: dict, budget_bytes: float, quality: "int | None" = None) -> "tuple[str, int, dict] | None":
    duration = info.get("duration") or 0
    formats = _within([fmt for fmt in info.get("formats") or () if _wanted(fmt)], quality)
    room = budget_bytes * SIZE_MARGIN
    sounds = sorted((fmt for fmt in formats if _has(fmt, "acodec") and not _has(fmt, "vcodec")),
                    key=_best_sound_rank, reverse=True)
    pictures = sorted((fmt for fmt in formats
                       if _has(fmt, "vcodec") and 0 < quality_of(fmt) <= BEST_MAX_HEIGHT),
                      key=_best_picture_rank, reverse=True)
    for picture in pictures:
        size = _size_of(picture, duration)
        if size is None:
            continue
        if _has(picture, "acodec"):
            if size <= room:
                return picture["format_id"], size, picture
            continue
        for sound in sounds:
            extra = _size_of(sound, duration)
            if extra is not None and size + extra <= room:
                return f"{picture['format_id']}+{sound['format_id']}", size + extra, picture
    return None


# For the card: (quality, fps, bytes, free) of the best version within the paid limit.
def best_choice(info: dict, free_bytes: int, paid_bytes: int = 0) -> "tuple[int, int, int, bool] | None":
    found = best_of(info, max(free_bytes, paid_bytes))
    if found is None:
        return None
    _, size, picture = found
    fps = picture.get("fps")
    fps = int(round(fps)) if isinstance(fps, (int, float)) and not isinstance(fps, bool) and fps > 0 else 0
    return quality_of(picture), fps, size, size <= free_bytes * SIZE_MARGIN


def sizes_known(info: dict) -> bool:
    duration = info.get("duration") or 0
    return any(_size_of(fmt, duration) for fmt in info.get("formats") or () if _wanted(fmt) and _has(fmt, "vcodec"))


def _format_selector(max_mb: int | None = None) -> str:
    mb = MAX_DOWNLOAD_MB if max_mb is None else max_mb
    return (
        # A video stream that fits, plus the best audio, merged.
        f"bv*[filesize<{mb}M]+ba/"
        f"bv*[filesize_approx<{mb}M]+ba/"
        # Or a single already-muxed stream that fits.
        f"b[filesize<{mb}M]/"
        f"b[filesize_approx<{mb}M]/"
        # Nothing advertised a size it could keep to: take the best merge, or
        # the best muxed stream, and let max_filesize stop it if it runs long.
        "bv*+ba/b"
    )


# Everything yt-dlp wrote for this download except `keep`.
#
# A download that does not finish leaves what it had: `<id>.mp4.part`, the
# video and audio halves of a merge (`<id>.f137.mp4`, `<id>.f140.m4a`), a
# `.ytdl` state file. Nothing else knows those names, so nothing else
# removed them -- and a container that runs for months on an ephemeral disk
# is filled by the ones a failed or timed-out download left behind.
def _remove_leftovers(out_dir: str, unique_id: str, keep: str | None = None) -> None:
    for path in glob.glob(os.path.join(glob.escape(out_dir), f"{unique_id}.*")):
        if keep is not None and os.path.abspath(path) == os.path.abspath(keep):
            continue
        try:
            os.remove(path)
        except OSError:
            pass


_slots = threading.Condition()
_slots_held = 0
_swapping = False
SWAP_WAIT_S = 300.0


@contextlib.contextmanager
def _slot():
    global _slots_held
    with _slots:
        while _swapping:
            _slots.wait(timeout=5.0)
        _slots_held += 1
    try:
        yield
    finally:
        with _slots:
            _slots_held -= 1
            _slots.notify_all()


# ---- Replacing yt-dlp while the bot runs ----
# yt-dlp is the route that rots: the sites change under it every few weeks and
# the image has whatever version its last build installed (routewatch.py says
# when that is behind, and can fetch the newer one). Putting a newer copy in
# place means swapping modules in a process that may be using the old ones --
# harmless between downloads, a mixed-version crash in the middle of one. So a
# download holds a *slot* for as long as it runs, and a swap waits until none
# is held and keeps new ones out while it happens.
#
# Make `path` (a folder holding a newer yt_dlp package) the one every
# later download imports. Blocking. Returns False, and changes nothing, if
# downloads did not finish within SWAP_WAIT_S -- the caller tries again the
# next day.
def use_ytdlp_from(path: str) -> bool:
    global _swapping
    with _slots:
        _swapping = True
        try:
            deadline = time.monotonic() + SWAP_WAIT_S
            while _slots_held:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                _slots.wait(timeout=min(left, 5.0))
            if path in sys.path:
                sys.path.remove(path)
            sys.path.insert(0, path)
            # What the old copy had imported must go, or the next `import
            # yt_dlp` is satisfied from sys.modules and nothing has changed.
            for name in [n for n in sys.modules if n == "yt_dlp" or n.startswith("yt_dlp.")]:
                del sys.modules[name]
            return True
        finally:
            _swapping = False
            _slots.notify_all()


# The version a download would use right now, without importing it.
def ytdlp_version() -> "str | None":
    for entry in sys.path:
        candidate = os.path.join(entry, "yt_dlp", "version.py")
        if os.path.isfile(candidate):
            try:
                with open(candidate, encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("__version__"):
                            return line.split("=", 1)[1].strip().strip("'\"")
            except OSError:
                return None
    return None


# What read_info read, by link, so that the download after the person picks a quality
# starts from it rather than reading the page a second time (a few seconds on a long video).
# Format links on such a page are good for hours; this keeps them for minutes.
READ_KEEP_SECONDS = 600
READ_KEEP_MAX = 32
_read: "dict[str, tuple[float, dict]]" = {}
_read_lock = threading.Lock()


def _remember_read(url: str, info: dict) -> None:
    with _read_lock:
        now = time.monotonic()
        for key in [k for k, (at, _) in _read.items() if now - at > READ_KEEP_SECONDS]:
            del _read[key]
        while len(_read) >= READ_KEEP_MAX:
            del _read[next(iter(_read))]
        _read[url] = (now, info)


# A copy of what was read: yt-dlp writes into the info it downloads from, and two
# people downloading the same video at once would otherwise share one, across threads.
def _recall_read(url: str) -> "dict | None":
    with _read_lock:
        found = _read.get(url)
        if found is None or time.monotonic() - found[0] > READ_KEEP_SECONDS:
            return None
        return copy.deepcopy(found[1])


# The yt-dlp options that depend on the site: player clients, cookies, proxy.
def _site_options(url: str) -> dict:
    opts = {}
    if YT_PLAYER_CLIENTS:
        opts["extractor_args"] = {platforms.UNADVERTISED: {"player_client": YT_PLAYER_CLIENTS}}
    site = _site_of(url)
    cookiefile = cookiefile_for(site)
    if cookiefile:
        opts["cookiefile"] = cookiefile
    proxy = SITE_PROXIES.get(site) or PROXY
    if proxy:
        opts["proxy"] = proxy
    return opts


# What yt-dlp reads about one video without fetching it (title, length, versions), for the quality
# picker; kept for READ_KEEP_SECONDS for the download that follows a tap. BlockedBySource when the
# site turned the request away; TooLarge when the link is not one video. Reads the page only, no
# media. Blocking -- call it through asyncio.to_thread.
def read_info(url: str) -> dict:
    with _slot():
        # deferred: see the module docstring
        import yt_dlp
        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "cachedir": False,
                "socket_timeout": SOCKET_TIMEOUT_S, **_site_options(url)}
        with _ydl(yt_dlp, opts) as ydl:
            try:
                info = ydl.extract_info(url, download=False)
            except Exception as exc:
                found = _blocked(exc, _site_of(url))
                if found is exc:
                    raise
                raise found from exc
    if info is None or info.get("_type") in ("playlist", "multi_video"):
        raise TooLarge("That link is not one video this bot can fetch.")
    _remember_read(url, info)
    return info


# Downloads the video at `url` into `out_dir`, returns the local file path.
# `max_mb` is the ceiling for this one download -- MAX_DOWNLOAD_MB unless
# somebody has switched on large files (large_files.py).
#
# `cancel` is a threading.Event: set it and the download stops at its next
# chunk and removes what it had written. A thread cannot be cancelled, only
# asked, and a caller that stops waiting (resolvers.py gives a route a time
# limit) would otherwise leave the download running to its end, holding
# bandwidth and disk for a file nobody will collect.
#
# `height` caps the picture height (a group's setting); with `exact`, it is the one height
# the person picked from the quality picker, and a version at another height is never sent
# in its place.
#
# `quality` and `max_seconds` are the free limits (free_limits.py): the best version of at most that
# quality, and TooLong, with nothing fetched, for a video longer than that.
#
# Whatever ends the download -- it finishing, failing or being stopped --
# leaves only the file it returns.
#
# Blocking -- call it through asyncio.to_thread.
def download_video(url: str, out_dir: str, max_mb: int | None = None, cancel=None,
                   height: "int | None" = None, exact: bool = False, sound: bool = False,
                   best: bool = False, quality: "int | None" = None, max_seconds: "int | None" = None) -> str:
    mb = MAX_DOWNLOAD_MB if max_mb is None else max_mb
    with _slot():
        # deferred: see the module docstring
        import yt_dlp

        os.makedirs(out_dir, exist_ok=True)
        unique_id = uuid.uuid4().hex
        outtmpl = os.path.join(out_dir, f"{unique_id}.%(ext)s")

        moving = net.MOVING.get()

        def stop_if_asked(*said):
            if moving is not None and said and isinstance(said[0], dict) and said[0].get("filename"):
                moving.note(said[0]["filename"], said[0].get("downloaded_bytes"),
                            said[0].get("total_bytes") or said[0].get("total_bytes_estimate"))
            if cancel is not None and cancel.is_set():
                raise yt_dlp.utils.DownloadCancelled("nobody is waiting for this download any more")

        def match_filter(info, *, incomplete):
            # Asked once the page has been read and before any media is fetched: a
            # request that is already abandoned stops there.
            stop_if_asked()
            return None

        path = None
        try:
            path = _download(yt_dlp, url, mb, outtmpl, stop_if_asked, match_filter, height, exact, sound, best,
                             quality, max_seconds)
            # finished, but too late for anyone to use it
            stop_if_asked()
            return path
        except BaseException:
            path = None
            raise
        finally:
            _remove_leftovers(out_dir, unique_id, keep=path)


def _blocked(exc: Exception, site: str) -> Exception:
    lowered = str(exc).lower()
    if any(marker in lowered for marker in BOT_CHECK_MARKERS):
        _cookies_refused(site, "bot_check")
        return BlockedBySource(str(exc), "bot_check", site)
    if any(marker in lowered for marker in LOGIN_WALL_MARKERS):
        _cookies_refused(site, "login_required")
        return BlockedBySource(str(exc), "login_required", site)
    return exc


def _download(yt_dlp, url: str, mb: int, outtmpl: str, progress_hook, match_filter,
              height: "int | None" = None, exact: bool = False, sound: bool = False,
              best: bool = False, quality: "int | None" = None, max_seconds: "int | None" = None) -> str:
    ydl_opts = {
        "outtmpl": outtmpl,
        "format": _format_selector(mb),
        "max_filesize": mb * 1024 * 1024,
        "match_filter": match_filter,
        "progress_hooks": [progress_hook],
        "socket_timeout": SOCKET_TIMEOUT_S,
        "retries": 3,
        "fragment_retries": 5,
        "concurrent_fragment_downloads": FRAGMENTS_AT_ONCE,
        "http_chunk_size": 10 * 1024 * 1024,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        # Nothing here reads a cache, and the default location is a writeable
        # directory this process would otherwise keep growing.
        "cachedir": False,
        "merge_output_format": "mp4",
    }
    ydl_opts.update(_site_options(url))
    site = _site_of(url)
    # Read already when the person was offered the qualities: start from that.
    info = _recall_read(url)
    if info is None:
        with _ydl(yt_dlp, ydl_opts) as ydl:
            try:
                info = ydl.extract_info(url, download=False)
            except Exception as exc:
                found = _blocked(exc, site)
                if found is exc:
                    raise
                raise found from exc
    if info is None or info.get("_type") in ("playlist", "multi_video"):
        raise TooLarge("That link is not one video this bot can fetch.")
    too_long = _reject_long(info, incomplete=False)
    if too_long:
        raise TooLarge(f"Not fetched: {too_long} minutes.")
    if max_seconds and (info.get("duration") or 0) >= max_seconds + 1:
        raise TooLong(f"{int(info['duration'])} seconds long")
    if sound:
        chosen = pick_choice(info, AUDIO, mb * 1024 * 1024)
    elif best:
        found = best_of(info, mb * 1024 * 1024, quality)
        chosen = None if found is None else found[0]
    elif exact and height is not None:
        chosen = pick_choice(info, height, mb * 1024 * 1024)
    else:
        chosen = pick_format(info, mb * 1024 * 1024, height, exact, quality)
    if chosen is None and sizes_known(info):
        raise TooLarge(f"Even its smallest version is over this bot's {mb} MB limit.")
    if chosen is not None:
        ydl_opts["format"] = chosen
        logger.info("yt-dlp: %s, %ss, format %s for a %d MB budget", site, info.get("duration"), chosen, mb)
        moving = net.MOVING.get()
        if moving is not None:
            wanted = chosen.split("+")
            sizes = [_size_of(fmt, info.get("duration")) for fmt in info.get("formats") or ()
                     if fmt.get("format_id") in wanted]
            moving.expect(sum(sizes) if len(sizes) == len(wanted) and all(sizes) else 0)
    with _ydl(yt_dlp, ydl_opts) as ydl:
        try:
            if site == platforms.UNADVERTISED:
                # Read afresh (2.1.7): fetching from the reading above -- or from the picker's,
                # kept by _remember_read -- was refused with HTTP 403 for most single-file
                # versions and some pairs, measured 2026-11-15 with yt-dlp 2026.10.26: the file
                # addresses don't survive being processed a second time. A fresh read costs ~3 s
                # and fetched 6 of 6. The chosen format id is the same on both readings.
                info = ydl.extract_info(url, download=True)
            else:
                info = ydl.process_ie_result(info, download=True)
        except Exception as exc:
            found = _blocked(exc, site)
            if found is exc:
                raise
            raise found from exc
        path = ydl.prepare_filename(info)
        # merge_output_format can change the extension after download
        if not os.path.exists(path):
            base, _ = os.path.splitext(path)
            mp4_path = base + ".mp4"
            if os.path.exists(mp4_path):
                path = mp4_path
    if not os.path.exists(path):
        raise TooLarge(
            f"That file is over this bot's {mb} MB limit, so the "
            "download was stopped."
        )
    return path


PROBE_SECONDS = 5
# ---- The shape of a video, for the send ----
# Telegram draws a video from the width, height and duration the sender gives
# it. Left out, the clients fall back to a 1:1 square and crop into it, so a
# 9:16 reel arrived as a square (reported 2026-10-12).
# bot.py's _send_media measures each video it sends as a video, with the ffprobe
# that comes with ffmpeg, and passes the three numbers. It is a nicety and never
# a gate: whatever goes wrong here, the video is sent exactly as it was before.
#
# And one delivery (an album, a large download's items) gets this much probing in
# all, however many videos it holds; past it the rest are sent without measuring.
PROBE_BUDGET_SECONDS = 10
PROBE_MAX_BYTES = 64 * 1024
MAX_SIDE = 16384
# a file can claim any length; Telegram's field is a 32-bit integer
MAX_SECONDS = 2 ** 31 - 1


# What the player will show: the DISPLAYED size (the stored size, widened
# by a non-square pixel and turned a quarter when the file says so) and the
# length in whole seconds, or None when ffprobe did not say.
@dataclass(frozen=True)
class VideoShape:
    width: int
    height: int
    duration: "int | None" = None


# One delivery's probing. `timed_out` is set by probe() when ffprobe was
# killed for taking too long, so that the rest of an album is sent without
# asking again: a hostile album must not cost PROBE_SECONDS for each file. And
# `spent` adds up the seconds every probe of the delivery has taken, which may
# not pass PROBE_BUDGET_SECONDS in all: slow-but-not-stalled files cannot add up
# to a long wait either.
class ProbeRun:
    def __init__(self):
        self.timed_out = False
        self.spent = 0.0

    # No more probing for this delivery.
    @property
    def exhausted(self) -> bool:
        return self.timed_out or self.spent >= PROBE_BUDGET_SECONDS

    # How long the next probe may take: its own limit, or what is left of
    # the delivery's budget if that is less.
    def allowance(self) -> float:
        return min(PROBE_SECONDS, max(0.0, PROBE_BUDGET_SECONDS - self.spent))


def _side(value) -> "int | None":
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_SIDE:
        return None
    return value


# Whether the player turns the picture 90 or 270 degrees, which swaps its
# sides. The display matrix (side data) is asked first and the older `rotate`
# tag only when there is none, so a file that carries both is not turned
# twice. ffprobe rounds (89.99999 happens), hence round() and not int().
def _quarter_turn(stream: dict) -> bool:
    turn = None
    side_data = stream.get("side_data_list")
    for data in side_data if isinstance(side_data, list) else ():
        if isinstance(data, dict) and "rotation" in data:
            turn = data["rotation"]
            break
    if turn is None:
        tags = stream.get("tags")
        turn = tags.get("rotate") if isinstance(tags, dict) else None
    try:
        turn = float(turn)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(turn):
        return False
    return round(abs(turn) / 90) % 2 == 1


# `width` widened by a non-square pixel ("N:D"), as the player shows it.
def _display_width(width: int, ratio) -> int:
    if isinstance(ratio, str) and ratio.count(":") == 1:
        try:
            n, d = (int(part) for part in ratio.split(":"))
            if n > 0 and d > 0 and n != d:
                return min(MAX_SIDE, max(1, round(width * n / d)))
        except (ValueError, OverflowError):
            pass
    return width


# The shape from ffprobe's JSON, or None for anything that is not a
# plausible picture. Pure.
def shape_from_ffprobe(data) -> "VideoShape | None":
    try:
        streams = data["streams"]
        stream = streams[0]
        width, height = _side(stream.get("width")), _side(stream.get("height"))
    except (AttributeError, IndexError, KeyError, TypeError):
        return None
    if width is None or height is None:
        return None
    width = _display_width(width, stream.get("sample_aspect_ratio"))
    if _quarter_turn(stream):
        width, height = height, width
    duration = None
    try:
        seconds = float(data["format"]["duration"])
        if math.isfinite(seconds) and 0 <= seconds <= MAX_SECONDS:
            duration = int(round(seconds))
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    return VideoShape(width, height, duration)


# The command that starts ffprobe, or None. There is no configured ffmpeg
# location in this bot (yt-dlp finds ffmpeg on PATH, and the image installs
# both programs from Debian's one `ffmpeg` package), so ffprobe is found the
# same way.
def _ffprobe_argv() -> "list[str] | None":
    found = shutil.which("ffprobe")
    return [found] if found else None


# Everything on `stream`, or None once it is more than `limit` bytes.
async def _read_capped(stream, limit: int) -> "bytes | None":
    data = b""
    while True:
        chunk = await stream.read(limit + 1 - len(data))
        if not chunk:
            return data
        data += chunk
        if len(data) > limit:
            return None


# What ffprobe says about `path`, parsed, or None. Shared by `probe()` and `details()`.
#
# One ffprobe, started without a shell, with nothing to read from and nothing
# to say; killed and reaped after PROBE_SECONDS. `file:` and a protocol
# whitelist because ffprobe goes by what a file CONTAINS, not what it is
# called: a downloaded "video" that is really a playlist must not make this
# server fetch anything. Never raises, and logs numbers only: no path, no link.
async def _ffprobe_json(path: str, select: "list[str]", entries: str, run: "ProbeRun | None" = None):
    argv = _ffprobe_argv()
    if argv is None:
        return None
    if run is not None and run.exhausted:
        return None
    limit = PROBE_SECONDS if run is None else run.allowance()
    started = time.monotonic()
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *sandbox.wrap([
                *argv, "-v", "error", "-protocol_whitelist", "file", *select,
                "-show_entries", entries,
                "-of", "json", "file:" + str(path)], read=[os.path.dirname(os.path.abspath(str(path)))]),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)

        async def answer():
            said = await _read_capped(process.stdout, PROBE_MAX_BYTES)
            if said is not None:
                await process.wait()
            return said

        output = await asyncio.wait_for(answer(), limit)
        if output is None:
            logger.debug("ffprobe said more than %d bytes; ignored", PROBE_MAX_BYTES)
            return None
        if process.returncode != 0:
            return None
        return json.loads(output)
    except asyncio.TimeoutError:
        if run is not None:
            run.timed_out = True
        logger.debug("ffprobe took more than %s s", limit)
        return None
    except Exception as exc:
        logger.debug("ffprobe failed: %s", type(exc).__name__)
        return None
    finally:
        if process is not None and process.returncode is None:
            # Out of time, over the cap, or cancelled: it is killed and its exit
            # collected, so that no child is left running or unreaped.
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                await process.wait()
            except Exception:  # noqa: BLE001 - nothing here may stop the delivery
                pass
        if run is not None:
            run.spent += time.monotonic() - started


# The width, height and duration of the video at `path`, or None.
async def probe(path: str, run: "ProbeRun | None" = None) -> "VideoShape | None":
    data = await _ffprobe_json(
        path, ["-select_streams", "v:0"],
        "stream=width,height,sample_aspect_ratio:stream_tags=rotate:stream_side_data=rotation:format=duration",
        run)
    return None if data is None else shape_from_ffprobe(data)


DETAILS_PREFIX = "dt:"
CALLBACK_DATA_MAX = 64


def _whole(value, limit: int) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number) or number <= 0:
        return 0
    return min(int(round(number)), limit)


def _rate(value) -> str:
    if not isinstance(value, str) or value.count("/") != 1:
        return "0"
    try:
        top, bottom = (float(part) for part in value.split("/"))
    except ValueError:
        return "0"
    if bottom <= 0 or not math.isfinite(top / bottom) or not 0 < top / bottom <= 1000:
        return "0"
    return f"{top / bottom:.2f}".rstrip("0").rstrip(".")


def _codec(value) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())[:6] or "-"


# ---- The Details button's numbers ----
#
# The `dt:` string for the Details button: size, frame rate, video kbps and codec, audio kbps and
# codec, the file's extension, kilobytes; "-" or 0 for what is not there. A cover picture in a sound
# file is not the video. Where a stream states no bitrate (WebM, MKV), the video's is the file's
# minus the sound's. None when it would not fit Telegram's 64 bytes of callback data.
def details_from_ffprobe(data, ext: str) -> "str | None":
    try:
        streams = [stream for stream in data.get("streams") or () if isinstance(stream, dict)]
        container = data.get("format") or {}
    except AttributeError:
        return None
    picture = next((stream for stream in streams if stream.get("codec_type") == "video"
                    and not (stream.get("disposition") or {}).get("attached_pic")), None)
    sound = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    if picture is None and sound is None:
        return None
    sound_kbps = _whole(sound.get("bit_rate"), 99999 * 1000) // 1000 if sound else 0
    picture_kbps = _whole(picture.get("bit_rate"), 999999 * 1000) // 1000 if picture else 0
    if picture is not None and not picture_kbps:
        total = _whole(container.get("bit_rate"), 999999 * 1000) // 1000
        picture_kbps = max(0, total - sound_kbps)
    width = _side(picture.get("width")) if picture else None
    height = _side(picture.get("height")) if picture else None
    fields = [
        f"{width}x{height}" if width and height else "-",
        _rate(picture.get("avg_frame_rate") if picture else None) if picture else "0",
        str(picture_kbps), _codec(picture.get("codec_name")) if picture else "-",
        str(sound_kbps), _codec(sound.get("codec_name")) if sound else "-",
        _codec(ext.lstrip(".")) if ext else "-",
        str(_whole(container.get("size"), 9999999 * 1024) // 1024),
    ]
    code = DETAILS_PREFIX + ":".join(fields)
    return code if len(code.encode()) <= CALLBACK_DATA_MAX else None


# The fields back from a `dt:` string, or None for anything else.
def parse_details(code: str) -> "dict | None":
    if not isinstance(code, str) or not code.startswith(DETAILS_PREFIX):
        return None
    fields = code[len(DETAILS_PREFIX):].split(":")
    if len(fields) != 8:
        return None
    size, fps, video_kbps, video_codec, audio_kbps, audio_codec, ext, kb = fields
    if not all(part.isdigit() for part in (video_kbps, audio_kbps, kb)):
        return None
    return {"size": None if size == "-" else size.replace("x", "×"), "fps": fps,
            "video_kbps": int(video_kbps), "video_codec": None if video_codec == "-" else video_codec,
            "audio_kbps": int(audio_kbps), "audio_codec": None if audio_codec == "-" else audio_codec,
            "format": None if ext == "-" else ext, "kb": int(kb)}


# One ffprobe of a delivered file, never raising; None when it could not be read.
async def details(path: str, run: "ProbeRun | None" = None) -> "str | None":
    data = await _ffprobe_json(
        path, [],
        "stream=codec_type,codec_name,width,height,avg_frame_rate,bit_rate:stream_disposition=attached_pic"
        ":format=bit_rate,size",
        run)
    return None if data is None else details_from_ffprobe(data, os.path.splitext(str(path))[1])
