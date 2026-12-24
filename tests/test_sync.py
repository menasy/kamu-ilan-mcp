import asyncio
import threading
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from kamu_ilan_mcp.models import ISTANBUL, Job, SourceName, SourceStatus, job_id
from kamu_ilan_mcp.sources.base import JobRef, SourceError
from kamu_ilan_mcp.store import Store
from kamu_ilan_mcp.sync import MAX_DETAIL_ATTEMPTS, SyncService

pytestmark = pytest.mark.anyio

KK, SBB, KIK = SourceName.kariyer_kapisi, SourceName.sbb, SourceName.kamu_ik
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def pass_minutes(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


class ClosingRef(JobRef):
    closes: date | None = None


def ref(key: str, *, fingerprint: str = "1", published: int = 20) -> JobRef:
    return JobRef(
        key=key,
        title=f"İlan {key}",
        url=f"https://example.invalid/{key}",
        published=date(2026, 12, published),
        fingerprint=fingerprint,
    )


class FakeSource:
    def __init__(self, name: SourceName, *refs: JobRef) -> None:
        self.name = name
        self.refs = list(refs)
        self.list_error: Exception | None = None
        self.errors: dict[str, Exception] = {}
        self.title: dict[str, str] = {}
        self.lists = 0
        self.fetched: list[str] = []
        self.gate: asyncio.Event | None = None
        self.hang: set[str] = set()

    async def list_refs(self) -> list[JobRef]:
        self.lists += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.list_error is not None:
            raise self.list_error
        return list(self.refs)

    async def fetch(self, ref: JobRef) -> Job:
        self.fetched.append(ref.key)
        if ref.key in self.hang:
            await asyncio.Event().wait()
        await asyncio.sleep(0)
        if ref.key in self.errors:
            raise self.errors[ref.key]
        return Job(
            id=job_id(self.name, ref.key),
            source=self.name,
            source_key=ref.key,
            institution="SAMSUN ÜNİVERSİTESİ",
            title=self.title.get(ref.key, ref.title),
            closes_at=datetime(2026, 12, 31, 23, 59, tzinfo=ISTANBUL),
            official_url=ref.url,
            fingerprint=ref.fingerprint,
        )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "kamu.sqlite3"


@pytest.fixture
def store(path: Path) -> Iterator[Store]:
    store = Store(path)
    yield store
    store.close()


@pytest.fixture
def make(store: Store, clock: Clock) -> Callable[..., SyncService]:
    return lambda *sources: SyncService(store, list(sources), clock=clock)


def status_of(service: SyncService, name: SourceName, now: datetime = NOW) -> SourceStatus:
    return next(s for s in service.status(now) if s.name == name)


def titles(store: Store) -> set[str]:
    return {job.id for job in store.list_jobs()}


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)


# --- starting and stopping ---------------------------------------------------


async def test_start_returns_before_a_slow_source_finishes(
    make: Callable[..., SyncService], store: Store
) -> None:
    slow = FakeSource(SBB, ref("a"))
    slow.gate = asyncio.Event()
    service = make(slow, FakeSource(KK, ref("b")))
    service.start()
    await until(lambda: store.get_job("kariyer_kapisi:b") is not None)
    assert store.get_job("sbb:a") is None
    assert status_of(service, SBB).refreshing
    slow.gate.set()
    await until(lambda: store.get_job("sbb:a") is not None)
    await service.stop()


async def test_stop_is_prompt_and_releases_the_lease(
    make: Callable[..., SyncService], store: Store
) -> None:
    source = FakeSource(SBB, ref("a", published=22), ref("b", published=21))
    source.hang = {"b"}
    service = make(source)
    service.start()
    await until(lambda: source.fetched == ["a", "b"])
    async with asyncio.timeout(2):
        await service.stop()
    assert not store.sync_running(NOW)
    assert store.try_sync_lease("another", NOW, 60)
    assert store.get_job("sbb:a") is not None  # saved as it arrived


async def test_stop_without_start(make: Callable[..., SyncService]) -> None:
    await make().stop()


# --- details -----------------------------------------------------------------


async def test_newest_announcements_are_read_first(make: Callable[..., SyncService]) -> None:
    source = FakeSource(SBB, ref("old", published=10), ref("new", published=23), ref("mid"))
    await make(source).refresh()
    assert source.fetched == ["new", "mid", "old"]


