# The page behind the menu button: a file is chosen on it, edited (edits.py) and given a format, and the result comes in
# the chat. What is uploaded waits exactly as a file sent to the chat does, and "Convert" is a tap on the bot's own
# button (mini_app.py). The picture on the page is the file on the device: nothing is sent back to be shown.
import asyncio
import logging
import secrets
import time
from pathlib import Path
from urllib.parse import unquote

from telegram.error import BadRequest, Forbidden

import big_files
import convert_utils
import edits
import formats
import i18n
import jobs
import lifecycle
import mini_app

logger = logging.getLogger(__name__)

PAGE = Path(__spec__.origin if __spec__ else __file__).resolve().parent / "tools_page"
CHUNK = 256 * 1024
PIECE = 8 * 1024 * 1024
# A connection that sends nothing for this long is given up, and an upload whose next piece does not come.
SILENCE_S, NEXT_PIECE_S, PIECE_S = 60, 120, 300


class _No(Exception):
    def __init__(self, status: int, text: str, **more):
        super().__init__(text)
        # the line of a problem's code (i18n.t) is for the chat
        self.status, self.answer = status, {"error": text.split("\n")[0], **more}


class _Upload:
    def __init__(self, name: str, ext: str, size: int, path: Path, reservation):
        self.name, self.ext, self.size, self.path, self.reservation = name, ext, size, path, reservation
        self.key, self.got, self.coming, self._timer = secrets.token_urlsafe(12), 0, 0, None
        # twice what a file sent to the chat gets
        self.until = time.monotonic() + 2 * big_files.transfer_limit_s(size)

    def wait(self, give_up) -> None:
        if self._timer is not None:
            self._timer.cancel()
        left = max(0, min(NEXT_PIECE_S, self.until - time.monotonic()))
        self._timer = asyncio.get_running_loop().call_later(left, give_up) if give_up else None


