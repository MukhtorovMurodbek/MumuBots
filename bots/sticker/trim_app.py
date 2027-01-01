# The page that trims a clip for a video sticker: the clip's preview, and the choice sent back as if a button under the
# offer had been tapped (mini_app.py).
import asyncio
import hmac
import logging
import math
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from telegram import Chat, InlineKeyboardButton, Message, WebAppInfo

import i18n
import lifecycle
import mini_app
import sandbox
import shared_features
import sticker_ops
import video_sticker

logger = logging.getLogger(__name__)

PAGE = Path(__spec__.origin if __spec__ else __file__).resolve().parent / "trim_page"
KEEP_SECONDS = 1800
KEEP_MAX = 30
MIN_SECONDS = 0.5
TILE_SIDE, TILES_ACROSS, TILES_MAX = 96, 10, 120
_TIMEOUT_S = 120

PAGE_TEXTS = ("trim_title", "trim_make", "trim_hint", "trim_loading", "trim_failed", "trim_retry", "trim_offline",
              "trim_outside", "trim_seconds", "trim_start", "trim_end", "trim_part", "trim_play", "trim_advanced")


# [start, end] inside the clip and no longer than the greatest speed-up allows, or None.
def checked_cut(start, end) -> "list[float] | None":
    try:
        start, end = round(float(start), 2), round(float(end), 2)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(start) and math.isfinite(end)) or start < 0:
        return None
    longest = video_sticker.MAX_DURATION_S * video_sticker.MAX_SPEED
    return [start, end] if MIN_SECONDS - 0.02 <= end - start <= longest + 0.02 else None


# ---- the preview ----
@dataclass
class Clip:
    folder: str
    duration: float
    tiles: int
    key: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    at: float = field(default_factory=time.time)


def _run(cmd: list, folder: str) -> subprocess.CompletedProcess:
    return subprocess.run(sandbox.wrap(cmd, [folder]), capture_output=True, text=True, timeout=_TIMEOUT_S)


# clip.mp4, playable in every Telegram app and without its sound, and strip.jpg, square frames of it in a grid.
def prepare(raw: bytes) -> Clip:
    duration = video_sticker.clip_duration(raw)
    if not duration:
        raise video_sticker.ConversionError("no duration")
    folder = tempfile.mkdtemp(prefix="trim-")
    try:
        source, clip, strip = (os.path.join(folder, name) for name in ("in.bin", "clip.mp4", "strip.jpg"))
        with open(source, "wb") as f:
            f.write(raw)
        seen = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,pix_fmt",
                     "-of", "default=noprint_wrappers=1:nokey=1", source], folder).stdout.split()
        if seen[:2] in (["h264", "yuv420p"], ["h264", "yuvj420p"]):
            how = ["-c", "copy"]
        else:
            how = ["-vf", "scale=w='min(480,iw)':h=-2,pad=ceil(iw/2)*2:ceil(ih/2)*2", "-r", "30", "-c:v", "libx264",
                   "-preset", "ultrafast", "-crf", "26", "-g", "15", "-pix_fmt", "yuv420p"]
        threads = ["-threads", os.environ.get("FFMPEG_THREADS", "2")]
        made = _run(["ffmpeg", "-nostdin", "-y", *threads, "-i", source, "-map", "0:v:0", "-an", "-sn", "-dn", *how,
                     *threads, "-movflags", "+faststart", clip], folder)
        if made.returncode:
            raise video_sticker.ConversionError(made.stderr.strip()[-300:])
        tiles = min(TILES_MAX, max(8, math.ceil(duration)))
        # A long clip's key frames are enough for its frames, and far quicker to read.
        quick = ["-skip_frame", "nokey"] if duration > 120 else []
        made = _run(["ffmpeg", "-nostdin", "-y", *threads, *quick, "-i", clip, "-frames:v", "1", "-vf",
                     f"fps={tiles / duration:.6f},scale={TILE_SIDE}:{TILE_SIDE}:force_original_aspect_ratio=increase,"
                     f"crop={TILE_SIDE}:{TILE_SIDE},tpad=stop=-1:stop_mode=clone,tile={TILES_ACROSS}x{math.ceil(tiles / TILES_ACROSS)}",
                     "-q:v", "5", strip], folder)
        if made.returncode or not os.path.exists(strip):
            raise video_sticker.ConversionError(made.stderr.strip()[-300:])
        os.remove(source)
        return Clip(folder, duration, tiles)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


