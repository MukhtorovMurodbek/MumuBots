# One HTTP client for the whole process, and the two ways this bot fetches media with it. The pool is small on purpose:
# this bot is never talking to more than a handful of hosts at once.
from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import os
import socket
import zlib

import httpx

# A real browser's UA.
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")

# One HTTP client for the process, and the check that only public addresses are fetched.
CRAWLER_UA = "TelegramBot (like TwitterBot)"

# Telegram refuses uploads over 50 MB without a local Bot API server.
MAX_RESPONSE_BYTES = int(os.environ.get("DBOT_MAX_DOWNLOAD_MB", "48")) * 1024 * 1024

CONNECT_TIMEOUT = float(os.environ.get("DBOT_CONNECT_TIMEOUT", "10"))
READ_TIMEOUT = float(os.environ.get("DBOT_READ_TIMEOUT", "30"))
# How long an address gets to answer when the host has another to try after it.
FAILOVER_CONNECT_TIMEOUT = 4.0


# Raised with a message that is safe to show the user as-is.
class FetchError(Exception):
    pass


# The server sent a body in an encoding this bot does not read (or one that did not decode).
class BadEncoding(FetchError):
    pass


# The server sent its body in far too many pieces for its size: see body_chunks().
class Trickle(BadEncoding):
    pass


ALLOW_PRIVATE_HOSTS = os.environ.get("DBOT_ALLOW_PRIVATE_HOSTS", "").strip().lower() in ("1", "true", "yes")


# ---- Only the public internet ----
class BlockedAddress(Exception):
    pass


# Whether an IP address is somewhere on the public internet: not this machine, a private network.
def is_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not ip.is_multicast)


# Every address `host` resolves to.
async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), CONNECT_TIMEOUT)
    addresses: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        if sockaddr[0] not in addresses:
            addresses.append(sockaddr[0])
    return addresses


# The addresses to try for `host`, all of them public.
async def public_addresses(host: str, port: int) -> list[str]:
    addresses = await _resolve(host, port)
    if not addresses:
        raise OSError(f"no address for {host}")
    if not ALLOW_PRIVATE_HOSTS:
        for address in addresses:
            if not is_public_address(address):
                raise BlockedAddress(f"{host} is not a public address")
    return addresses


# The transport `client()` uses: `inner` (an ordinary httpx transport) behind public_addresses().
def _guarded_transport(inner=None):
    class Refused(httpx.ConnectError):
        pass

    class PublicOnlyTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self._inner = inner or httpx.AsyncHTTPTransport(
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4,
                                    keepalive_expiry=30.0))

        async def handle_async_request(self, request):
            url = request.url
            # the ASCII form: it is also what TLS names
            host = url.raw_host.decode("ascii")
            port = url.port or (443 if url.scheme == "https" else 80)
            try:
                addresses = await public_addresses(host, port)
            except BlockedAddress as exc:
                raise Refused(str(exc), request=request) from None
            except (OSError, asyncio.TimeoutError) as exc:
                raise httpx.ConnectError(f"could not resolve {host}: {exc}", request=request) from exc
            # IPv4 first, the order kept otherwise.
            addresses = sorted(addresses, key=lambda address: ":" in address)
            failure = None
            for index, address in enumerate(addresses):
                extensions = dict(request.extensions)
                if url.scheme == "https":
                    extensions["sni_hostname"] = host
                if index < len(addresses) - 1:
                    # Another address is waiting: this one is not given all day.
                    timeouts = dict(extensions.get("timeout") or {})
                    if timeouts.get("connect") is not None:
                        timeouts["connect"] = min(timeouts["connect"], FAILOVER_CONNECT_TIMEOUT)
                        extensions["timeout"] = timeouts
                pinned = httpx.Request(request.method, url.copy_with(host=address),
                                       headers=request.headers, stream=request.stream,
                                       extensions=extensions)
                try:
                    response = await self._inner.handle_async_request(pinned)
                except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    failure = exc
                    continue
                return await _without_redirect_body(response)
            raise failure

        async def aclose(self):
            await self._inner.aclose()

    return PublicOnlyTransport()


