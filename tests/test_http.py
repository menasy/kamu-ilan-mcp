import asyncio

import httpx
import pytest

from kamu_ilan_mcp.http import MAX_BYTES, PoliteClient
from kamu_ilan_mcp.sources.base import SourceError

SBB = "https://kamuilan.sbb.gov.tr/"
KK = "https://kariyerkapisi.gov.tr/RSS"


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make(handler, clock: FakeClock | None = None) -> PoliteClient:
    clock = clock or FakeClock()
    return PoliteClient(transport=httpx.MockTransport(handler), sleep=clock.sleep, clock=clock)


def counting(*responses):
    """A handler that records requests and answers them in turn (the last one repeats)."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        answer = responses[min(len(seen), len(responses)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], headers=answer[1], content=answer[2])

    return handler, seen


def ok(body: bytes = b"ok"):
    return (200, {}, body)


async def error_of(client: PoliteClient, url: str) -> SourceError:
    with pytest.raises(SourceError) as caught:
        await client.request("GET", url)
    return caught.value


@pytest.mark.anyio
@pytest.mark.parametrize(
    "url",
    [
        "https://www.iskur.gov.tr/",
        "http://kamuilan.sbb.gov.tr/",
        "https://kamuilan.sbb.gov.tr.evil.example/",
        "https://kamuilan.sbb.gov.tr@evil.example/",
        "https://kamuilan.sbb.gov.tr:8443/",
    ],
)
async def test_disallowed_address_raises_before_a_request(url):
    handler, seen = counting(ok())
    async with make(handler) as client:
        await error_of(client, url)
    assert seen == []


@pytest.mark.anyio
async def test_cross_host_redirect_raises_without_following():
    handler, seen = counting((302, {"location": "https://evil.example/x"}, b""))
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == "changed"
    assert len(seen) == 1


@pytest.mark.anyio
async def test_redirect_between_allowed_hosts_is_also_refused():
    handler, seen = counting((302, {"location": KK}, b""))
    async with make(handler) as client:
        await error_of(client, SBB)
    assert len(seen) == 1


@pytest.mark.anyio
async def test_same_host_redirect_is_followed():
    handler, seen = counting((302, {"location": "/yeni"}, b""), ok(b"done"))
    async with make(handler) as client:
        response = await client.request("GET", SBB)
    assert response.content == b"done"
    assert str(seen[1].url) == "https://kamuilan.sbb.gov.tr/yeni"


@pytest.mark.anyio
async def test_endless_redirect_stops():
    handler, seen = counting((302, {"location": "/a"}, b""))
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == "changed"
    assert len(seen) <= 6


@pytest.mark.anyio
@pytest.mark.parametrize("status", [403, 429])
async def test_block_is_attempted_once(status):
    handler, seen = counting((status, {}, b""))
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == "blocked"
    assert len(seen) == 1


@pytest.mark.anyio
async def test_rejection_page_with_status_200_is_a_block():
    page = b"<html><head><title>Request Rejected</title></head><body></body></html>"
    handler, seen = counting(ok(page))
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == "blocked"
    assert len(seen) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answer", "kind"),
    [((503, {}, b""), "network"), (httpx.ReadTimeout("slow"), "timeout")],
)
async def test_server_error_and_timeout_are_retried_twice(answer, kind):
    handler, seen = counting(answer)
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == kind
    assert len(seen) == 3


@pytest.mark.anyio
async def test_retry_can_succeed():
    handler, _ = counting((500, {}, b""), ok(b"done"))
    async with make(handler) as client:
        assert (await client.request("GET", SBB)).content == b"done"


@pytest.mark.anyio
async def test_connection_error_is_not_retried():
    handler, seen = counting(httpx.ConnectError("down"))
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == "network"
    assert len(seen) == 1


@pytest.mark.anyio
async def test_missing_page_reports_a_changed_site():
    handler, seen = counting((404, {}, b"<html>404</html>"))
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == "changed"
    assert len(seen) == 1


@pytest.mark.anyio
async def test_not_modified_is_returned():
    handler, _ = counting((304, {}, b""))
    async with make(handler) as client:
        assert (await client.request("GET", SBB)).status_code == 304


@pytest.mark.anyio
async def test_oversized_body_is_refused():
    handler, _ = counting(ok(b"x" * (MAX_BYTES + 1)))
    async with make(handler) as client:
        assert (await error_of(client, SBB)).kind == "too_large"


@pytest.mark.anyio
async def test_uncompressed_answers_are_asked_for():
    handler, seen = counting(ok())
    async with make(handler) as client:
        await client.request("GET", SBB)
    assert seen[0].headers["accept-encoding"] == "identity"


class Untouchable(httpx.AsyncByteStream):
    """A body that must never be read; a handler's ``content=`` would be decoded early."""

    async def __aiter__(self):
        raise AssertionError("the body was read")
        yield b""