async def test_unchanged_fingerprints_are_not_read_again(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"), ref("b"))
    service = make(source)
    await service.refresh()
    source.refs = [ref("a"), ref("b", fingerprint="2")]
    clock.pass_minutes(61)
    report = await service.refresh()
    assert source.fetched == ["a", "b", "b"]
    assert (report.results[0].listed, report.results[0].fetched) == (2, 1)


async def test_closed_announcements_are_not_read(
    make: Callable[..., SyncService], store: Store
) -> None:
    closed = ClosingRef(**ref("a").model_dump(), closes=date(2026, 12, 23))
    today = ClosingRef(**ref("b").model_dump(), closes=date(2026, 12, 24))
    source = FakeSource(SBB, closed, today)
    service = make(source)
    await service.refresh()
    assert source.fetched == ["b"]
    assert status_of(service, SBB).unread == 0


async def test_one_bad_detail_does_not_stop_the_source(
    make: Callable[..., SyncService], store: Store
) -> None:
    source = FakeSource(SBB, ref("a", published=23), ref("b"))
    source.errors = {"a": RuntimeError("boom")}
    service = make(source)
    report = await service.refresh()
    assert titles(store) == {"sbb:b"}
    assert (report.results[0].ok, report.results[0].failed) == (True, 1)
    status = status_of(service, SBB)
    assert (status.ok, status.unread, status.total) == (True, 1, 1)


async def test_a_permanently_bad_detail_stops_being_retried_until_it_changes(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"))
    source.errors = {"a": SourceError("changed", "bozuk")}
    service = make(source)
    for _ in range(MAX_DETAIL_ATTEMPTS + 2):
        await service.refresh()
        clock.pass_minutes(61)
    assert source.fetched == ["a"] * MAX_DETAIL_ATTEMPTS
    assert status_of(service, SBB, clock.now).unread == 1
    source.refs = [ref("a", fingerprint="2")]
    source.errors = {}
    await service.refresh()
    assert source.fetched[-1] == "a" and len(source.fetched) == MAX_DETAIL_ATTEMPTS + 1
    assert status_of(service, SBB, clock.now).unread == 0


async def test_a_block_stops_the_source_at_once(
    make: Callable[..., SyncService], store: Store
) -> None:
    source = FakeSource(SBB, ref("a", published=23), ref("b"), ref("c", published=10))
    source.errors = {"b": SourceError("blocked", "engellendi")}
    service = make(source)
    await service.refresh()
    assert source.fetched == ["a", "b"]
    status = status_of(service, SBB)
    assert (status.ok, status.unread) == (False, 2)
    assert status.error is not None and "engellendi" in status.error


async def test_repeated_timeouts_stop_the_source(make: Callable[..., SyncService]) -> None:
    source = FakeSource(SBB, *(ref(str(n)) for n in range(20)))
    source.errors = {str(n): SourceError("timeout", "yanıt yok") for n in range(20)}
    await make(source).refresh()
    assert len(source.fetched) == 3


async def test_one_detail_that_always_times_out_is_capped_then_tried_daily(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"))
    source.errors = {"a": SourceError("timeout", "yanıt yok")}
    service = make(source)
    for _ in range(MAX_DETAIL_ATTEMPTS + 2):
        await service.refresh()
        clock.pass_minutes(61)
    assert len(source.fetched) == MAX_DETAIL_ATTEMPTS
    clock.pass_minutes(24 * 60)
    await service.refresh()
    assert len(source.fetched) == MAX_DETAIL_ATTEMPTS + 1


async def test_failures_while_the_site_is_down_do_not_use_up_the_attempts(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, *(ref(str(n)) for n in range(5)))
    source.errors = {str(n): SourceError("network", "yok") for n in range(5)}
    service = make(source)
    for _ in range(MAX_DETAIL_ATTEMPTS + 1):
        await service.refresh()
        clock.pass_minutes(61)
    source.errors = {}
    await service.refresh()
    assert len(store.list_jobs()) == 5


# --- listings ----------------------------------------------------------------


async def test_one_failing_source_does_not_stop_the_others(
    make: Callable[..., SyncService], store: Store
) -> None:
    broken = FakeSource(SBB)
    broken.list_error = SourceError("network", "bağlanılamadı")
    crashing = FakeSource(KIK)
    crashing.list_error = KeyError("secret detail")
    service = make(broken, crashing, FakeSource(KK, ref("a")))
    report = await service.refresh()
    assert titles(store) == {"kariyer_kapisi:a"}
    assert {r.name: r.ok for r in report.results} == {SBB: False, KIK: False, KK: True}
    assert status_of(service, SBB).error == "bağlanılamadı"
    assert "secret" not in (status_of(service, KIK).error or "")


@pytest.mark.parametrize("failure", [SourceError("changed", "HTML geldi"), None])
async def test_an_error_page_or_an_empty_list_keeps_old_jobs(
    make: Callable[..., SyncService], store: Store, clock: Clock, failure: Exception | None
) -> None:
    source = FakeSource(SBB, ref("a"))
    service = make(source)
    await service.refresh()
    source.refs, source.list_error = [], failure
    for _ in range(3):
        clock.pass_minutes(61)
        report = await service.refresh()
        assert not report.results[0].ok
    assert titles(store) == {"sbb:a"}
    status = status_of(service, SBB, clock.now)
    assert status.last_success == NOW
    assert status.error is not None
    if failure is None:
        assert "değişmiş" in status.error


async def test_a_job_gone_from_two_listings_is_marked_missing_not_deleted(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"), ref("b"))
    service = make(source)
    await service.refresh()
    source.refs = [ref("a")]
    clock.pass_minutes(61)
    await service.refresh()
    assert titles(store) == {"sbb:a", "sbb:b"}
    clock.pass_minutes(61)
    report = await service.refresh()
    assert report.results[0].missing == 1
    assert titles(store) == {"sbb:a"}
    gone = store.get_job("sbb:b")
    assert gone is not None and gone.missing


# --- freshness and several processes -----------------------------------------


async def test_data_is_refreshed_after_an_hour(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"))
    service = make(source)
    await service.refresh()
    clock.pass_minutes(59)
    assert (await service.refresh()).results == []
    assert source.lists == 1
    await service.refresh(force=True)
    clock.pass_minutes(61)
    await service.refresh()
    assert source.lists == 3


async def test_a_second_process_without_the_lease_does_not_fetch(path: Path, clock: Clock) -> None:
    first_store, second_store = Store(path), Store(path)
    slow = FakeSource(SBB, ref("a"))
    slow.gate = asyncio.Event()
    other = FakeSource(SBB, ref("a"))
    first = SyncService(first_store, [slow], clock=clock)
    second = SyncService(second_store, [other], clock=clock)
    running = asyncio.create_task(first.refresh())
    await until(lambda: slow.lists == 1)
    report = await second.refresh(force=True)
    assert not report.lease_acquired
    assert other.lists == 0
    assert status_of(second, SBB).refreshing
    slow.gate.set()
    await running
    assert (await second.refresh()).results == []  # fresh now
    assert other.lists == 0


async def test_refreshes_in_one_process_do_not_overlap(make: Callable[..., SyncService]) -> None:
    source = FakeSource(SBB, ref("a"))
    service = make(source)
    await asyncio.gather(service.refresh(), service.refresh())
    assert (source.lists, source.fetched) == (1, ["a"])


async def test_status_lists_every_source(make: Callable[..., SyncService]) -> None:
    service = make(FakeSource(SBB, ref("a")))
    assert [(s.name, s.enabled, s.ok) for s in service.status(NOW)] == [
        (SBB, True, None),
        (KK, False, None),
        (KIK, False, None),
    ]
    await service.refresh()
    status = status_of(service, SBB)
    assert (status.ok, status.last_success, status.total, status.refreshing) == (
        True,
        NOW,
        1,
        False,
    )


async def test_database_work_stays_off_the_event_loop(
    make: Callable[..., SyncService], store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: set[int] = set()
    original = store.upsert_jobs

    def spy(*args: object) -> None:
        threads.add(threading.get_ident())
        original(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "upsert_jobs", spy)
    await make(FakeSource(SBB, ref("a"))).refresh()
    assert threads and threading.get_ident() not in threads


# --- merged ids --------------------------------------------------------------


async def test_joins_are_saved_only_once_every_source_has_been_read(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    sbb = FakeSource(SBB, ref("a"))
    kk = FakeSource(KK, ref("b"))
    sbb.title, kk.title = {"a": "2 MÜHENDİS ALACAK"}, {"b": "2 MÜHENDİS ALIMI"}
    kk.list_error = SourceError("network", "yok")
    service = make(sbb, kk)
    await service.refresh()
    kk.list_error = None
    clock.pass_minutes(61)
    await service.refresh()
    assert store.resolve_alias("kariyer_kapisi:b") == "sbb:a"


# --- one job on demand -------------------------------------------------------


async def test_refresh_one_reads_a_stale_job_again(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"))
    service = make(source)
    await service.refresh()
    source.title = {"a": "Yeni başlık"}
    clock.pass_minutes(59)
    fresh = await service.refresh_one("sbb:a")
    assert fresh is not None and fresh.title == "İlan a" and source.lists == 1
    clock.pass_minutes(2)
    again = await service.refresh_one("sbb:a")
    assert again is not None and again.title == "Yeni başlık"
    assert again.fetched_at == clock.now


@pytest.mark.parametrize("failing", ["list", "detail", "gone", "source_off"])
async def test_refresh_one_falls_back_to_the_stored_copy(
    make: Callable[..., SyncService], clock: Clock, failing: str
) -> None:
    source = FakeSource(SBB, ref("a"))
    service = make(source)
    await service.refresh()
    clock.pass_minutes(61)
    if failing == "list":
        source.list_error = SourceError("network", "yok")
    elif failing == "detail":
        source.errors = {"a": RuntimeError("boom")}
    elif failing == "gone":
        source.refs = []
    else:
        service = make()
    job = await service.refresh_one("sbb:a")
    assert job is not None and job.title == "İlan a" and job.fetched_at == NOW


async def test_refresh_one_of_an_unknown_id(make: Callable[..., SyncService]) -> None:
    assert await make().refresh_one("sbb:yok") is None