_REDIRECTS = (301, 302, 303, 307, 308)


# A redirect, with its body thrown away unread; anything else, as it came.
async def _without_redirect_body(response):
    if response.status_code not in _REDIRECTS or "location" not in response.headers:
        return response
    await response.aclose()
    kept = [(k, v) for k, v in response.headers.multi_items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
    return httpx.Response(response.status_code, headers=kept, content=b"",
                          extensions=response.extensions)


_client: httpx.AsyncClient | None = None

# The only encodings this bot asks for.
ACCEPT_ENCODING = "gzip, deflate"


def client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT),
            headers={"User-Agent": UA, "Accept-Encoding": ACCEPT_ENCODING},
            transport=_guarded_transport(),
        )
    return _client


# Called from the bot's shutdown hook.
async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


# ---- Reading a body, with a ceiling on what it may become ----
# Decoded here, piece by piece: httpx would decode a whole compressed chunk at once, and 421 bytes can hold 512 MB.
_DECODE_BLOCK = 64 * 1024


# Every Content-Encoding token that names a real encoding.
_KNOWN_ENCODINGS = ("gzip", "x-gzip", "deflate", "br", "zstd", "compress", "x-compress")


# The real encodings a body was sent in, lower-cased.
def _content_encodings(response) -> list[str]:
    names = [part.strip() for part in response.headers.get("content-encoding", "").lower().split(",")]
    return [name for name in names if name in _KNOWN_ENCODINGS]


# One gzip or deflate body, decompressed a bounded piece at a time.
class _Inflater:
    def __init__(self, limit: int, too_big, deflate: bool):
        self.limit = limit
        self.too_big = too_big
        self.deflate = deflate
        # decoded bytes handed out so far
        self.total = 0
        # the compressed stream has ended
        self.finished = False
        # the first call still gets a second chance
        self._first = deflate
        # deflate's first bytes, held until there are two to judge by
        self._head = b""
        self.d = zlib.decompressobj() if deflate else zlib.decompressobj(16 + zlib.MAX_WBITS)

    # max_length for the next call.
    def _room(self) -> int:
        return max(min(self.limit - self.total + 1, _DECODE_BLOCK), 1)

    def _decompress(self, data: bytes, room: int) -> bytes:
        try:
            return self.d.decompress(data, room)
        except zlib.error:
            if not self._first:
                raise BadEncoding("The server sent a body that did not decode.") from None
        # "deflate" is zlib-wrapped by the standard and raw by habit; servers send both.
        self._first = False
        self.d = zlib.decompressobj(-zlib.MAX_WBITS)
        try:
            return self.d.decompress(data, room)
        except zlib.error:
            raise BadEncoding("The server sent a body that did not decode.") from None

    # Decoded pieces of `data`, none over _DECODE_BLOCK, until zlib has nothing more to give for it. Raises too_big()
    # the moment the total is over the limit.
    def _drain(self, data: bytes):
        room = self._room()
        out = self._decompress(data, room)
        if data:
            self._first = False
        while True:
            self.total += len(out)
            if self.total > self.limit:
                raise self.too_big()
            if out:
                yield out
            if self.d.eof:
                # The stream is complete.
                self.finished = True
                return
            if self.d.unconsumed_tail or len(out) == room:
                room = self._room()
                out = self._decompress(self.d.unconsumed_tail, room)
            else:
                return

    def feed(self, data: bytes):
        if self._first and data:
            data = self._head + data
            if len(data) < 2:
                self._head = data
                return
            self._head = b""
        if data and not self.finished:
            yield from self._drain(data)

    def finish(self):
        # (A single byte still held back here is the whole body: no deflate stream is that short, so it is a truncated
        # one, which is accepted as it always was -- it gives nothing.)
        if not self.finished:
            yield from self._drain(b"")


