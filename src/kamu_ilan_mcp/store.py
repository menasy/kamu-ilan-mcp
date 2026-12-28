"""SQLite storage shared by every server process of one user.

Jobs are public data; profile, goals, tracking, seen ids and reviews are user
data and belong to one person each (``Store.for_person``). Nested models are
stored as JSON; ids, source, dates and state have columns.
"""

import copy
import logging
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from platformdirs import user_data_path

from .models import (
    ISTANBUL,
    STORED,
    CodeBook,
    Education,
    Goal,
    Job,
    Position,
    PositionDetails,
    Profile,
    Review,
    SourceHealth,
    SourceName,
    TextStatus,
    TrackedJob,
    TrackState,
    refuse_national_id,
)
from .notices import keeps_open
from .sanitize import clean
from .text import fold

log = logging.getLogger(__name__)

SCHEMA_VERSION = 5
MAX_NAME = 40
MISSES_BEFORE_MISSING = 2
# A listing that holds less than half of the jobs still open is taken for a
# broken one until it has lasted this long. Smaller sources are always believed.
SHRINK_MIN_OPEN = 8
SHRINK_ACCEPT_AFTER = timedelta(hours=48)
_REPLACEABLE_FOR = timedelta(days=7)  # after the old announcement closed
_BUSY_SECONDS = 5.0
_WIPE_TRIES = 5  # to clear the write-ahead log while another process reads
_WIPE_WAIT_MS = 200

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

_SCHEMA_2 = (
    "ALTER TABLE jobs ADD COLUMN tries INTEGER NOT NULL DEFAULT 0",  # bad reads in a row
    "ALTER TABLE jobs ADD COLUMN tried_at TEXT",
    "CREATE TABLE shrinks (source TEXT PRIMARY KEY, since TEXT NOT NULL)",
    "CREATE TABLE enabled_sources (name TEXT PRIMARY KEY)",
)

_SCHEMA_3 = ("CREATE TABLE cooldowns (source TEXT PRIMARY KEY, until TEXT NOT NULL)",)
# Public data like the jobs: what the codes of one round mean.
_SCHEMA_4 = ("CREATE TABLE code_books (round TEXT PRIMARY KEY, data TEXT NOT NULL)",)

# Every user table gets its owner; what there was becomes one unnamed person. Old
# column names stay, and the owner comes last: the launcher of 0.3.0 still compares
# the tables by those names before it undoes a migration (run_server.restore).
_OWNER = "REFERENCES people (id)"
_PERSONAL = {
    "profile": f"id INTEGER PRIMARY KEY {_OWNER}, data TEXT NOT NULL",
    "goals": f"""id TEXT NOT NULL, data TEXT NOT NULL, person INTEGER NOT NULL {_OWNER},
        PRIMARY KEY (person, id)""",
    "tracking": f"""job_id TEXT NOT NULL, state TEXT NOT NULL, note TEXT NOT NULL,
        updated_at TEXT NOT NULL, deadline TEXT, cancelled INTEGER NOT NULL,
        person INTEGER NOT NULL {_OWNER}, PRIMARY KEY (person, job_id)""",
    "seen": f"""job_id TEXT NOT NULL, seen_at TEXT NOT NULL,
        person INTEGER NOT NULL {_OWNER}, PRIMARY KEY (person, job_id)""",
    "reviews": f"""position_id TEXT NOT NULL, profile_hash TEXT NOT NULL,
        text_version TEXT NOT NULL, data TEXT NOT NULL, person INTEGER NOT NULL {_OWNER},
        PRIMARY KEY (person, position_id, profile_hash, text_version)""",
}
_SCHEMA_5 = (
    # AUTOINCREMENT: the id of a deleted person is never given to another one.
    """CREATE TABLE people (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, folded TEXT UNIQUE,
        created_at TEXT NOT NULL, view TEXT)""",
    "INSERT INTO people (created_at) VALUES (datetime('now'))",
    *(
        statement
        for table, columns in _PERSONAL.items()
        for statement in (
            f"ALTER TABLE {table} RENAME TO old_{table}",
            f"CREATE TABLE {table} ({columns})",
            f"INSERT INTO {table} SELECT *{'' if table == 'profile' else ', 1'} "  # noqa: S608
            f"FROM old_{table} ORDER BY rowid",
            f"DROP TABLE old_{table}",
        )
    ),
)
_MIGRATIONS = (_SCHEMA, _SCHEMA_2, _SCHEMA_3, _SCHEMA_4, _SCHEMA_5)

