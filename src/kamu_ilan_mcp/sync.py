"""Keep the stored announcements fresh in the background.

Sources run side by side; within one source every request waits for the previous
one. A lease in the database lets only one server process sync at a time.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta

from .merge import merge_stored
from .models import (
    ISTANBUL,
    ApplicationMethod,
    Job,
    SourceHealth,
    SourceName,
    SourceStatus,
    SourceSyncResult,
    SyncReport,
)
from .sources.base import JobRef, Source, SourceError
from .store import ReadState, Store, lease_owner

STALE_AFTER = timedelta(minutes=60)
MAX_DETAIL_ATTEMPTS = 3
COOLDOWN = timedelta(hours=1)  # after a site refused a request
# An open job's details may change unannounced, so they are read again this often.
# SBB lists title, institution and dates itself and each text is a large PDF;
# Kamu IK is not here because its listing is the whole record.
REREAD_AFTER = {SourceName.kariyer_kapisi: timedelta(hours=24), SourceName.sbb: timedelta(days=7)}
REFRESH_PER_CYCLE = 20  # such rereads per source and cycle, soonest closing first
_CLOSING_DAY_WINDOW = timedelta(days=7)
_UNREADABLE_DELAY = timedelta(hours=1)  # doubles with every bad read in a row
_RETRY_BAD_AFTER = timedelta(hours=24)
_MAX_TRANSPORT_FAILURES = 3  # in a row: the site is not answering
_CHECK_SECONDS = 300.0
_LEASE_SECONDS = 90.0
_RENEW_SECONDS = 20.0
_CRASHED = "Kaynak okunurken beklenmeyen bir hata oldu."
_EMPTY_LIST = "Kaynak boş liste döndürdü; sayfa yapısı değişmiş olabilir. Eski ilanlar korundu."
_NO_ROUND = "açık ÖSYM tercih dönemi yok"
# Other sources announce a placement: only what is known is said.
_NO_GUIDE = "ÖSYM kılavuzu okunamadı veya kayıtlı tercih dönemi yok"
_COOLING = "Site isteği reddetti; bir süre sonra yeniden denenecek."
_SHRUNK = (
    "Kaynak beklenenden çok kısa bir liste döndürdü; sayfa yapısı değişmiş olabilir. "
    "Eski ilanlar korundu."
)

log = logging.getLogger(__name__)

_Attempt = tuple[SourceName, str, str]


def _closed(ref: JobRef, today: date) -> bool:
    closes = getattr(ref, "closes", None)  # adapters that list the last day
    return isinstance(closes, date) and closes < today


def _waiting(state: ReadState, now: datetime) -> bool:
    """Read badly not long ago."""
    if not state.tries or state.tried_at is None:
        return False
    delay = min(_UNREADABLE_DELAY * 2 ** min(state.tries - 1, 10), _RETRY_BAD_AFTER)
    return now - state.tried_at < delay


def _plan(
    source: SourceName, refs: list[JobRef], known: dict[str, ReadState], now: datetime
) -> tuple[list[JobRef], set[str], int]:
    """What to read now in order, the unread keys among it, and those still waiting."""
    today = now.astimezone(ISTANBUL).date()
    age = REREAD_AFTER.get(source)
    # Its feed does not show a moved closing day.
    recheck_closing = source == SourceName.kariyer_kapisi
    new: list[JobRef] = []
    closing: list[JobRef] = []  # last checked before the day they close
    old: list[tuple[date, JobRef]] = []
    waiting = 0
    for ref in refs:
        if _closed(ref, today):
            continue
        state = known.get(ref.key)
        if state is None:
            new.append(ref)
            continue
        unread = (
            state.fingerprint != ref.fingerprint
            or state.text_status == "unreadable"
            or state.tries > 0
        )
        if _waiting(state, now):
            waiting += unread
            continue
        if unread:
            new.append(ref)
            continue
        if age is None:
            continue
        closes = None if state.closes_at is None else state.closes_at.astimezone(ISTANBUL).date()
        checked = state.fetched_at.astimezone(ISTANBUL).date()
        if (
            recheck_closing
            and closes
            and checked < closes <= today
            and today - closes <= _CLOSING_DAY_WINDOW
        ):
            closing.append(ref)
        elif (closes is None or closes >= today) and now - state.fetched_at >= age:
            old.append((closes or date.max, ref))
    new.sort(key=lambda ref: ref.published or date.min, reverse=True)
    old.sort(key=lambda entry: entry[0])
    again = [ref for _, ref in old[:REFRESH_PER_CYCLE]]
    return [*closing, *new, *again], {ref.key for ref in new}, waiting


class SyncService:
    def __init__(
        self,
        store: Store,
        sources: Sequence[Source],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(ISTANBUL),
    ) -> None:
        self._store = store
        self._sources = {source.name: source for source in sources}
        self._clock = clock
        self._owner = lease_owner()
        store.set_enabled_sources(self._sources)
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._lease_lost = False
        self._unread: dict[SourceName, int] = {}  # sources being read right now
        # (source, key, fingerprint) -> failed reads and the last one; lost on restart.
        self._failures: dict[tuple[SourceName, str, str], tuple[int, datetime]] = {}

    # --- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        """Begin refreshing in the background; returns at once."""
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is None:
            return
        task, self._task = self._task, None
        task.cancel()
        await asyncio.wait([task])

    async def _run(self) -> None:
        while True:
            try:
                await self.refresh()
            except Exception as error:
                log.error("Eşitleme başarısız: %s", type(error).__name__)
            await asyncio.sleep(_CHECK_SECONDS)

    # --- a sync cycle -------------------------------------------------------

    async def refresh(self, force: bool = False) -> SyncReport:
        """Read every source whose data is older than an hour, or all of them."""
        async with self._lock:
            if not force and not await asyncio.to_thread(self._due):
                return SyncReport()
            # Lease writes stay on the loop: one finishing in a thread after a
            # cancellation could take the lease back after it was released.
            if not self._take_lease():
                return SyncReport(lease_acquired=False)
            try:
                return await self._cycle(force)
            finally:
                self._unread.clear()
                self._store.release_sync_lease(self._owner)

    def _take_lease(self) -> bool:
        return self._store.try_sync_lease(self._owner, self._clock(), _LEASE_SECONDS)

    def _due(self) -> list[Source]:
        health = {h.name: h for h in self._store.source_health()}
        now = self._clock()
        return [
            source
            for name, source in self._sources.items()
            if (last := health.get(name)) is None
            or last.last_attempt is None
            or now - last.last_attempt >= STALE_AFTER
        ]

    async def _cycle(self, force: bool) -> SyncReport:
        # Asked again under the lease: another process may just have finished.
        due = list(self._sources.values()) if force else await asyncio.to_thread(self._due)
        self._lease_lost = False
        heartbeat = asyncio.create_task(self._renew())
        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(self._sync_source(source)) for source in due]
            if due and not self._lease_lost:
                await asyncio.to_thread(merge_stored, self._store)
        finally:
            heartbeat.cancel()
        return SyncReport(results=[task.result() for task in tasks])

    async def _renew(self) -> None:
        while True:
            await asyncio.sleep(_RENEW_SECONDS)
            if not self._take_lease():
                self._lease_lost = True
                return

    async def _sync_source(self, source: Source) -> SourceSyncResult:
        name = source.name
        if await asyncio.to_thread(self._cooling, name):
            return SourceSyncResult(name=name, ok=False, error=_COOLING)
        result = SourceSyncResult(name=name, ok=True)
        unread = 0
        self._unread[name] = 0
        present: set[str] = set()
        arrived: list[str] = []  # ids of announcements stored for the first time
        try:
            refs = list({ref.key: ref for ref in await source.list_refs()}.values())
            known = await asyncio.to_thread(self._store.read_state, name)
            if not refs and known:
                raise SourceError("changed", _EMPTY_LIST)
            result.listed = len(refs)
            present.update(ref.key for ref in refs)
            if await asyncio.to_thread(self._store.accept_listing, name, present, self._clock()):
                result.missing = len(
                    await asyncio.to_thread(self._store.mark_missing, name, present, self._clock())
                )
            else:
                result.ok, result.error = False, _SHRUNK
            todo, unread_keys, waiting = _plan(name, refs, known, self._clock())
            unread = len(unread_keys) + waiting
            self._unread[name] = unread
            # Timeouts in a row: blamed on the items only if the site then answers.
            unanswered: list[_Attempt] = []
            for ref in todo:
                if self._lease_lost:
                    break
                attempt = (name, ref.key, ref.fingerprint)
                if self._given_up(attempt):
                    continue
                try:
                    job = await self._fetch(source, ref)
                except SourceError as error:
                    result.failed += 1
                    if error.kind == "blocked":
                        raise
                    log.warning("%s: bir ilan okunamadı (%s)", name.value, error.kind)
                    if error.kind in ("timeout", "network"):
                        unanswered.append(attempt)
                        if len(unanswered) >= _MAX_TRANSPORT_FAILURES:
                            raise
                        continue
                    self._count_failures([*unanswered, attempt])
                except Exception as error:
                    result.failed += 1
                    log.warning("%s: bir ilan okunamadı (%s)", name.value, type(error).__name__)
                    self._count_failures([*unanswered, attempt])
                else:
                    self._count_failures(unanswered)
                    try:
                        await asyncio.to_thread(
                            self._store.upsert_jobs, name, [job], False, self._clock()
                        )
                    except Exception as error:
                        result.failed += 1
                        log.warning(
                            "%s: bir ilan kaydedilemedi (%s)", name.value, type(error).__name__
                        )
                        self._count_failures([attempt])
                    else:
                        self._failures.pop(attempt, None)
                        result.fetched += 1
                        if ref.key not in known:
                            arrived.append(job.id)
                        if ref.key in unread_keys:
                            unread -= 1
                            self._unread[name] = unread
                unanswered.clear()
            self._count_failures(unanswered)
            if result.ok and result.failed:
                if result.fetched:
                    result.error = f"{result.failed} ilan okunamadı; sonra yeniden denenecek."
                else:
                    result.ok = False
                    result.error = f"İlan ayrıntıları okunamadı ({result.failed} deneme başarısız)."
        except SourceError as error:
            if error.kind == "blocked":
                self._cool_down(name)
            result.ok, result.error = False, error.message
            log.warning("%s okunamadı (%s)", name.value, error.kind)
        except Exception as error:
            result.ok, result.error = False, _CRASHED
            log.error("%s okunamadı (%s)", name.value, type(error).__name__)
        finally:
            # Also when stopped half way: they are not new again next time.
            # Only SBB puts the dates in its ids.
            if name == SourceName.sbb and arrived:
                self._store.relink_replaced(name, arrived, present, self._clock())
        await asyncio.to_thread(
            self._store.record_source, name, result.ok, result.error, self._clock(), unread
        )
        del self._unread[name]
        return result

    def _cooling(self, name: SourceName) -> bool:
        until = self._store.blocked_until(name)
        return until is not None and self._clock() < until

    def _cool_down(self, name: SourceName) -> None:
        self._store.block_source(name, self._clock() + COOLDOWN)

    def _given_up(self, attempt: _Attempt) -> bool:
        count, last = self._failures.get(attempt, (0, self._clock()))
        return count >= MAX_DETAIL_ATTEMPTS and self._clock() - last < _RETRY_BAD_AFTER

    def _count_failures(self, attempts: list[_Attempt]) -> None:
        for attempt in attempts:
            count = self._failures.get(attempt, (0, self._clock()))[0]
            self._failures[attempt] = (count + 1, self._clock())

    async def _fetch(self, source: Source, ref: JobRef) -> Job:
        job = await source.fetch(ref)
        return job.model_copy(update={"fingerprint": ref.fingerprint})

    # --- one job and status -------------------------------------------------

    async def refresh_one(self, job_id: str) -> Job | None:
        """The stored job, read again from its source when older than an hour.

        Falls back to the stored copy on any failure; ``fetched_at`` shows its age.
        """
        stored = await asyncio.to_thread(self._store.get_job, job_id)
        if stored is None:
            return None
        source = self._sources.get(stored.source)
        if source is None or (
            stored.fetched_at is not None and self._clock() - stored.fetched_at < STALE_AFTER
        ):
            return stored
        if await asyncio.to_thread(self._cooling, stored.source):
            return stored
        try:
            # Listed afresh: some sources' links only work within a session.
            refs = await source.list_refs()
            ref = next((r for r in refs if r.key == stored.source_key), None)
            if ref is None:
                return stored
            job = await self._fetch(source, ref)
            await asyncio.to_thread(
                self._store.upsert_jobs, stored.source, [job], False, self._clock()
            )
        except Exception as error:
            if isinstance(error, SourceError) and error.kind == "blocked":
                self._cool_down(stored.source)
            log.warning("%s: ilan yenilenemedi (%s)", stored.source.value, type(error).__name__)
            return stored
        return await asyncio.to_thread(self._store.get_job, job_id) or stored

    def _note(self, name: SourceName, ok: bool | None, now: datetime) -> str | None:
        """ÖSYM has something to list only while a preference round is open."""
        if name != SourceName.osym or not ok or self._store.has_open_jobs(name, now):
            return None
        announced = any(
            job.source != SourceName.osym
            and ApplicationMethod.osym in job.application_methods
            and job.closes_at is not None
            and job.closes_at >= now
            for job in self._store.list_jobs()
        )
        return _NO_GUIDE if announced else _NO_ROUND

    def status(self, now: datetime) -> list[SourceStatus]:
        health = {h.name: h for h in self._store.source_health()}
        totals = self._store.job_counts()
        broken = self._store.skipped_counts()
        elsewhere = not self._lock.locked() and self._store.sync_running(now)
        found = []
        for name in SourceName:
            known = health.get(name) or SourceHealth(name=name, ok=False)
            enabled = name in self._sources
            error = known.error
            if count := broken.get(name):
                error = f"{error or ''} {count} bozuk kayıt atlandı.".strip()
            ok = known.ok if name in health else None
            found.append(
                SourceStatus(
                    name=name,
                    enabled=enabled,
                    ok=ok,
                    note=self._note(name, ok, now) if enabled else None,
                    error=error,
                    last_attempt=known.last_attempt,
                    last_success=known.last_success,
                    unread=self._unread.get(name, known.unread),
                    total=totals.get(name, 0),
                    refreshing=enabled and (name in self._unread or elsewhere),
                )
            )
        return found
