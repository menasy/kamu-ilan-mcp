"""The only way this server talks to the announcement sites.

Only the listed hosts over HTTPS, one request at a time per host, a pause between
requests, few retries and none when a site refuses. Answers are asked for
uncompressed and compressed ones are refused, so a small answer cannot grow huge.
Error messages quote nothing a server sent.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Self

import httpx

from .sources.base import SourceError

ALLOWED_HOSTS = frozenset(
    {
        "kamuilan.sbb.gov.tr",
        "kariyerkapisi.gov.tr",
        "api.kariyerkapisi.gov.tr",
        "www.kamuik.com",
    }
)
MAX_BYTES = 20 * 1024 * 1024
TIMEOUT_SECONDS = 25.0
PAUSE_SECONDS = 1.0
RETRIES = 2
MAX_REDIRECTS = 5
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
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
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
            raise SourceError("network", f"{host} adresine bağlanılamadı.") from error
        finally:
            self._finished[host] = self._clock()
        if response.status_code >= 500:
            message = f"{host} sunucu hatası verdi ({response.status_code})."
            raise _Retryable(SourceError("network", message))
        return response

    async def _read(self, request: httpx.Request) -> httpx.Response:
        """Read the body while counting decoded bytes, so the cap holds."""
        response = await self._client.send(request, stream=True)
        try:
            host = request.url.host
            if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                if response.status_code in (403, 429):
                    raise SourceError("blocked", f"{host} isteği reddetti.")
                raise SourceError("changed", f"{host} istenmediği hâlde sıkıştırılmış yanıt verdi.")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise SourceError("too_large", f"{host} yanıtı çok büyük.")
        finally:
            await response.aclose()
        headers = response.headers.copy()
        for name in ("content-encoding", "content-length", "transfer-encoding"):
            headers.pop(name, None)
        read = httpx.Response(
            response.status_code, headers=headers, content=bytes(body), request=request
        )
        read.next_request = response.next_request
        return read

    def _checked(self, response: httpx.Response, address: str) -> httpx.Response:
        host = response.request.url.host
        status = response.status_code
        if status in (403, 429) or _REJECTED in response.content[:2000]:
            raise SourceError("blocked", f"{host} isteği reddetti ({status}).")
        if not (response.is_success or status == 304):
            raise SourceError("changed", f"{address} beklenmeyen yanıt verdi ({status}).")
        return response