_USER_TABLES = tuple(_PERSONAL)


def _owner_column(table: str) -> str:
    return "id" if table == "profile" else "person"


@dataclass(frozen=True)
class Person:
    id: int
    name: str | None  # None: the records from before names


class WhoseError(LookupError):
    """Several people are kept and it was not said whose records are meant."""


class PersonGoneError(LookupError):
    """The person was deleted, here or by another process."""


def person_name(written: str) -> str:
    """The name as it is kept: one short line of plain words."""
    name = " ".join(written.split(" ")).strip()
    if not name:
        raise ValueError("Ad boş olamaz.")
    refuse_national_id(name)
    if clean(name) != name or "\n" in name or not all(c.isalnum() or c in " .'’-" for c in name):
        raise ValueError("Ad tek satır olmalı; yalnız harf, rakam, boşluk, nokta, ' ve - olabilir.")
    if len(name) > MAX_NAME:
        raise ValueError(f"Ad en fazla {MAX_NAME} karakter olabilir.")
    return name


@dataclass(frozen=True)
class ReadState:
    """What deciding whether to read a stored job again needs."""

    fingerprint: str
    closes_at: datetime | None
    fetched_at: datetime
    text_status: TextStatus
    tries: int  # bad reads in a row
    tried_at: datetime | None


def _round_order(round_: str) -> list[int]:
    """ "KPSS-2026/10" comes after "KPSS-2026/9"."""
    return [int(number) for number in re.findall(r"\d+", round_)]


def _bare(job: Job) -> bool:
    """No rows, or only the one an adapter makes up when it got none."""
    rows = job.positions
    return not rows or (
        len(rows) == 1
        and not rows[0].text
        and not rows[0].places.provinces
        and not rows[0].places.nationwide
        and rows[0].structured == PositionDetails()
    )


def _worse(new: Job, old: Job) -> bool:
    if old.text_status == "ok" and new.text_status != "ok":
        return True
    return new.source != SourceName.kamu_ik and _bare(new) and not _bare(old)


def _same_announcement(a: Job, b: Job) -> bool:
    """Institution and title agree, and the publication date or else the first day."""
    if (fold(a.institution), fold(a.title)) != (fold(b.institution), fold(b.title)):
        return False
    if a.published or b.published:
        return a.published == b.published
    if a.opens_at is None or b.opens_at is None:
        return False
    return a.opens_at.date() == b.opens_at.date()


def lease_owner() -> str:
    """A name for this process's sync lease that shows whether it still lives."""
    return f"{os.getpid()}@{socket.gethostname()}#{uuid4().hex}"


def _dead(owner: str) -> bool:
    """The owner was a process of this machine that is gone."""
    pid, _, rest = owner.partition("@")
    host = rest.rpartition("#")[0]
    # On Windows a signal 0 would interrupt the process, so the lease just expires there.
    if os.name != "posix" or not pid.isdecimal() or host != socket.gethostname():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def default_db_path() -> Path:
    override = os.environ.get("KAMU_ILAN_DATA_DIR")
    base = Path(override).expanduser() if override else user_data_path("kamu-ilan-mcp")
    return base / "kamu.sqlite3"


def _prepare_file(path: Path) -> None:
    if not path.parent.is_dir():  # a folder the user chose keeps its own mode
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


class NewerDatabaseError(RuntimeError):
    """Written by a newer version, for example by the other way of installing."""


class Deleted(dict[str, int]):
    """How many records were deleted, by kind.

    ``complete`` is False while another process's open read keeps old copies of
    them in the database files; deleting again later finishes the clean-up.
    """

    complete: bool = True


