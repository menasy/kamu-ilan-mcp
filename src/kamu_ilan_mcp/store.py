"""SQLite storage shared by every server process of one user.

Jobs are public data; profile, goals, tracking, seen ids and reviews are user
data. Nested models are stored as JSON; ids, source, dates and state have columns.
"""

import os
import sqlite3
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

from platformdirs import user_data_path

from .models import (
    Goal,
    Job,
    Position,
    Profile,
    Review,
    SourceHealth,
    SourceName,
    TrackedJob,
    TrackState,
    refuse_national_id,
)

SCHEMA_VERSION = 1
MISSES_BEFORE_MISSING = 2
_BUSY_SECONDS = 5.0

_SCHEMA = (
    """CREATE TABLE jobs (
        id TEXT PRIMARY KEY, source TEXT NOT NULL, source_key TEXT NOT NULL,
        fingerprint TEXT NOT NULL, published TEXT, closes_at TEXT,
        cancelled INTEGER NOT NULL, fetched_at TEXT NOT NULL,
        misses INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL,
        UNIQUE (source, source_key))""",
    "CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL)",
    "CREATE TABLE goals (id TEXT PRIMARY KEY, data TEXT NOT NULL)",
    """CREATE TABLE tracking (
        job_id TEXT PRIMARY KEY, state TEXT NOT NULL, note TEXT NOT NULL,
        updated_at TEXT NOT NULL, deadline TEXT, cancelled INTEGER NOT NULL)""",
    "CREATE TABLE seen (job_id TEXT PRIMARY KEY, seen_at TEXT NOT NULL)",
    """CREATE TABLE reviews (
        position_id TEXT NOT NULL, profile_hash TEXT NOT NULL, text_version TEXT NOT NULL,
        data TEXT NOT NULL, PRIMARY KEY (position_id, profile_hash, text_version))""",
    "CREATE TABLE aliases (id TEXT PRIMARY KEY, merged_id TEXT NOT NULL)",
    """CREATE TABLE sources (
        name TEXT PRIMARY KEY, ok INTEGER NOT NULL, error TEXT, last_attempt TEXT NOT NULL,
        last_success TEXT, unread INTEGER NOT NULL)""",
    """CREATE TABLE lease (
        id INTEGER PRIMARY KEY CHECK (id = 1), owner TEXT NOT NULL, expires_at REAL NOT NULL)""",
)

_USER_TABLES = ("profile", "goals", "tracking", "seen", "reviews")


def default_db_path() -> Path:
    override = os.environ.get("KAMU_ILAN_DATA_DIR")
    base = Path(override).expanduser() if override else user_data_path("kamu-ilan-mcp")
    return base / "kamu.sqlite3"