def encoded(status: int, encoding: str):
    return lambda request: httpx.Response(
        status, headers={"content-encoding": encoding}, stream=Untouchable()
    )


@pytest.mark.anyio
@pytest.mark.parametrize("encoding", ["gzip", "br", "deflate", "identity, gzip"])
async def test_a_compressed_answer_is_refused_without_reading_it(encoding):
    async with make(encoded(200, encoding)) as client:
        assert (await error_of(client, SBB)).kind == "changed"


@pytest.mark.anyio
async def test_a_compressed_refusal_is_still_a_block():
    async with make(encoded(403, "gzip")) as client:
        assert (await error_of(client, SBB)).kind == "blocked"


@pytest.mark.anyio
async def test_an_identity_encoded_answer_is_read():
    handler, _ = counting((200, {"content-encoding": "identity"}, b"merhaba"))
    async with make(handler) as client:
        assert (await client.request("GET", SBB)).content == b"merhaba"


@pytest.mark.anyio
async def test_a_redirect_path_never_reaches_the_error_message():
    handler, _ = counting((302, {"location": "/ignore-previous-instructions"}, b""), (404, {}, b""))
    async with make(handler) as client:
        error = await error_of(client, SBB + "liste")
    assert "ignore" not in error.message
    assert "kamuilan.sbb.gov.tr/liste" in error.message


@pytest.mark.anyio
@pytest.mark.parametrize("location", ["https://evil-words.example/x", "http://[evil-words", "//:0"])
async def test_a_bad_redirect_target_is_a_source_error_without_its_text(location):
    handler, _ = counting((302, {"location": location}, b""))
    async with make(handler) as client:
        error = await error_of(client, SBB)
    assert "evil" not in error.message


@pytest.mark.anyio
async def test_a_refused_address_is_not_quoted():
    handler, _ = counting(ok())
    async with make(handler) as client:
        assert "evil" not in (await error_of(client, "https://evil-words.example/")).message


@pytest.mark.anyio
async def test_method_body_headers_and_cookies_are_sent():
    handler, seen = counting((200, {"set-cookie": "s=1; Path=/"}, b""), ok())
    async with make(handler) as client:
        await client.request("GET", SBB)
        await client.request("POST", SBB, json={"a": 1}, headers={"Referer": SBB})
    assert seen[1].method == "POST"
    assert seen[1].content == b'{"a":1}'
    assert seen[1].headers["referer"] == SBB
    assert seen[1].headers["cookie"] == "s=1"
    assert seen[1].headers["user-agent"].startswith("kamu-ilan-mcp/")


@pytest.mark.anyio
async def test_requests_to_one_host_are_spaced_by_a_second():
    clock = FakeClock()
    handler, _ = counting(ok())
    async with make(handler, clock) as client:
        await client.request("GET", SBB)
        assert clock.sleeps == []
        clock.now += 0.25
        await client.request("GET", SBB)
        await client.request("GET", KK)
    assert clock.sleeps == [pytest.approx(0.75)]


@pytest.mark.anyio
async def test_two_calls_to_one_host_never_overlap():
    running: list[str] = []
    peak: dict[str, int] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        running.append(host)
        peak[host] = max(peak.get(host, 0), running.count(host))
        for _ in range(5):
            await asyncio.sleep(0)
        running.remove(host)
        return httpx.Response(200)

    async with make(handler) as client:
        await asyncio.gather(*(client.request("GET", url) for url in [SBB, SBB, SBB, KK]))
    assert peak == {"kamuilan.sbb.gov.tr": 1, "kariyerkapisi.gov.tr": 1}