def _faculty_keys(educations: list[Education]) -> list[str]:
    """The fact that holds each diploma's faculty: an older version reads and keeps facts,
    but refuses a key it does not know inside a diploma."""
    keys: list[str] = []
    for e in educations:
        about = f"{e.level.value}: {e.department}" if e.department else e.level.value
        key = f"Fakülte ({about})"
        twins = sum(k == key or k.startswith(f"{key} #") for k in keys)
        keys.append(f"{key} #{twins + 1}" if twins else key)
    return keys


def _faculties_as_facts(p: Profile) -> Profile:
    facts = dict(p.facts)
    educations = []
    for key, e in zip(_faculty_keys(p.educations), p.educations, strict=True):
        if e.faculty:
            facts[key] = e.faculty
        educations.append(e.model_copy(update={"faculty": None}))
    return p.model_copy(update={"educations": educations, "facts": facts})


def _with_faculties(p: Profile) -> Profile:
    facts = dict(p.facts)
    educations = [
        e.model_copy(update={"faculty": facts.pop(key, None) or e.faculty})
        for key, e in zip(_faculty_keys(p.educations), p.educations, strict=True)
    ]
    return p.model_copy(update={"educations": educations, "facts": facts})


class Store:
    person: int | None = None  # whose records; None: the only person there is
    _root: "Store | None" = None  # for a person's view: the store that holds the connection

    def __init__(self, path: Path) -> None:
        _prepare_file(path)
        # Copies the bundle's updater makes of this database (see run_server.backup).
        self._copies = path.parent / "app" / "backup"
        self._lock = threading.RLock()
        self._skipped: dict[str, SourceName] = {}  # stored records that cannot be read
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
                raise NewerDatabaseError(
                    "Kayıtlarınız programın daha yeni bir sürümüyle yazılmış. Kayıtlar duruyor, "
                    "silinmedi. Bu kurulumu güncelleyin."
                )
            if version == SCHEMA_VERSION:
                return
            for statements in _MIGRATIONS[version:]:
                for statement in statements:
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

    # --- people ---------------------------------------------------------------

    def for_person(self, id: int) -> "Store":
        """The same database, reading and writing only this person's records."""
        view = copy.copy(self)
        view.person = id
        view._root = self  # the connection is closed with the store that opened it
        return view

    def people(self) -> list[Person]:
        rows = self._rows("SELECT id, name FROM people ORDER BY id")
        return [Person(int(str(i)), None if n is None else str(n)) for i, n in rows]

    def _who(self) -> int:
        """Whose records this call is about; never a guess among several."""
        if self.person is None:
            rows = self._rows("SELECT id FROM people LIMIT 2")
            if len(rows) != 1:
                raise WhoseError
            return int(str(rows[0][0]))
        if not self._rows("SELECT 1 FROM people WHERE id=?", self.person):
            raise PersonGoneError
        return self.person

    def list_view(self) -> str | None:
        """How this person asked to see lists; None when they never said."""
        found = self._rows("SELECT view FROM people WHERE id=?", self._who())[0][0]
        return None if found is None else str(found)

    def set_list_view(self, view: str) -> None:
        with self._write() as db:
            db.execute("UPDATE people SET view=? WHERE id=?", (view, self._who()))

    def check_new_person(self, written: str, first: str | None = None) -> str:
        """The name to keep, or why nobody can be added under it now.

        ``first`` names the one person still unnamed, in the same step.
        """
        name = person_name(written)
        people = self.people()
        first = self._new_first_name(first, people)
        self._refuse_twin(name, None)
        unnamed = any(p.name is None for p in people)
        if first is not None:
            if len(people) != 1 or not unnamed:
                raise ValueError("İlk kişinin adı zaten var; rename_to vermeyin.")
            if fold(person_name(first)) == fold(name):
                raise ValueError(f"İki kişiye aynı ad verilemez: {name}.")
        elif unnamed and not self.only_and_empty(people):
            raise ValueError(
                "Kayıtlı ilk kişinin adı yok: kayıtların kime ait olduğunu sorun, sonra "
                "kamu_update_profile çağrısında yeni kişiyle birlikte onun adını rename_to "
                "ile verin."
            )
        return name

    def add_person(self, written: str, first: str | None = None) -> Person:
        """A new person; the first name goes to the unnamed one who has nothing yet."""
        with self._write() as db:
            name = self.check_new_person(written, first)
            people = self.people()
            first = self._new_first_name(first, people)
            if first is not None:
                self._set_name(db, people[0].id, person_name(first))
            elif self.only_and_empty(people):
                self._set_name(db, people[0].id, name)
                return Person(people[0].id, name)
            added = db.execute(
                "INSERT INTO people (name, folded, created_at) VALUES (?, ?, datetime('now'))",
                (name, fold(name)),
            ).lastrowid
            assert added is not None  # noqa: S101  (an INSERT always has one)
            return Person(added, name)

    @staticmethod
    def _new_first_name(first: str | None, people: list[Person]) -> str | None:
        """None when ``first`` only repeats the first person's stored name."""
        kept = people[0].name if people else None
        return None if first and kept and fold(first.strip()) == fold(kept) else first

    def rename_person(self, id: int, written: str) -> str:
        name = person_name(written)
        with self._write() as db:
            self._refuse_twin(name, id)
            if not self._set_name(db, id, name):
                raise PersonGoneError
        return name

    def only_and_empty(self, people: list[Person]) -> bool:
        if len(people) != 1 or people[0].name is not None:
            return False
        return not any(self.for_person(people[0].id).user_data_counts().values())

    def _refuse_twin(self, name: str, own: int | None) -> None:
        rows = self._rows("SELECT id, name FROM people WHERE folded=?", fold(name))
        if rows and rows[0][0] != own:
            raise ValueError(
                f"“{rows[0][1]}” adında biri zaten kayıtlı. Ayırt edici bir ad verin "
                f"(ör. “{name[: MAX_NAME - 3]} A.”)."
            )

    def _set_name(self, db: sqlite3.Connection, id: int, name: str) -> bool:
        sql = "UPDATE people SET name=?, folded=? WHERE id=?"
        return db.execute(sql, (name, fold(name), id)).rowcount > 0

    # --- jobs ---------------------------------------------------------------

    def upsert_jobs(
        self, source: SourceName, jobs: list[Job], complete: bool, now: datetime
    ) -> None:
        """Save jobs. ``complete`` says they are the source's whole current list.

        A good copy is never replaced by a worse one; a bad read is counted.
        """
        wrong = [job.id for job in jobs if job.source != source]
        if wrong:
            raise ValueError(f"Jobs of another source given for {source.value}: {wrong}")
        with self._write() as db:
            for job in jobs:
                row = db.execute("SELECT data, tries FROM jobs WHERE id=?", (job.id,)).fetchone()
                tries = 0 if row is None else int(row[1])
                old = None if row is None else self._load(job.id, source, row[0])
                self._skipped.pop(job.id, None)
                if old is not None and _worse(job, old):
                    self._keep_copy(db, old, job, tries + 1, now)
                    continue
                tries = tries + 1 if job.text_status == "unreadable" else 0
                saved = job.model_copy(update={"fetched_at": now, "missing": False})
                db.execute(
                    """INSERT INTO jobs (id, source, source_key, fingerprint, published,
                        closes_at, cancelled, fetched_at, data, tries, tried_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (id) DO UPDATE SET fingerprint=excluded.fingerprint,
                        published=excluded.published, closes_at=excluded.closes_at,
                        cancelled=excluded.cancelled, fetched_at=excluded.fetched_at,
                        data=excluded.data, misses=0, tries=excluded.tries,
                        tried_at=excluded.tried_at""",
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
                        tries,
                        now.isoformat(),
                    ),
                )
            if complete:
                self._count_absences(db, source, {job.source_key for job in jobs})

    def _keep_copy(
        self, db: sqlite3.Connection, old: Job, new: Job, tries: int, now: datetime
    ) -> None:
        """Keep the stored text and rows, but not out of date: dates, title, cancellation."""
        update: dict[str, object] = {
            "title": new.title,
            "cancelled": old.cancelled or new.cancelled,
        }
        if new.opens_at is not None:
            update["opens_at"] = new.opens_at
        if new.closes_at is not None:
            update["closes_at"] = new.closes_at
            update["close_time_known"] = new.close_time_known
        kept = old.model_copy(update=update)
        db.execute(
            """UPDATE jobs SET data=?, closes_at=?, cancelled=?, tries=?, tried_at=?, misses=0
            WHERE id=?""",
            (
                kept.model_dump_json(),
                _iso(kept.closes_at),
                kept.cancelled,
                tries,
                now.isoformat(),
                kept.id,
            ),
        )

    def accept_listing(self, source: SourceName, present: set[str], now: datetime) -> bool:
        """Whether absences in this listing may count: not after a sudden sharp shrink."""
        with self._write() as db:
            rows = db.execute(
                "SELECT source_key, closes_at FROM jobs "
                "WHERE source=? AND misses<? AND cancelled=0",
                (source.value, MISSES_BEFORE_MISSING),
            ).fetchall()
            still_open = [
                key
                for key, closes in rows
                if closes is None or datetime.fromisoformat(closes) >= now
            ]
            listed = sum(key in present for key in still_open)
            if len(still_open) < SHRINK_MIN_OPEN or listed * 2 >= len(still_open):
                db.execute("DELETE FROM shrinks WHERE source=?", (source.value,))
                return True
            db.execute(
                "INSERT OR IGNORE INTO shrinks VALUES (?, ?)", (source.value, now.isoformat())
            )
            since = db.execute(
                "SELECT since FROM shrinks WHERE source=?", (source.value,)
            ).fetchone()[0]
            return now - datetime.fromisoformat(since) >= SHRINK_ACCEPT_AFTER

    def read_state(self, source: SourceName) -> dict[str, ReadState]:
        rows = self._rows(
            "SELECT id, source_key, data, tries, tried_at FROM jobs WHERE source=?", source.value
        )
        found = {}
        for ident, key, data, tries, tried_at in rows:
            job = self._load(str(ident), source, str(data))
            if job is None or job.fetched_at is None:  # upsert_jobs always sets it
                continue
            found[str(key)] = ReadState(
                fingerprint=job.fingerprint,
                closes_at=job.closes_at,
                fetched_at=job.fetched_at,
                text_status=job.text_status,
                tries=int(str(tries)),
                tried_at=None if tried_at is None else datetime.fromisoformat(str(tried_at)),
            )
        return found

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
        sql = f"SELECT id, source, data, misses FROM jobs {where} ORDER BY rowid"  # noqa: S608
        jobs = []
        for ident, source, data, misses in self._rows(sql, *args):
            job = self._load(str(ident), SourceName(str(source)), str(data))
            if job is None:
                continue
            job.missing = int(str(misses)) >= MISSES_BEFORE_MISSING
            # Also for rows saved before the rule knew these titles.
            if job.cancelled and keeps_open(job.title):
                job.cancelled = False
            jobs.append(job)
        return jobs

    def _load(self, ident: str, source: SourceName, data: str) -> Job | None:
        """A stored job, or None when it is broken: one record must not stop the rest."""
        try:
            job = Job.model_validate_json(data)
            for moment in (job.opens_at, job.closes_at):
                if moment is not None:
                    moment.astimezone(ISTANBUL)  # fails at the ends of the calendar
        except (ValueError, OverflowError) as error:
            if ident not in self._skipped:
                log.warning("%s: bozuk bir kayıt atlandı (%s)", source.value, type(error).__name__)
            self._skipped[ident] = source
            return None
        self._skipped.pop(ident, None)
        return job

    def has_open_jobs(self, source: SourceName, now: datetime) -> bool:
        """Whether a listed announcement of the source is still open."""
        rows = self._rows(
            "SELECT closes_at FROM jobs WHERE source=? AND misses<? AND cancelled=0",
            source.value,
            MISSES_BEFORE_MISSING,
        )
        return any(
            closes is None or datetime.fromisoformat(str(closes)) >= now for (closes,) in rows
        )

    def skipped_counts(self) -> dict[SourceName, int]:
        """Broken records met so far, per source."""
        return dict(Counter(self._skipped.values()))

    def block_source(self, source: SourceName, until: datetime) -> None:
        """The site refused us: no process asks it again before ``until``."""
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO cooldowns VALUES (?, ?)", (source.value, until.isoformat())
            )

    def blocked_until(self, source: SourceName) -> datetime | None:
        rows = self._rows("SELECT until FROM cooldowns WHERE source=?", source.value)
        return datetime.fromisoformat(str(rows[0][0])) if rows else None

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

    def relink_replaced(
        self, source: SourceName, new_ids: Iterable[str], listed: set[str], now: datetime
    ) -> None:
        """Carry the user's data over when a source gave an announcement a new id.

        That is when exactly one job that left the listing and exactly one newly
        listed job are the same announcement.
        """
        jobs = self._jobs("WHERE source=?", source.value)
        by_id = {job.id: job for job in jobs}
        for ident in new_ids:
            new = by_id.get(ident)
            if new is None:
                continue
            same = [job for job in jobs if _same_announcement(job, new)]
            old = [
                job
                for job in same
                if job.source_key not in listed
                and not job.cancelled
                and (job.closes_at is None or job.closes_at >= now - _REPLACEABLE_FOR)
            ]
            if len(old) == 1 and sum(job.source_key in listed for job in same) == 1:
                self._replace_id(old[0].id, new.id)

    def _replace_id(self, old: str, new: str) -> None:
        with self._write() as db:
            root, passed = old, {old}
            while row := db.execute("SELECT merged_id FROM aliases WHERE id=?", (root,)).fetchone():
                if row[0] in passed:
                    break
                root = str(row[0])
                passed.add(root)
            # An old id that was joined to others keeps that merged id.
            pair = (old, new) if root == old else (new, root)
            db.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", pair)
            db.execute("UPDATE OR IGNORE tracking SET job_id=? WHERE job_id=?", (new, old))
            db.execute(
                "INSERT OR IGNORE INTO seen SELECT ?, seen_at, person FROM seen WHERE job_id=?",
                (new, old),
            )
            prefix = f"{old}#"
            reviews = db.execute(
                "SELECT data, person FROM reviews WHERE substr(position_id, 1, ?)=?",
                (len(prefix), prefix),
            ).fetchall()
            for data, person in reviews:
                try:
                    review = Review.model_validate_json(data)
                except ValueError:
                    continue
                row_number = review.position_id.removeprefix(prefix)
                moved = review.model_copy(update={"position_id": f"{new}#{row_number}"})
                db.execute(
                    "INSERT OR IGNORE INTO reviews VALUES (?, ?, ?, ?, ?)",
                    (
                        moved.position_id,
                        moved.profile_hash,
                        moved.text_version,
                        moved.model_dump_json(),
                        person,
                    ),
                )

    def save_alias(self, id: str, merged_id: str) -> None:
        """Remember the merged id of a source id; the first one saved stays."""
        with self._write() as db:
            db.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", (id, merged_id))

    def resolve_alias(self, id: str) -> str:
        rows = self._rows("SELECT merged_id FROM aliases WHERE id=?", id)
        return str(rows[0][0]) if rows else id

    # --- profile and goals --------------------------------------------------

    def get_profile(self) -> Profile:
        rows = self._rows("SELECT data FROM profile WHERE id=?", self._who())
        if not rows:
            return Profile()
        return _with_faculties(Profile.model_validate_json(str(rows[0][0]), context=STORED))

    def save_profile(self, p: Profile) -> None:
        with self._write():
            self._put_profile(p)

    def _put_profile(self, p: Profile) -> None:
        data = _faculties_as_facts(p).model_dump_json()
        self._db.execute("INSERT OR REPLACE INTO profile VALUES (?, ?)", (self._who(), data))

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
        rows = self._rows("SELECT data FROM goals WHERE person=? ORDER BY rowid", self._who())
        return [Goal.model_validate_json(str(data), context=STORED) for (data,) in rows]

    def save_goal(self, g: Goal) -> None:
        with self._write():
            self._put_goal(g)

    def _put_goal(self, g: Goal) -> None:
        self._db.execute(
            "INSERT INTO goals VALUES (?, ?, ?) "
            "ON CONFLICT (person, id) DO UPDATE SET data=excluded.data",
            (g.id, g.model_dump_json(), self._who()),
        )

    def update_goal(self, id: str, change: Callable[[Goal], Goal]) -> tuple[Goal, Goal]:
        """Like update_profile for one goal; KeyError when there is no such goal."""
        with self._write() as db:
            sql = "SELECT data FROM goals WHERE person=? AND id=?"
            row = db.execute(sql, (self._who(), id)).fetchone()
            if row is None:
                raise KeyError(id)
            old = Goal.model_validate_json(row[0], context=STORED)
            changed = change(old.model_copy(deep=True))
            new = Goal.model_validate(changed.model_dump(warnings=False))
            if new.id != id:
                raise ValueError("A goal's id cannot change.")
            self._put_goal(new)
        return old, new

    def delete_goal(self, id: str) -> bool:
        with self._write() as db:
            sql = "DELETE FROM goals WHERE person=? AND id=?"
            return db.execute(sql, (self._who(), id)).rowcount > 0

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
                "INSERT OR REPLACE INTO tracking VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    state.value,
                    note,
                    now.isoformat(),
                    _iso(job.closes_at),
                    job.cancelled,
                    self._who(),
                ),
            )
        return tracked

    def acknowledge_tracking(self, job_id: str, deadline: datetime | None, cancelled: bool) -> None:
        """Replace the snapshot once a change has been reported to the user."""
        with self._write() as db:
            db.execute(
                "UPDATE tracking SET deadline=?, cancelled=? WHERE person=? AND job_id=?",
                (_iso(deadline), cancelled, self._who(), job_id),
            )

    def list_tracking(self) -> list[TrackedJob]:
        rows = self._rows(
            "SELECT job_id, state, note, updated_at, deadline, cancelled "
            "FROM tracking WHERE person=? ORDER BY rowid",
            self._who(),
        )
        columns = ("job_id", "state", "note", "updated_at", "deadline", "cancelled")
        found = []
        for row in rows:
            data = dict(zip(columns, row, strict=True))
            try:
                found.append(TrackedJob.model_validate(data, context=STORED))
            except ValueError:
                log.warning("Bozuk bir takip kaydı atlandı.")
        return found

    def followed_ids(self) -> set[str]:
        """Every job anyone follows: merging is shared, so it keeps all of them."""
        return {str(ident) for (ident,) in self._rows("SELECT job_id FROM tracking")}

    def mark_seen(self, ids: Iterable[str], now: datetime) -> None:
        with self._write() as db:
            who = self._who()
            db.executemany(
                "INSERT OR IGNORE INTO seen VALUES (?, ?, ?)",
                [(ident, now.isoformat(), who) for ident in ids],
            )

    def seen_ids(self) -> set[str]:
        rows = self._rows("SELECT job_id FROM seen WHERE person=?", self._who())
        return {str(ident) for (ident,) in rows}

    def save_review(self, r: Review) -> None:
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO reviews VALUES (?, ?, ?, ?, ?)",
                (r.position_id, r.profile_hash, r.text_version, r.model_dump_json(), self._who()),
            )

    def get_review(self, position_id: str, profile_hash: str, text_version: str) -> Review | None:
        rows = self._rows(
            "SELECT data FROM reviews "
            "WHERE person=? AND position_id=? AND profile_hash=? AND text_version=?",
            self._who(),
            position_id,
            profile_hash,
            text_version,
        )
        try:
            return Review.model_validate_json(str(rows[0][0])) if rows else None
        except ValueError:
            return None  # answered again rather than breaking every search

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
            if row and row[0] != owner and row[1] > now.timestamp() and not _dead(row[0]):
                return False
            db.execute(
                "INSERT OR REPLACE INTO lease VALUES (1, ?, ?)", (owner, now.timestamp() + seconds)
            )
            return True

    def release_sync_lease(self, owner: str) -> None:
        with self._write() as db:
            db.execute("DELETE FROM lease WHERE owner=?", (owner,))

    def sync_running(self, now: datetime) -> bool:
        rows = self._rows("SELECT owner FROM lease WHERE expires_at > ?", now.timestamp())
        return any(not _dead(str(owner)) for (owner,) in rows)

    def set_enabled_sources(self, names: Iterable[SourceName]) -> None:
        """Which sources are switched on; saving joins waits for exactly these."""
        with self._write() as db:
            db.execute("DELETE FROM enabled_sources")
            db.executemany(
                "INSERT OR IGNORE INTO enabled_sources VALUES (?)",
                [(name.value,) for name in names],
            )

    def all_sources_read(self) -> bool:
        """Every switched-on source has been read successfully at least once."""
        rows = self._rows(
            "SELECT s.last_success FROM enabled_sources e LEFT JOIN sources s USING (name)"
        )
        return bool(rows) and all(last is not None for (last,) in rows)

    def job_counts(self) -> dict[SourceName, int]:
        """Listed jobs per source, without reading them."""
        rows = self._rows(
            "SELECT source, COUNT(*) FROM jobs WHERE misses<? GROUP BY source",
            MISSES_BEFORE_MISSING,
        )
        return {SourceName(str(name)): int(str(count)) for name, count in rows}

    # --- user data ----------------------------------------------------------

    def user_data_counts(self) -> dict[str, int]:
        with self._lock:
            who = self._who()
            counts = {}
            for table in _USER_TABLES:
                sql = f"SELECT COUNT(*) FROM {table} WHERE {_owner_column(table)}=?"  # noqa: S608
                counts[table] = int(self._db.execute(sql, (who,)).fetchone()[0])
        return counts

    # --- code books ---------------------------------------------------------

    def save_code_book(self, book: CodeBook) -> None:
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO code_books VALUES (?, ?)",
                (book.round, book.model_dump_json()),
            )

    def code_book(self, round: str | None = None) -> CodeBook | None:
        """The book of one round; without a name, of the newest round."""
        rounds = [str(name) for (name,) in self._rows("SELECT round FROM code_books")]
        if not rounds:
            return None
        wanted = round if round is not None else max(rounds, key=_round_order)
        rows = self._rows("SELECT data FROM code_books WHERE round=?", wanted)
        if not rows:
            return None
        try:
            return CodeBook.model_validate_json(str(rows[0][0]))
        except ValueError:
            log.warning("Bozuk nitelik kodu sözlüğü atlandı.")
            return None

    def delete_user_data(self) -> Deleted:
        """Delete one person with everything about them; the others stay as they are."""
        counts = Deleted()
        with self._write() as db:
            who = self._who()
            for table in _USER_TABLES:
                sql = f"DELETE FROM {table} WHERE {_owner_column(table)}=?"  # noqa: S608
                counts[table] = db.execute(sql, (who,)).rowcount
            db.execute("DELETE FROM people WHERE id=?", (who,))
            db.execute(
                "INSERT INTO people (created_at) "
                "SELECT datetime('now') WHERE NOT EXISTS (SELECT 1 FROM people)"
            )
        shutil.rmtree(self._copies, ignore_errors=True)
        counts.complete = self._empty_log() and not self._copies.exists()
        return counts

    def _empty_log(self) -> bool:
        """Drop the deleted rows' old copies from the write-ahead log too.

        ``secure_delete`` already overwrites them in the database itself.
        """
        with self._lock:
            self._db.execute(f"PRAGMA busy_timeout={_WIPE_WAIT_MS}")
            try:
                for _ in range(_WIPE_TRIES):
                    with suppress(sqlite3.OperationalError):
                        if self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0:
                            return True
                return False
            finally:
                self._db.execute(f"PRAGMA busy_timeout={int(_BUSY_SECONDS * 1000)}")
