import asyncio
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from kamu_ilan_mcp.merge import find_position, merge_stored, resolve_id
from kamu_ilan_mcp.models import (
    ISTANBUL,
    Job,
    Position,
    Review,
    SourceName,
    SourceStatus,
    TrackState,
    job_id,
    position_id,
)
from kamu_ilan_mcp.sources.base import JobRef, SourceError
from kamu_ilan_mcp.store import Store
from kamu_ilan_mcp.sync import MAX_DETAIL_ATTEMPTS, REFRESH_PER_CYCLE, SyncService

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
        self.closes = datetime(2026, 12, 31, 23, 59, tzinfo=ISTANBUL)
        self.opens: dict[str, int] = {}
        self.published: dict[str, date | None] = {}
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
            closes_at=self.closes,
            opens_at=datetime(2026, 12, self.opens.get(ref.key, 20), tzinfo=ISTANBUL),
            published=self.published.get(ref.key, ref.published),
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


# --- a listing that shrank ---------------------------------------------------


def many(count: int) -> list[JobRef]:
    return [ref(str(n)) for n in range(count)]


async def test_a_truncated_listing_hides_nothing(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, *many(10))
    service = make(source)
    await service.refresh()
    source.refs = many(1)
    for _ in range(3):
        clock.pass_minutes(61)
        report = await service.refresh()
        assert not report.results[0].ok and report.results[0].missing == 0
    assert len(store.list_jobs()) == 10
    error = status_of(service, SBB, clock.now).error
    assert error is not None and "kısa" in error


async def test_a_shrink_that_lasts_two_days_is_accepted(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, *many(10))
    await make(source).refresh()
    source.refs = many(1)
    clock.pass_minutes(61)
    await make(source).refresh()
    clock.pass_minutes(48 * 60)
    service = make(source)  # the wait survives a restart
    for _ in range(2):
        report = await service.refresh()
        assert report.results[0].ok
        clock.pass_minutes(61)
    assert len(store.list_jobs()) == 1