# The body of a streamed `response`, decoded, in pieces.
async def body_chunks(response, limit: int, too_big):
    names = _content_encodings(response)
    if not names:
        inflater = None
    elif names in (["gzip"], ["x-gzip"]):
        inflater = _Inflater(limit, too_big, deflate=False)
    elif names == ["deflate"]:
        inflater = _Inflater(limit, too_big, deflate=True)
    else:
        raise BadEncoding("The server sent a body in an encoding this bot does not read.")
    total = 0
    if response.is_stream_consumed:
        content = response.content
        if len(content) > limit:
            raise too_big()
        if content:
            yield content
        return
    # What a compressed body may weigh *before* decoding.
    raw_cap = limit + limit // 50 + 64 * 1024
    raw_total = 0
    pieces_left = limit // 1024 + 1024
    raw_chunks = response.aiter_raw()
    try:
        async for raw in raw_chunks:
            pieces_left -= 1
            if pieces_left < 0:
                raise Trickle("The server sent its answer in pieces too small to read.")
            if inflater is None:
                total += len(raw)
                if total > limit:
                    raise too_big()
                if raw:
                    yield raw
                continue
            raw_total += len(raw)
            if raw_total > raw_cap:
                raise too_big()
            for piece in inflater.feed(raw):
                yield piece
            if inflater.finished:
                return
        if inflater is not None:
            for piece in inflater.finish():
                yield piece
    finally:
        await raw_chunks.aclose()


# A whole small document, read under a ceiling, as an ordinary `httpx.Response`.
async def read_page(method: str, url: str, *, limit: int, too_big, declared_too_big=None,
                    **kwargs) -> httpx.Response:
    async with client().stream(method, url, **kwargs) as resp:
        declared = resp.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise (declared_too_big(int(declared)) if declared_too_big else too_big())
        body = bytearray()
        async for chunk in body_chunks(resp, limit, too_big):
            body += chunk
        # The body is decoded already (gzip and friends).
        kept = [(k, v) for k, v in resp.headers.multi_items()
                if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
        done = httpx.Response(resp.status_code, headers=kept, content=bytes(body),
                              request=resp.request)
        done.history = list(resp.history)
        return done


# GET a URL into memory, refusing anything that would not fit in a Telegram upload anyway.
async def fetch_bytes(url: str, limit: int = MAX_RESPONSE_BYTES,
                      headers: dict | None = None) -> bytes:
    def too_big():
        return FetchError("That file is too big to send through Telegram.")

    async with client().stream("GET", url, headers=headers or {}) as response:
        response.raise_for_status()
        declared = response.headers.get("content-length")
        if declared and int(declared) > limit:
            raise too_big()
        chunks: list[bytes] = []
        async for chunk in body_chunks(response, limit, too_big):
            chunks.append(chunk)
    return b"".join(chunks)


# How far past the ceiling a server's guess at a file's length (Estimated-Content-Length) has to be before the file is
# refused unread.
ESTIMATE_SLACK = 1.25


# Over the size ceiling this download was given.
class TooLarge(FetchError):
    def __init__(self, message: str = "", size: "int | None" = None):
        super().__init__(message)
        self.size = size


# Same, but to disk, for the things that are too big to want in memory.
MOVING: contextvars.ContextVar = contextvars.ContextVar("download_moving", default=None)


async def stream_to_file(url: str, path: str, limit: int = MAX_RESPONSE_BYTES,
                         headers: dict | None = None) -> int:
    def too_big(size: "int | None" = None):
        return TooLarge("That file is too big to send through Telegram.", size)

    total = 0
    moving = MOVING.get()
    with open(path, "wb") as out:
        async with client().stream("GET", url, headers=headers or {}) as response:
            response.raise_for_status()
            declared = response.headers.get("content-length")
            if declared and int(declared) > limit:
                raise too_big(int(declared))
            # A relay that builds the file while it sends it (cobalt's tunnel) cannot say how long it will be.
            guessed = response.headers.get("estimated-content-length")
            if guessed and guessed.isdigit() and int(guessed) > limit * ESTIMATE_SLACK:
                raise too_big(int(guessed))
            async for chunk in body_chunks(response, limit, too_big):
                total += len(chunk)
                out.write(chunk)
                if moving is not None:
                    moving.note(path, total, declared or (guessed if guessed and guessed.isdigit() else 0))
    return total