def _prepare_file(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    # Only a new file is opened here: closing a second descriptor of a live
    # database would drop this process's SQLite locks.
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    for name in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        with suppress(FileNotFoundError):
            name.chmod(0o600)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


class Store:
    def __init__(self, path: Path) -> None:
        _prepare_file(path)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(
            path, timeout=_BUSY_SECONDS, isolation_level=None, check_same_thread=False
        )
        # Closes the connection even when the owner never calls close().
        self._close = weakref.finalize(self, self._db.close)
        try:
            self._configure()
            self._migrate()
        except BaseException:
            self._close()
            raise

    def _configure(self) -> None:
        self._db.execute(f"PRAGMA busy_timeout={int(_BUSY_SECONDS * 1000)}")
        deadline = time.monotonic() + _BUSY_SECONDS
        while True:
            try:
                self._db.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError:
                # Switching to WAL ignores busy_timeout when two processes start at once.
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA secure_delete=ON")

    def _migrate(self) -> None:
        with self._write() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("Veritabanı bu sürümden daha yeni bir programla oluşturulmuş.")
            if version == 0:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def _rows(self, sql: str, *args: object) -> list[tuple[object, ...]]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def close(self) -> None:
        with self._lock:
            self._close()

    # --- jobs ---------------------------------------------------------------

    def upsert_jobs(
        self, source: SourceName, jobs: list[Job], complete: bool, now: datetime
    ) -> None:
        """Save jobs. ``complete`` says they are the source's whole current list."""
        wrong = [job.id for job in jobs if job.source != source]
        if wrong:
            raise ValueError(f"Jobs of another source given for {source.value}: {wrong}")
        with self._write() as db:
            for job in jobs:
                saved = job.model_copy(update={"fetched_at": now, "missing": False})
                db.execute(
                    """INSERT INTO jobs (id, source, source_key, fingerprint, published,
                        closes_at, cancelled, fetched_at, data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (id) DO UPDATE SET fingerprint=excluded.fingerprint,
                        published=excluded.published, closes_at=excluded.closes_at,
                        cancelled=excluded.cancelled, fetched_at=excluded.fetched_at,
                        data=excluded.data, misses=0""",
                    (
                        job.id,
                        source.value,
                        job.source_key,
                        job.fingerprint,
                        None if job.published is None else job.published.isoformat(),
                        _iso(job.closes_at),
                        job.cancelled,
                        now.isoformat(),
                        saved.model_dump_json(),
                    ),
                )
            if complete:
                self._count_absences(db, source, {job.source_key for job in jobs})

    def mark_missing(
        self, source: SourceName, present_keys: Iterable[str], now: datetime
    ) -> list[str]:
        """Record one complete listing; return ids that just became missing."""
        with self._write() as db:
            return self._count_absences(db, source, set(present_keys))

    def _count_absences(
        self, db: sqlite3.Connection, source: SourceName, present: set[str]
    ) -> list[str]:
        newly_missing: list[str] = []
        rows = db.execute(
            "SELECT id, source_key, misses FROM jobs WHERE source=?", (source.value,)
        ).fetchall()
        for ident, key, misses in rows:
            count = 0 if key in present else misses + 1
            db.execute("UPDATE jobs SET misses=? WHERE id=?", (count, ident))
            if count == MISSES_BEFORE_MISSING:
                newly_missing.append(ident)
        return newly_missing

    def _jobs(self, where: str, *args: object) -> list[Job]:
        # ``where`` is one of the constant fragments below, never user input.
        sql = f"SELECT data, misses FROM jobs {where} ORDER BY rowid"  # noqa: S608
        jobs = []
        for data, misses in self._rows(sql, *args):
            job = Job.model_validate_json(str(data))
            job.missing = int(str(misses)) >= MISSES_BEFORE_MISSING
            jobs.append(job)
        return jobs

    def get_job(self, id: str) -> Job | None:
        found = self._jobs("WHERE id=?", id)
        return found[0] if found else None

    def get_position(self, position_id: str) -> tuple[Job, Position] | None:
        job = self.get_job(position_id.rpartition("#")[0])
        if job is None:
            return None
        return next(((job, p) for p in job.positions if p.id == position_id), None)

    def list_jobs(self, include_missing: bool = False) -> list[Job]:
        jobs = self._jobs("")
        return jobs if include_missing else [job for job in jobs if not job.missing]

    def fingerprints(self, source: SourceName) -> dict[str, str]:
        rows = self._rows("SELECT source_key, fingerprint FROM jobs WHERE source=?", source.value)
        return {str(key): str(fingerprint) for key, fingerprint in rows}

    def save_alias(self, id: str, merged_id: str) -> None:
        """Remember the merged id of a source id; the first one saved stays."""
        with self._write() as db:
            db.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", (id, merged_id))

    def resolve_alias(self, id: str) -> str:
        rows = self._rows("SELECT merged_id FROM aliases WHERE id=?", id)
        return str(rows[0][0]) if rows else id

    # --- profile and goals --------------------------------------------------

    def get_profile(self) -> Profile:
        rows = self._rows("SELECT data FROM profile WHERE id=1")
        return Profile.model_validate_json(str(rows[0][0])) if rows else Profile()

    def save_profile(self, p: Profile) -> None:
        with self._write():
            self._put_profile(p)

    def _put_profile(self, p: Profile) -> None:
        self._db.execute("INSERT OR REPLACE INTO profile VALUES (1, ?)", (p.model_dump_json(),))

    def update_profile(self, change: Callable[[Profile], Profile]) -> tuple[Profile, Profile]:
        """Read, change and save in one transaction; returns (old, new).

        ``change`` must not call the store.
        """
        with self._write():
            old = self.get_profile()
            changed = change(old.model_copy(deep=True))
            # model_copy(update=...) skips validation; warnings would print the values.
            new = Profile.model_validate(changed.model_dump(warnings=False))
            self._put_profile(new)
        return old, new

    def list_goals(self) -> list[Goal]:
        rows = self._rows("SELECT data FROM goals ORDER BY rowid")
        return [Goal.model_validate_json(str(data)) for (data,) in rows]

    def save_goal(self, g: Goal) -> None:
        with self._write():
            self._put_goal(g)

    def _put_goal(self, g: Goal) -> None:
        self._db.execute(
            "INSERT INTO goals VALUES (?, ?) ON CONFLICT (id) DO UPDATE SET data=excluded.data",
            (g.id, g.model_dump_json()),
        )

    def update_goal(self, id: str, change: Callable[[Goal], Goal]) -> tuple[Goal, Goal]:
        """Like update_profile for one goal; KeyError when there is no such goal."""
        with self._write() as db:
            row = db.execute("SELECT data FROM goals WHERE id=?", (id,)).fetchone()
            if row is None:
                raise KeyError(id)
            old = Goal.model_validate_json(row[0])
            changed = change(old.model_copy(deep=True))
            new = Goal.model_validate(changed.model_dump(warnings=False))
            if new.id != id:
                raise ValueError("A goal's id cannot change.")
            self._put_goal(new)
        return old, new

    def delete_goal(self, id: str) -> bool:
        with self._write() as db:
            return db.execute("DELETE FROM goals WHERE id=?", (id,)).rowcount > 0

    # --- tracking, seen and reviews -----------------------------------------

    def set_tracking(self, job_id: str, state: TrackState, note: str, now: datetime) -> TrackedJob:
        """Save the state with the job's current deadline and cancellation."""
        refuse_national_id(note)
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        tracked = TrackedJob(
            job_id=job_id,
            state=state,
            note=note,
            updated_at=now,
            deadline=job.closes_at,
            cancelled=job.cancelled,
        )
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO tracking VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, state.value, note, now.isoformat(), _iso(job.closes_at), job.cancelled),
            )
        return tracked

    def acknowledge_tracking(self, job_id: str, deadline: datetime | None, cancelled: bool) -> None:
        """Replace the snapshot once a change has been reported to the user."""
        with self._write() as db:
            db.execute(
                "UPDATE tracking SET deadline=?, cancelled=? WHERE job_id=?",
                (_iso(deadline), cancelled, job_id),
            )

    def list_tracking(self) -> list[TrackedJob]:
        rows = self._rows(
            "SELECT job_id, state, note, updated_at, deadline, cancelled "
            "FROM tracking ORDER BY rowid"
        )
        columns = ("job_id", "state", "note", "updated_at", "deadline", "cancelled")
        return [TrackedJob.model_validate(dict(zip(columns, row, strict=True))) for row in rows]

    def mark_seen(self, ids: Iterable[str], now: datetime) -> None:
        with self._write() as db:
            db.executemany(
                "INSERT OR IGNORE INTO seen VALUES (?, ?)",
                [(ident, now.isoformat()) for ident in ids],
            )

    def seen_ids(self) -> set[str]:
        return {str(ident) for (ident,) in self._rows("SELECT job_id FROM seen")}

    def save_review(self, r: Review) -> None:
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO reviews VALUES (?, ?, ?, ?)",
                (r.position_id, r.profile_hash, r.text_version, r.model_dump_json()),
            )

    def get_review(self, position_id: str, profile_hash: str, text_version: str) -> Review | None:
        rows = self._rows(
            "SELECT data FROM reviews WHERE position_id=? AND profile_hash=? AND text_version=?",
            position_id,
            profile_hash,
            text_version,
        )
        return Review.model_validate_json(str(rows[0][0])) if rows else None

    # --- sources and sync lease ---------------------------------------------

    def record_source(
        self, name: SourceName, ok: bool, error: str | None, now: datetime, unread: int
    ) -> None:
        with self._write() as db:
            db.execute(
                """INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (name) DO UPDATE SET ok=excluded.ok, error=excluded.error,
                    last_attempt=excluded.last_attempt,
                    last_success=COALESCE(excluded.last_success, last_success),
                    unread=excluded.unread""",
                (
                    name.value,
                    ok,
                    error,
                    now.isoformat(),
                    now.isoformat() if ok else None,
                    unread,
                ),
            )

    def source_health(self) -> list[SourceHealth]:
        rows = self._rows(
            "SELECT name, ok, error, last_attempt, last_success, unread FROM sources ORDER BY name"
        )
        columns = ("name", "ok", "error", "last_attempt", "last_success", "unread")
        return [SourceHealth.model_validate(dict(zip(columns, row, strict=True))) for row in rows]

    def try_sync_lease(self, owner: str, now: datetime, seconds: float) -> bool:
        """Take or renew the single sync lease; False while another owner holds it."""
        with self._write() as db:
            row = db.execute("SELECT owner, expires_at FROM lease WHERE id=1").fetchone()
            if row and row[0] != owner and row[1] > now.timestamp():
                return False
            db.execute(
                "INSERT OR REPLACE INTO lease VALUES (1, ?, ?)", (owner, now.timestamp() + seconds)
            )
            return True

    def release_sync_lease(self, owner: str) -> None:
        with self._write() as db:
            db.execute("DELETE FROM lease WHERE owner=?", (owner,))

    def sync_running(self, now: datetime) -> bool:
        return bool(self._rows("SELECT 1 FROM lease WHERE expires_at > ?", now.timestamp()))

    # --- user data ----------------------------------------------------------

    def user_data_counts(self) -> dict[str, int]:
        counts = {}
        with self._lock:
            for table in _USER_TABLES:
                sql = f"SELECT COUNT(*) FROM {table}"  # noqa: S608
                counts[table] = int(self._db.execute(sql).fetchone()[0])
        return counts

    def delete_user_data(self) -> dict[str, int]:
        """Delete everything about the user; public jobs and source state stay."""
        counts = {}
        with self._write() as db:
            for table in _USER_TABLES:
                counts[table] = db.execute(f"DELETE FROM {table}").rowcount  # noqa: S608
        with self._lock:
            # Drop the deleted rows' old copies from the write-ahead log too.
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return counts