class ToolsApp(mini_app.PageServer):
    PAGE, PATH = PAGE, "/tools"

    def __init__(self, application, bot):
        super().__init__(application)
        # bot.py itself: it imports this module
        self.bot = bot
        self.uploads: "dict[int, _Upload]" = {}

    async def stop(self) -> None:
        await super().stop()
        for user_id in list(self.uploads):
            self._drop(user_id)

    def routes(self, web) -> list:
        return [web.get("/tools", self.page), web.post("/tools/hello", self.answered(self.hello)),
                web.post("/tools/file", self.answered(self.file)), web.post("/tools/quote", self.answered(self.quote)),
                web.post("/tools/convert", self.answered(self.convert))]

    # A handler given who asks and their language, answering with a dict or _No.
    def answered(self, handler):
        async def answer(request):
            user = self.who(request)
            if user is None:
                return self.web.json_response({"error": ""}, status=401)
            context = self.application.context_types.context(self.application, user.id, user.id)
            lang = await i18n.get_lang(user.id, context)
            try:
                return self.web.json_response(await handler(request, user, context, lang))
            except _No as no:
                return self.web.json_response(no.answer, status=no.status)
        return answer

    # Every language: which one is known only when Telegram has said who opened the page.
    async def page(self, request):
        texts = {lang: {key.removeprefix("tools_"): text for key, text in table.items() if key.startswith("tools_")}
                 for lang, table in i18n.STRINGS.items()}
        return self.filled(texts)

    async def hello(self, request, user, context, lang) -> dict:
        return {"lang": lang, "limit": convert_utils.max_file_mb_in(user.id), "bot": self.application.bot.first_name,
                "link": f"https://t.me/{self.application.bot.username}", "speeds": edits.SPEEDS,
                "shortest": edits.SHORTEST_S, "piece": PIECE}

    # ---- the file ----
    # It comes in pieces, each a request of its own: Railway gives a request five minutes to arrive, and a phone's
    # connection breaks. The last one is answered with what was found in the file.
    async def file(self, request, user, context, lang) -> dict:
        if lifecycle.is_paused():
            raise _No(503, i18n.t(lang, "restarting_send_again"))
        key, length = request.headers.get("X-Upload"), request.content_length or 0
        try:
            at, size = int(request.headers.get("X-At", "0")), int(request.headers["X-File-Size"])
        except (KeyError, ValueError):
            raise self.web.HTTPBadRequest() from None
        upload = self.uploads.get(user.id) if key else await self._begin(request, user, context, lang, size)
        if upload is None or (key and upload.key != key):
            raise _No(410, i18n.t(lang, "tools_failed"))
        upload.wait(None)
        upload.coming += 1
        try:
            if not (0 < length <= PIECE and 0 <= at <= upload.got and at + length <= upload.size):
                raise self.web.HTTPBadRequest()
            async with (lifecycle.busy(user.id, i18n.t(lang, "restarting_send_again")),
                        asyncio.timeout(min(PIECE_S, upload.until - time.monotonic()))):
                await self._save(request, upload, at, length)
        except (TimeoutError, ConnectionError):
            raise self.web.HTTPRequestTimeout() from None
        finally:
            upload.coming -= 1
            if self.uploads.get(user.id) is upload and not upload.coming:
                upload.wait(lambda: self._drop(user.id))
        if self.uploads.get(user.id) is not upload:
            raise _No(410, i18n.t(lang, "tools_failed"))
        if upload.got < upload.size:
            return {"upload": upload.key, "got": upload.got}
        return await self._found(user, context, lang, self.uploads.pop(user.id))

    async def _begin(self, request, user, context, lang: str, size: int) -> "_Upload":
        bot, name = self.bot, unquote(request.headers.get("X-File-Name", ""))[-200:]
        ext = bot._ext_of(name, "")
        if size <= 0:
            raise _No(400, i18n.t(lang, "tools_empty"))
        if not formats.is_supported_source(ext):
            raise _No(415, i18n.t(lang, "unsupported_format", ext=ext) if ext else i18n.t(lang, "tools_no_format"))
        limit_mb = convert_utils.max_file_mb_in(user.id)
        if size > limit_mb * 1024 * 1024:
            raise _No(413, bot._too_large_text(lang, size, limit_mb))
        # What waited from before gives up its room first, as when a new file is sent to the chat.
        self._drop(user.id)
        bot._discard_pending(context)
        reservation, refusal = await bot._promise_room(user.id, size, lang)
        if refusal:
            raise _No(507, refusal)
        self._drop(user.id)
        upload = self.uploads[user.id] = _Upload(name, ext, size, bot._new_upload_path(user.id, ext), reservation)
        upload.path.touch()
        return upload

    async def _save(self, request, upload: "_Upload", at: int, length: int) -> None:
        end = at + length
        with open(upload.path, "r+b") as out:
            out.seek(at)
            while at < end and (chunk := await asyncio.wait_for(request.content.read(CHUNK), SILENCE_S)):
                await asyncio.to_thread(out.write, chunk)
                at += len(chunk)
        if at != end:
            raise self.web.HTTPBadRequest()
        upload.got = max(upload.got, end)

    def _drop(self, user_id: int) -> None:
        upload = self.uploads.pop(user_id, None)
        if upload is not None:
            upload.wait(None)
            jobs.release_storage(upload.reservation)
            self.bot._unlink(upload.path)

    async def _found(self, user, context, lang: str, upload: "_Upload") -> dict:
        bot, path = self.bot, upload.path
        upload.wait(None)
        try:
            try:
                state = await bot.look_at(lang, [path], upload.ext, user.id)
            except bot.Refused as refusal:
                raise _No(422, str(refusal)) from None
            state["page"], state["name"] = secrets.token_urlsafe(12), upload.name
            state["kind"] = kind = edits.kind_of(state["src_ext"], state["animated"])
            state["seconds"] = None
            if kind in (formats.VIDEO, formats.AUDIO):
                state["seconds"] = (await asyncio.to_thread(convert_utils.media_length, path)).seconds
            answer = self._shown(lang, state)
            # A file sent to the chat meanwhile gives way to this one.
            bot._discard_pending(context)
            context.user_data["convert"], path = state, None
            return answer
        finally:
            jobs.release_storage(upload.reservation)
            if path is not None:
                bot._unlink(path)

    def _shown(self, lang: str, state: dict) -> dict:
        kind, own = state["kind"], state["src_ext"]
        short_only = [target for target in state["too_long"] if edits.writes(kind, target)]
        targets = [*self.bot._offered_targets(state), *short_only]
        if edits.writes(kind, own):
            targets.insert(0, own)
        long_note = i18n.t(lang, "animation_too_long_note", formats=", ".join(t.upper() for t in state["too_long"]),
                           seconds=round(convert_utils.ANIMATION_MAX_SECONDS)) if state["too_long"] else None
        return {
            "file": state["page"], "kind": kind, "own": own, "size": state["size"], "seconds": state["seconds"],
            "targets": [{"ext": target, "label": i18n.target_label(lang, target),
                         "edits": edits.writes(kind, target)} for target in targets],
            "short_only": short_only, "short": convert_utils.ANIMATION_MAX_SECONDS,
            "notes": [note.split("\n")[0] for note in state["notes"] if note != long_note],
        }

    # ---- the choice ----
    # (what waits, target, edit, price, size of the part, size expected) of a request, or _No.
    async def _chosen(self, request, context, lang: str) -> tuple:
        try:
            sent = await request.json()
            target = formats.normalise(str(sent["target"]))
            token = str(sent["file"])
        except (KeyError, TypeError, ValueError):
            raise self.web.HTTPBadRequest() from None
        state = context.user_data.get("convert") or {}
        if (state.get("page") != token or state.get("state") != "awaiting_format"
                or not all(Path(path).exists() for path in state["paths"])):
            raise _No(410, i18n.t(lang, "conversion_expired"))
        kind, whole = state["kind"], state["seconds"]
        try:
            edit = edits.read(sent.get("edit"), kind, whole)
        except ValueError:
            raise self.web.HTTPBadRequest() from None
        offered = target in self.bot._offered_targets(state)
        if target in state["too_long"]:
            offered = (edit.seconds(whole) or whole) <= convert_utils.ANIMATION_MAX_SECONDS
        if edit != edits.NONE:
            offered = (offered or target == state["src_ext"]) and edits.writes(kind, target)
        if not offered:
            raise _No(409, i18n.t(lang, "not_for_this_file"))
        part = state["size"]
        if edit.cut and whole:
            part = max(1, int(part * min(1.0, (edit.cut[1] - edit.cut[0]) / whole)))
        price, est_out = convert_utils.price_for_job(state["src_ext"], target, part, state["pages"],
                                                     state["ocr_pages"], 1)
        return state, target, edit, price, part, est_out, sent

    async def quote(self, request, user, context, lang) -> dict:
        _, _, _, price, _, est_out, _ = await self._chosen(request, context, lang)
        return {"price": price, "size": est_out}

    async def convert(self, request, user, context, lang) -> dict:
        state, target, edit, price, part, est_out, sent = await self._chosen(request, context, lang)
        if lifecycle.is_paused():
            raise _No(503, i18n.t(lang, "restarting_send_again"))
        # Only the price that was on the button is agreed to.
        if sent.get("price") != price:
            raise _No(409, i18n.t(lang, "tools_price_changed"), price=price, size=est_out)
        if time.time() - state.get("handed", 0) < 5:
            return {"ok": True}
        state["handed"] = time.time()
        text = f"{state['name'] or state['src_ext'].upper()} → {i18n.target_label(lang, target)}"
        try:
            message = await self.application.bot.send_message(user.id, text)
        except (Forbidden, BadRequest):
            # Never started, or blocked: the page asks to be allowed to write.
            state.pop("handed")
            raise _No(403, i18n.t(lang, "tools_may_not_write"), write=True) from None
        except Exception:
            state.pop("handed")
            raise
        state.update(target_ext=target, price=price, est_out=est_out, part_size=part,
                     edit=None if edit == edits.NONE else edit._asdict())
        await self.hand_over(user, message, "convgo")
        return {"ok": True}


_app: "ToolsApp | None" = None


async def start(application, bot) -> None:
    global _app
    if mini_app.public_url():
        app = ToolsApp(application, bot)
        await app.start()
        _app = app


async def stop() -> None:
    global _app
    if _app is not None:
        app, _app = _app, None
        await app.stop()


# The page's address, or "" when none is served.
def url() -> str:
    return f"{mini_app.public_url()}/tools" if _app is not None else ""