# ---- the server ----
class TrimApp(mini_app.PageServer):
    PAGE, PATH = PAGE, "/trim"

    def __init__(self, application, waiting_key: str):
        super().__init__(application)
        self.waiting_key = waiting_key
        self.clips: "dict[tuple, asyncio.Task]" = {}
        self.one_at_a_time = asyncio.Semaphore(1)
        self.tidying = None

    def routes(self, web) -> list:
        return [web.get("/trim", self.page), web.post("/trim/open", self.open), web.post("/trim/make", self.make),
                web.get(r"/trim/{key}/{name:clip\.mp4|strip\.jpg}", self.media)]

    async def start(self) -> None:
        await super().start()
        self.tidying = asyncio.create_task(self._keep_tidy())

    async def stop(self) -> None:
        if self.tidying is not None:
            self.tidying.cancel()
        await super().stop()
        for key in list(self.clips):
            self._forget(key)

    def _forget(self, key: tuple) -> None:
        task = self.clips.pop(key, None)
        if task is None:
            return
        if not task.done():
            task.cancel()
        elif not task.cancelled() and task.exception() is None:
            shutil.rmtree(task.result().folder, ignore_errors=True)

    def _tidy(self) -> None:
        done = [(task.result().at, key) for key, task in self.clips.items()
                if task.done() and not task.cancelled() and task.exception() is None]
        done.sort()
        for at, key in done[:max(0, len(done) - KEEP_MAX)] + [d for d in done if time.time() - d[0] > KEEP_SECONDS]:
            self._forget(key)

    async def _keep_tidy(self) -> None:
        while True:
            await asyncio.sleep(300)
            self._tidy()

    async def page(self, request):
        lang = request.query.get("lang")
        lang = lang if lang in i18n.STRINGS else "en"
        texts = {key.removeprefix("trim_"): i18n.t(lang, key, limit=video_sticker.MAX_DURATION_S)
                 for key in PAGE_TEXTS}
        # ConvertBot's page, in the same language; without a page there the link opens the bot's chat.
        convert = shared_features.sibling_username("convert")
        texts["advanced_link"] = f"https://t.me/{convert}?startapp={lang}" if convert else ""
        return self.filled(texts, LANG=lang, TITLE=texts["title"])

    async def media(self, request):
        for task in self.clips.values():
            if task.done() and not task.cancelled() and task.exception() is None:
                clip = task.result()
                if hmac.compare_digest(clip.key.encode(), request.match_info["key"].encode()):
                    clip.at = time.time()
                    return self.web.FileResponse(os.path.join(clip.folder, request.match_info["name"]))
        raise self.web.HTTPNotFound()

    def _no(self, status: int, lang: str, key: str):
        return self.web.json_response({"error": i18n.t(lang, key).split("\n")[0]}, status=status)

    # (user, language, token, offer, sent) of a request from the page, or the refusal to answer it with.
    async def _offer_of(self, request):
        try:
            sent = await request.json()
            token = str(sent["clip"])
        except (KeyError, TypeError, ValueError):
            raise self.web.HTTPBadRequest() from None
        user = self.who(request)
        if user is None:
            return self._no(401, "en", "trim_outside")
        data = self.application.user_data.get(user.id) or {}
        lang = data.get("lang") or "en"
        entry = (data.get(self.waiting_key) or {}).get(token)
        if not entry or "offer" not in entry or "owner_id" not in data:
            return self._no(410, lang, "video_fit_expired")
        return user, lang, token, entry, sent

    async def _prepared(self, file_id: str) -> Clip:
        async with self.one_at_a_time:
            raw = await sticker_ops.download(self.application.bot, file_id)
            return await asyncio.to_thread(prepare, bytes(raw))

    async def open(self, request):
        found = await self._offer_of(request)
        if not isinstance(found, tuple):
            return found
        user, lang, token, entry, _ = found
        if entry.get("made"):
            return self._no(410, lang, "video_fit_expired")
        self._tidy()
        key = (user.id, token)
        if key not in self.clips:
            self.clips[key] = asyncio.create_task(self._prepared(entry["item"]["file_id"]))
        task = self.clips[key]
        try:
            # Shielded: a page closed while it waits leaves the clip ready for the next opening.
            clip = await asyncio.shield(task)
        except Exception:
            logger.warning("Couldn't prepare a clip for trimming", exc_info=True)
            if self.clips.get(key) is task:
                self._forget(key)
            return self._no(500, lang, "trim_failed")
        clip.at = time.time()
        return self.web.json_response({
            "video": f"/trim/{clip.key}/clip.mp4", "strip": f"/trim/{clip.key}/strip.jpg", "duration": clip.duration,
            "tiles": clip.tiles, "across": TILES_ACROSS, "side": TILE_SIDE, "limit": video_sticker.MAX_DURATION_S,
            "speed": video_sticker.MAX_SPEED, "least": MIN_SECONDS, "cut": (entry.get("fit") or {}).get("cut"),
        })

    async def make(self, request):
        found = await self._offer_of(request)
        if not isinstance(found, tuple):
            return found
        user, lang, token, entry, sent = found
        cut = checked_cut(sent.get("start"), sent.get("end"))
        if cut is None:
            raise self.web.HTTPBadRequest()
        if lifecycle.is_paused():
            return self._no(503, lang, "restarting_send_again")
        # A second tap on the page's button changes nothing.
        if not entry.get("made"):
            entry["made"] = True
            message = Message(message_id=entry["offer"], date=datetime.now(timezone.utc),
                              chat=Chat(id=entry["item"]["chat"], type="private"))
            message.set_bot(self.application.bot)
            await self.hand_over(user, message, f"vfit:{token}:t{cut[0]:g}-{cut[1]:g}")
        self._forget((user.id, token))
        return self.web.json_response({"ok": True})


_app: "TrimApp | None" = None


async def start(application, waiting_key: str) -> None:
    global _app
    if mini_app.public_url():
        app = TrimApp(application, waiting_key)
        await app.start()
        _app = app


async def stop() -> None:
    global _app
    if _app is not None:
        app, _app = _app, None
        await app.stop()


# The "✂️ Trim" button, or None: no page is served, or not a private chat, where Telegram refuses such buttons.
def button(lang: str, chat_id: int, token: str) -> "InlineKeyboardButton | None":
    if _app is None or chat_id <= 0:
        return None
    return InlineKeyboardButton(i18n.t(lang, "btn_trim"),
                                web_app=WebAppInfo(f"{mini_app.public_url()}/trim?clip={token}&lang={lang}"))
