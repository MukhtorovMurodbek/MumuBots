# What every page opened inside Telegram (a Mini App) shares: its address, who opened it, its server, and handing what
# was chosen on it to the bot. On when the bot has a public address: RAILWAY_PUBLIC_DOMAIN, or MINI_APP_URL.
import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import parse_qsl

from telegram import CallbackQuery, Message, Update, User

logger = logging.getLogger(__name__)

PORT = int(os.environ.get("PORT") or "8080")
HOST = os.environ.get("MINI_APP_HOST") or "0.0.0.0"
SIGNED_IN_SECONDS = 24 * 3600

# blob: is a file the person chose, shown to them without leaving the device.
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' blob:; "
        "media-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors https://web.telegram.org https://*.telegram.org"),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


def public_url() -> str:
    given = (os.environ.get("MINI_APP_URL") or "").strip().rstrip("/")
    domain = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip()
    return given or (f"https://{domain}" if domain else "")


# The Telegram user behind a page's initData, or None: https://core.telegram.org/bots/webapps#validating-data
def signed_in(init_data: str, bot_token: str) -> "User | None":
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        given = fields.pop("hash")
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        lines = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        if not hmac.compare_digest(hmac.new(secret, lines.encode(), hashlib.sha256).hexdigest(), given):
            return None
        if time.time() - int(fields["auth_date"]) > SIGNED_IN_SECONDS:
            return None
        user = json.loads(fields["user"])
        return User(id=int(user["id"]), first_name=str(user.get("first_name") or ""), is_bot=False,
                    last_name=user.get("last_name"), username=user.get("username"),
                    language_code=user.get("language_code"))
    except (KeyError, TypeError, ValueError):
        return None


# There is no tap to answer: words meant for its pop-up go into the chat.
class PageTap(CallbackQuery):
    __slots__ = ()

    async def answer(self, text=None, *args, **kwargs) -> bool:
        if text:
            await self.get_bot().send_message(self.message.chat_id, text)
        return True


# What a tap on a button with this data under this message would send.
def tap(bot, user: User, message: Message, data: str) -> Update:
    user.set_bot(bot)
    query = PageTap(id="page", from_user=user, chat_instance="page", data=data, message=message)
    query.set_bot(bot)
    update = Update(update_id=0, callback_query=query)
    update.set_bot(bot)
    return update


class PageServer:
    PAGE: Path
    PATH: str

    def __init__(self, application):
        self.application = application
        self.runner = None

    def routes(self, web) -> list:
        raise NotImplementedError

    # aiohttp is only imported when there is a page to serve.
    async def start(self) -> None:
        from aiohttp import web
        self.web = web
        server = web.Application(client_max_size=16 * 1024, middlewares=[self._headers()])
        server.add_routes([*self.routes(web), web.get(self.PATH + r"/{name:app\.js|style\.css}", self._static)])
        # Three seconds: what comes after this in the bot's shutdown has to fit too.
        runner = web.AppRunner(server, access_log=None, handle_signals=False, shutdown_timeout=3)
        await runner.setup()
        try:
            await web.TCPSite(runner, HOST, PORT).start()
        except OSError:
            await runner.cleanup()
            raise
        self.runner = runner
        logger.info("The page %s is served on port %d.", self.PATH, PORT)

    async def stop(self) -> None:
        if self.runner is not None:
            runner, self.runner = self.runner, None
            await runner.cleanup()

    def _headers(self):
        @self.web.middleware
        async def add(request, handler):
            try:
                response = await handler(request)
            except self.web.HTTPException as exc:
                exc.headers.update(HEADERS)
                raise
            response.headers.update(HEADERS)
            return response
        return add

    async def _static(self, request):
        return self.web.FileResponse(self.PAGE / request.match_info["name"])

    # index.html with __NAME__ filled in; __TEXTS__ becomes JSON for the page's script.
    def filled(self, texts: dict, **values):
        html = (self.PAGE / "index.html").read_text(encoding="utf-8")
        for name, value in values.items():
            html = html.replace(f"__{name}__", value)
        return self.web.Response(text=html.replace("__TEXTS__", json.dumps(texts).replace("<", "\\u003c")),
                                 content_type="text/html")

    def who(self, request) -> "User | None":
        return signed_in(request.headers.get("Authorization", "").removeprefix("tma "), self.application.bot.token)

    async def hand_over(self, user: User, message: Message, data: str) -> None:
        await self.application.update_queue.put(tap(self.application.bot, user, message, data))
