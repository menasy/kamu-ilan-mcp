"""The only way this server talks to the announcement sites.

Only the listed hosts over HTTPS, one request at a time per host, a pause between
requests, few retries and none when a site refuses. Answers are asked for with
gzip to spare the sites, and unpacked in small steps so that a small answer cannot
grow huge.
Error messages quote nothing a server sent.
"""

import asyncio
import io
import time
import zlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Self, cast

import httpx

from .sources.base import SourceError

ALLOWED_HOSTS = frozenset(
    {
        "kamuilan.sbb.gov.tr",
        "kariyerkapisi.gov.tr",
        "api.kariyerkapisi.gov.tr",
        "www.kamuik.com",
        "osym.gov.tr",
        "dokuman.osym.gov.tr",
    }
)
MAX_BYTES = 20 * 1024 * 1024
TIMEOUT_SECONDS = 25.0
PAUSE_SECONDS = 1.0
RETRIES = 2
MAX_REDIRECTS = 5
INFLATE_STEP = 64 * 1024  # most unpacked at once
USER_AGENT = "kamu-ilan-mcp/0.1"

_REJECTED = b"<title>Request Rejected</title>"


def _allowed(url: httpx.URL) -> bool:
    return (
        url.scheme == "https"
        and url.host in ALLOWED_HOSTS
        and url.port in (None, 443)
        and not url.userinfo
    )


class _Retryable(Exception):
    def __init__(self, error: SourceError) -> None:
        super().__init__(error.message)
        self.error = error


class PoliteClient:
    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"},
            follow_redirects=False,
        )
        self._sleep = sleep
        self._clock = clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._finished: dict[str, float] = {}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        url: str,
        *,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """Send one request; a status of 200-299 or 304 is returned, the rest raise."""
        try:
            request = self._client.build_request(method, url, json=json, headers=headers)
        except (httpx.InvalidURL, ValueError) as error:
            raise SourceError("changed", "Adres geçersiz.") from error
        if not _allowed(request.url):
            raise SourceError("changed", "İzin verilmeyen adrese istek yapılmadı.")
        host = request.url.host
        # Quoted in errors instead of a redirect target, which the server chooses.
        address = f"{host}{request.url.path}"
        async with self._locks.setdefault(host, asyncio.Lock()):
            for _ in range(MAX_REDIRECTS + 1):
                response = await self._send_with_retries(request)
                next_request = response.next_request
                if next_request is None:
                    return self._checked(response, address)
                if not _allowed(next_request.url) or next_request.url.host != host:
                    raise SourceError("changed", f"{host} başka bir adrese yönlendirdi.")
                request = next_request
            raise SourceError("changed", f"{host} sürekli yönlendiriyor.")

    async def _send_with_retries(self, request: httpx.Request) -> httpx.Response:
        for attempt in range(RETRIES + 1):
            try:
                return await self._send(request)
            except _Retryable as failure:
                if attempt == RETRIES:
                    raise failure.error from failure
        raise AssertionError("unreachable")

    async def _send(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if (finished := self._finished.get(host)) is not None:
            wait = finished + PAUSE_SECONDS - self._clock()
            if wait > 0:
                await self._sleep(wait)
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                response = await self._read(request)
        except (httpx.TimeoutException, TimeoutError) as error:
            raise _Retryable(SourceError("timeout", f"{host} zamanında yanıt vermedi.")) from error
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
            # Output defangs "www.", which would read as "www .kamuik.com".
            name = host.removeprefix("www.")
            failure = SourceError("network", f"{name} adresine bağlanılamadı.")
            # A server may close a connection it kept open; reading again is safe.
            if isinstance(error, httpx.RemoteProtocolError) and request.method == "GET":
                raise _Retryable(failure) from error
            raise failure from error
        finally:
            self._finished[host] = self._clock()
        if response.status_code >= 500:
            message = f"{host} sunucu hatası verdi ({response.status_code})."
            raise _Retryable(SourceError("network", message))
        return response

    async def _read(self, request: httpx.Request) -> httpx.Response:
        """Read the body while counting its bytes, so the cap holds."""
        response = await self._client.send(request, stream=True)
        try:
            body = await self._body(response, request.url.host)
        finally:
            await response.aclose()
        headers = response.headers.copy()
        for name in ("content-encoding", "content-length", "transfer-encoding"):
            headers.pop(name, None)
        read = httpx.Response(response.status_code, headers=headers, content=body, request=request)
        read.next_request = response.next_request
        return read

    async def _body(self, response: httpx.Response, host: str) -> bytes:
        status = response.status_code
        # The status alone decides these: nothing in their bodies is needed.
        if status in (403, 429) or status >= 500:
            return b""
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("identity", "gzip"):
            raise SourceError("changed", f"{host} istenmeyen bir sıkıştırma kullandı.")
        inflater = zlib.decompressobj(wbits=31) if encoding == "gzip" else None
        too_large = SourceError("too_large", f"{host} yanıtı çok büyük.")
        broken = SourceError("changed", f"{host} bozuk sıkıştırılmış yanıt verdi.")
        # ``getvalue`` hands over this buffer itself, so the body is never held twice.
        body = io.BytesIO()
        received = 0
        # The stream gives bytes as sent; httpx's own decoding has no output bound.
        async for chunk in cast(httpx.AsyncByteStream, response.stream):
            received += len(chunk)
            if received > MAX_BYTES:
                raise too_large
            if inflater is None:
                body.write(chunk)
            else:
                try:
                    while True:
                        piece = inflater.decompress(chunk, INFLATE_STEP)
                        body.write(piece)
                        if body.tell() > MAX_BYTES:
                            raise too_large
                        if inflater.unused_data:
                            raise broken
                        chunk = inflater.unconsumed_tail
                        if inflater.eof or (not chunk and len(piece) < INFLATE_STEP):
                            break
                except zlib.error as error:
                    raise broken from error
            if body.tell() > MAX_BYTES:
                raise too_large
        # A "304 Not Modified" may name the encoding and send nothing.
        if inflater is not None and not inflater.eof and not (status == 304 and not received):
            raise broken
        return body.getvalue()

    def _checked(self, response: httpx.Response, address: str) -> httpx.Response:
        host = response.request.url.host
        status = response.status_code
        if status in (403, 429) or _REJECTED in response.content[:2000]:
            raise SourceError("blocked", f"{host} isteği reddetti ({status}).")
        if not (response.is_success or status == 304):
            raise SourceError("changed", f"{address} beklenmeyen yanıt verdi ({status}).")
        return response