async def test_a_shrink_that_recovers_starts_the_wait_again(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(SBB, *many(10))
    service = make(source)
    for refs in (many(10), many(1), many(10)):
        source.refs = refs
        await service.refresh()
        clock.pass_minutes(30 * 60)
    source.refs = many(1)
    assert not (await service.refresh()).results[0].ok


@pytest.mark.parametrize(("size", "left"), [(10, 6), (7, 1)])
async def test_an_ordinary_or_small_drop_is_believed(
    make: Callable[..., SyncService], clock: Clock, size: int, left: int
) -> None:
    source = FakeSource(SBB, *many(size))
    service = make(source)
    await service.refresh()
    source.refs = many(left)
    clock.pass_minutes(61)
    assert (await service.refresh()).results[0].ok


async def test_closed_jobs_do_not_count_as_a_shrink(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(SBB, *many(20))
    service = make(source)
    await service.refresh()
    source.refs = many(1)
    clock.pass_minutes(8 * 24 * 60)  # all of them closed on the 31st
    assert (await service.refresh()).results[0].ok


# --- bad reads ---------------------------------------------------------------


class Reading(FakeSource):
    """Answers every detail with the text status currently set."""

    status: str = "ok"
    text: str = "ilan metni"

    async def fetch(self, ref: JobRef) -> Job:
        job = await super().fetch(ref)
        return job.model_copy(
            update={"text_status": self.status, "text": self.text if self.status == "ok" else ""}
        )


async def test_an_unreadable_announcement_is_retried_with_growing_delay(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = Reading(SBB, ref("a"))
    source.status = "unreadable"
    read_after = []
    for hour in range(8):
        before = len(source.fetched)
        await make(source).refresh(force=True)  # the count survives restarts
        if len(source.fetched) > before:
            read_after.append(hour)
        clock.pass_minutes(60)
    assert read_after == [0, 1, 3, 7]
    source.status = "ok"
    clock.pass_minutes(24 * 60)
    await make(source).refresh()
    stored = store.get_job("sbb:a")
    assert stored is not None and stored.text_status == "ok"


@pytest.mark.parametrize("status", ["unreadable", "missing"])
async def test_a_worse_reply_never_replaces_a_good_copy(
    make: Callable[..., SyncService], store: Store, clock: Clock, status: str
) -> None:
    source = Reading(KK, ref("a"))
    service = make(source)
    await service.refresh()
    source.status = status
    source.refs = [ref("a", fingerprint="2")]
    clock.pass_minutes(61)
    await service.refresh()
    clock.pass_minutes(61)
    one = await service.refresh_one("kariyer_kapisi:a")
    assert one is not None
    assert (one.text_status, one.text, one.fetched_at) == ("ok", "ilan metni", NOW)


async def test_a_worse_reply_still_brings_a_new_deadline(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = Reading(KK, ref("a"))
    service = make(source)
    await service.refresh()
    source.status = "missing"
    source.closes = datetime(2027, 1, 9, 23, 59, tzinfo=ISTANBUL)
    source.refs = [ref("a", fingerprint="2")]
    clock.pass_minutes(61)
    await service.refresh()
    stored = store.get_job("kariyer_kapisi:a")
    assert stored is not None
    assert (stored.text, stored.closes_at) == ("ilan metni", source.closes)


async def test_every_detail_failing_is_not_ok(make: Callable[..., SyncService]) -> None:
    source = FakeSource(SBB, ref("a"), ref("b"))
    source.errors = {k: SourceError("changed", "bozuk") for k in "ab"}
    service = make(source)
    report = await service.refresh()
    assert not report.results[0].ok
    status = status_of(service, SBB)
    assert status.last_success is None
    assert status.error is not None and "2" in status.error and "okunamadı" in status.error


async def test_some_details_failing_is_ok_and_counted(make: Callable[..., SyncService]) -> None:
    source = FakeSource(SBB, ref("a"), ref("b"))
    source.errors = {"a": SourceError("changed", "bozuk")}
    service = make(source)
    assert (await service.refresh()).results[0].ok
    status = status_of(service, SBB)
    assert status.error is not None and status.error.startswith("1 ilan okunamadı")


# --- details that change unannounced -----------------------------------------


async def test_an_open_job_is_read_again_after_a_day(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(KK, ref("a"))
    service = make(source)
    await service.refresh()
    clock.pass_minutes(23 * 60)
    await service.refresh()
    assert source.fetched == ["a"]
    source.closes = datetime(2027, 1, 9, 23, 59, tzinfo=ISTANBUL)
    clock.pass_minutes(61)
    await service.refresh()
    stored = store.get_job("kariyer_kapisi:a")
    assert stored is not None and stored.closes_at == source.closes
    assert status_of(service, KK, clock.now).unread == 0


async def test_a_job_is_checked_again_on_the_day_it_closes(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(KK, ref("a"))
    source.closes = datetime(2026, 12, 25, 17, 0, tzinfo=ISTANBUL)
    clock.now = datetime(2026, 12, 24, 23, 0, tzinfo=ISTANBUL)
    service = make(source)
    await service.refresh()
    clock.pass_minutes(120)  # read two hours ago, but yesterday
    await service.refresh()
    clock.pass_minutes(61)
    await service.refresh()
    assert source.fetched == ["a", "a"]


async def test_rereads_are_spread_and_start_with_the_soonest_closing(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(KK, *many(REFRESH_PER_CYCLE + 5))
    service = make(source)
    await service.refresh()
    source.fetched.clear()
    clock.pass_minutes(25 * 60)
    await service.refresh()
    assert len(source.fetched) == REFRESH_PER_CYCLE
    clock.pass_minutes(61)
    await service.refresh()
    assert sorted(source.fetched) == sorted(r.key for r in many(REFRESH_PER_CYCLE + 5))


@pytest.mark.parametrize(
    ("name", "after_hours", "again"),
    [
        (KK, 23, False),
        (KK, 25, True),
        (SBB, 25, False),
        (SBB, 6 * 24, False),
        (SBB, 7 * 24 + 1, True),
        (KIK, 30 * 24, False),
    ],
)
async def test_how_old_an_open_record_gets_depends_on_its_source(
    make: Callable[..., SyncService], clock: Clock, name: SourceName, after_hours: int, again: bool
) -> None:
    source = FakeSource(name, ref("a"))
    source.closes = datetime(2027, 3, 1, 23, 59, tzinfo=ISTANBUL)
    service = make(source)
    await service.refresh()
    clock.pass_minutes(after_hours * 60)
    await service.refresh()
    assert source.fetched == ["a"] * (2 if again else 1)


@pytest.mark.parametrize("name", [SBB, KIK])
async def test_only_kariyer_kapisi_is_read_again_just_because_it_closes_today(
    make: Callable[..., SyncService], clock: Clock, name: SourceName
) -> None:
    source = FakeSource(name, ref("a"))
    source.closes = datetime(2026, 12, 25, 17, 0, tzinfo=ISTANBUL)
    clock.now = datetime(2026, 12, 24, 23, 0, tzinfo=ISTANBUL)
    service = make(source)
    await service.refresh()
    clock.pass_minutes(120)
    await service.refresh()
    assert source.fetched == ["a"]


# --- an SBB announcement whose dates, and so whose id, changed ----------------


async def replaced(
    make: Callable[..., SyncService], store: Store, clock: Clock, source: FakeSource
) -> SyncService:
    """Read "a", follow it, then list only the new keys of ``source.refs``."""
    after, source.refs = source.refs, [ref("a")]
    source.title |= {"a": "2 MÜHENDİS ALACAK"}
    service = make(source)
    await service.refresh()
    store.set_tracking("sbb:a", TrackState.applied, "not", clock.now)
    store.mark_seen(["sbb:a"], clock.now)
    store.save_review(Review(position_id="sbb:a#1", profile_hash="p", text_version="t", answers=[]))
    source.refs = after
    source.closes = datetime(2027, 1, 9, 23, 59, tzinfo=ISTANBUL)
    clock.pass_minutes(61)
    await service.refresh()
    return service


async def test_an_extended_announcement_keeps_what_the_user_did(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, ref("b"))
    source.title = {"b": "2 MÜHENDİS ALACAK"}
    await replaced(make, store, clock, source)
    [tracked] = store.list_tracking()
    assert (tracked.job_id, tracked.state, tracked.note) == ("sbb:b", TrackState.applied, "not")
    assert tracked.deadline == datetime(2026, 12, 31, 23, 59, tzinfo=ISTANBUL)
    assert "sbb:b" in store.seen_ids()
    assert store.get_review("sbb:b#1", "p", "t") is not None
    assert resolve_id(store, "sbb:a") == "sbb:b"
    clock.pass_minutes(61)
    await make(source).refresh()  # the old one is now missing
    [merged] = merge_stored(store)
    assert (merged.id, merged.conflicts) == ("sbb:b", [])


@pytest.mark.parametrize(
    ("published", "opens", "same"),
    [(20, 24, True), (21, 20, False), (None, 20, True), (None, 24, False)],
)
async def test_the_publication_date_or_else_the_first_day_must_agree(
    make: Callable[..., SyncService],
    store: Store,
    clock: Clock,
    published: int | None,
    opens: int,
    same: bool,
) -> None:
    source = FakeSource(SBB, ref("b"))
    source.title = {"b": "2 MÜHENDİS ALACAK"}
    day = None if published is None else date(2026, 12, published)
    source.published = {"a": None if published is None else date(2026, 12, 20), "b": day}
    source.opens = {"b": opens}
    await replaced(make, store, clock, source)
    assert store.list_tracking()[0].job_id == ("sbb:b" if same else "sbb:a")


@pytest.mark.parametrize("case", ["two_new", "old_still_listed", "other_title"])
async def test_an_uncertain_replacement_is_left_alone(
    make: Callable[..., SyncService], store: Store, clock: Clock, case: str
) -> None:
    refs = {"two_new": ["b", "c"], "old_still_listed": ["a", "b"], "other_title": ["b"]}[case]
    source = FakeSource(SBB, *(ref(k) for k in refs))
    title = "3 MEMUR ALACAK" if case == "other_title" else "2 MÜHENDİS ALACAK"
    source.title = {"b": title, "c": title}
    await replaced(make, store, clock, source)
    assert store.list_tracking()[0].job_id == "sbb:a"
    assert store.resolve_alias("sbb:a") == "sbb:a"


async def test_a_replacement_stays_in_the_announcement_it_was_joined_to(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    store.save_alias("sbb:a", "kariyer_kapisi:k")
    source = FakeSource(SBB, ref("b"))
    source.title = {"b": "2 MÜHENDİS ALACAK"}
    await replaced(make, store, clock, source)
    assert resolve_id(store, "sbb:b") == "kariyer_kapisi:k"


class Rows(FakeSource):
    async def fetch(self, ref: JobRef) -> Job:
        job = await super().fetch(ref)
        row = Position(id=position_id(job.id, 1), title="Mühendis")
        return job.model_copy(update={"positions": [row]})


async def test_an_old_position_id_finds_the_replacement_row(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = Rows(SBB, ref("b"))
    source.title = {"b": "2 MÜHENDİS ALACAK"}
    await replaced(make, store, clock, source)
    clock.pass_minutes(61)
    await make(source).refresh()
    found = find_position(store, "sbb:a#1")
    assert found is not None and found[1].id == "sbb:b#1"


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
        (SourceName.osym, False, None),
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


async def test_status_does_not_read_every_job(
    make: Callable[..., SyncService], store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = make(FakeSource(SBB, ref("a")))
    await service.refresh()
    monkeypatch.setattr(store, "list_jobs", None)
    assert status_of(service, SBB).total == 1


# --- one bad record, and a site that says stop -------------------------------


async def test_a_record_that_cannot_be_saved_does_not_stop_the_source(
    make: Callable[..., SyncService], store: Store
) -> None:
    class Odd(FakeSource):
        async def fetch(self, ref: JobRef) -> Job:
            job = await super().fetch(ref)
            # A lone surrogate cannot be written to the database.
            return job.model_copy(update={"text": "\ud800"}) if ref.key == "b" else job

    service = make(Odd(SBB, ref("a"), ref("b"), ref("c")))
    [result] = (await service.refresh()).results
    assert (result.ok, result.fetched, result.failed) == (True, 2, 1)
    assert titles(store) == {"sbb:a", "sbb:c"}


async def test_a_stored_impossible_date_is_reported_and_read_over(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"), ref("b"))
    source.closes = datetime(9999, 12, 31, 23, 59, tzinfo=UTC)
    service = make(source)
    await service.refresh()
    assert titles(store) == set()
    status = status_of(service, SBB)
    assert status.error is not None and "2 bozuk kayıt" in status.error
    source.closes = datetime(2026, 12, 31, 23, 59, tzinfo=ISTANBUL)
    clock.pass_minutes(61)
    assert (await service.refresh()).results[0].ok
    assert titles(store) == {"sbb:a", "sbb:b"}


async def test_a_blocked_site_is_left_alone_for_a_while(
    make: Callable[..., SyncService], store: Store, clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"))
    await make(source).refresh()
    clock.pass_minutes(61)
    source.list_error = SourceError("blocked", "isteği reddetti (429)")
    service = make(source)
    for _ in range(3):
        job = await service.refresh_one("sbb:a")
        assert job is not None and job.fetched_at == NOW
    assert source.lists == 2
    [result] = (await make(source).refresh(force=True)).results  # another process
    assert not result.ok and source.lists == 2
    clock.pass_minutes(61)
    source.list_error = None
    assert (await service.refresh()).results[0].ok
    assert source.lists == 3


async def test_a_block_in_the_background_also_stops_single_reads(
    make: Callable[..., SyncService], clock: Clock
) -> None:
    source = FakeSource(SBB, ref("a"))
    await make(source).refresh()
    clock.pass_minutes(61)
    source.list_error = SourceError("blocked", "isteği reddetti (403)")
    service = make(source)
    await service.refresh()
    await service.refresh_one("sbb:a")
    assert source.lists == 2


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


async def test_osym_says_when_no_preference_round_is_open(
    make: Callable[..., SyncService], store: Store
) -> None:
    listed: list[JobRef] = []

    class Rounds(FakeSource):
        async def list_refs(self) -> list[JobRef]:
            return listed

    service = make(Rounds(SourceName.osym))
    assert status_of(service, SourceName.osym).note is None  # not read yet
    await service.refresh()
    status = status_of(service, SourceName.osym)
    assert (status.ok, status.error) == (True, None)
    assert status.note == "açık ÖSYM tercih dönemi yok"
    open_round = await FakeSource(SourceName.osym).fetch(ref("a"))
    store.upsert_jobs(SourceName.osym, [open_round], False, NOW)
    assert status_of(service, SourceName.osym).note is None
