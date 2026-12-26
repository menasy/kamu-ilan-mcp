"""The entry point of the install bundle: runs the newest good version, fetches the next.

The copy inside the bundle is the permanent fallback. Updates live in
``<data dir>/app/<version>``; the user's database is not inside them. Standard library
only, apart from asking platformdirs where the data folder is, as the server does.
"""

import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path

import updater

log = logging.getLogger("kamu_ilan_mcp.launcher")

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_COMMAND = [sys.executable, "-I", "-m", "kamu_ilan_mcp.server"]
AUTO_UPDATE = "KAMU_ILAN_AUTO_UPDATE"
HANG_SECONDS = 45.0  # a version that never answered and is silent this long is broken
_START_DELAY = 3.0  # the update check stays out of the way of the start
_STOPPED = {-signal.SIGINT, -signal.SIGTERM, *([-signal.SIGKILL] if os.name == "posix" else [])}


def data_dir() -> Path:
    if override := os.environ.get("KAMU_ILAN_DATA_DIR"):
        return Path(override).expanduser()
    from platformdirs import user_data_path

    return user_data_path("kamu-ilan-mcp")


def wants_updates(environment: dict[str, str]) -> bool:
    """Only a clear no switches it off: an unset or unfilled setting leaves it on."""
    return environment.get(AUTO_UPDATE, "").strip().lower() not in ("false", "0", "no", "off")


def serve_bundled() -> None:
    from kamu_ilan_mcp.server import main as serve

    serve()


# --- the database ---------------------------------------------------------------


def _schema(db: Path) -> int:
    with closing(sqlite3.connect(db, timeout=10)) as connection:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _copy(source: Path, target: Path) -> None:
    """A consistent copy, also of a database that others have open."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(source, timeout=10)) as read,
        closing(sqlite3.connect(target, timeout=10)) as write,
    ):
        read.backup(write)
    target.chmod(0o600)


def backup(db: Path, app: Path, version: str) -> None:
    """Keep the database as it was before ``version`` first touched it."""
    target = app / "backup" / f"{version}.sqlite3"
    if not db.exists():
        from kamu_ilan_mcp.store import Store

        Store(db).close()  # so that there is something to go back to
    if target.exists() and _schema(db) > _schema(target):
        return  # an earlier try was cut short after it migrated: keep what came before
    part = target.with_suffix(f".{os.getpid()}.part")  # another window may be doing this too
    part.unlink(missing_ok=True)
    _copy(db, part)
    part.replace(target)


def restore(db: Path, app: Path, version: str) -> None:
    """Undo a migration of a version that never answered; nothing else is touched.

    Without a migration the older program can read the database, and whatever another
    window saved meanwhile stays. The migrated file is kept too.
    """
    saved = app / "backup" / f"{version}.sqlite3"
    if not saved.exists():
        return
    if _schema(db) > _schema(saved):
        _copy(db, saved.with_name(f"failed-{version}.sqlite3"))
        _copy(saved, db)
        log.warning("veritabanı %s öncesindeki haline döndürüldü", version)
    saved.unlink()


# --- running a version ------------------------------------------------------------


@dataclass
class Candidate:
    name: str
    command: list[str]
    folder: Path | None = None  # None for the bundled version

    @property
    def unproven(self) -> bool:
        return self.folder is not None and not (self.folder / "served").exists()


def candidates(app: Path, bundled: str) -> list[Candidate]:
    """Newer ready updates, newest first, then the bundled version."""
    found = [
        Candidate(version, updater.server_command(folder), folder)
        for version, folder in updater.installed(app)
        if updater.parse(version) > updater.parse(bundled) and updater.python_of(folder).exists()
    ]
    return [*found, Candidate(bundled, BUNDLED_COMMAND)]


def _response(line: bytes) -> str | None:
    """ "result" or "error" when the line answers a request."""
    try:
        message = json.loads(line)
    except ValueError:
        return None
    if not isinstance(message, dict) or "id" not in message:
        return None
    return next((kind for kind in ("result", "error") if kind in message), None)


class _Relay:
    """Passes stdin to the running version and keeps it until that version has answered.

    A version that breaks before its first answer is replaced without the client
    noticing: what it was sent is sent again to the next one.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent = bytearray()
        self._child: subprocess.Popen[bytes] | None = None
        self._timer: threading.Timer | None = None
        self.answered = False
        self.alive = False  # it has responded, so a long silence is not a hang
        self.closed = False  # the client has ended the conversation
        self.hung = False
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        while True:
            try:
                data = os.read(0, 65536)
            except OSError:
                data = b""
            with self._lock:
                if not data:
                    self.closed = True
                    if self._child and self._child.stdin:
                        with suppress(OSError):
                            self._child.stdin.close()
                    return
                if not self.answered:
                    self._sent += data
                self._write(data)

    def _write(self, data: bytes) -> None:
        child = self._child
        if child is None or child.stdin is None or not data:
            return
        with suppress(OSError, ValueError):  # it has died; the reader of its output sees that
            child.stdin.write(data)
            child.stdin.flush()
        if not self.alive and self._timer is None:
            self._timer = threading.Timer(HANG_SECONDS, self._give_up, [child])
            self._timer.daemon = True
            self._timer.start()

    def _give_up(self, child: subprocess.Popen[bytes]) -> None:
        with self._lock:
            if not self.alive and not self.closed and child is self._child:
                self.hung = True
                child.kill()

    def run(self, candidate: Candidate) -> int | None:
        """The exit code when the session is over; None when this version broke."""
        try:
            child = subprocess.Popen(  # noqa: S603  (our own programs)
                candidate.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
            )
        except OSError:
            return None
        with self._lock:
            self._child, self._timer, self.hung, self.alive = child, None, False, False
            self._write(bytes(self._sent))
            if self.closed and child.stdin:
                with suppress(OSError):
                    child.stdin.close()
        assert child.stdout  # noqa: S101  (asked for above)
        with child.stdout:
            while line := child.stdout.readline():
                if not self.answered:
                    if not line.lstrip().startswith(b"{"):
                        sys.stderr.buffer.write(line)  # not protocol
                        continue
                    if kind := _response(line):
                        self._responded(candidate, kind)
                try:
                    sys.stdout.buffer.write(line)
                    sys.stdout.buffer.flush()
                except OSError:
                    child.kill()
                    return 0
        code = child.wait()
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._child = None
            if child.stdin:
                with suppress(OSError):
                    child.stdin.close()
            if self.answered or (not self.hung and (self.closed or code in _STOPPED)):
                return code
        return None

    def _responded(self, candidate: Candidate, kind: str) -> None:
        """An error shows it runs; only a result shows that it works."""
        with self._lock:
            self.alive = True
            if self._timer:
                self._timer.cancel()
            if kind == "error":
                return
            self.answered = True
            self._sent.clear()
        if candidate.folder and candidate.unproven:
            with suppress(OSError):
                (candidate.folder / "served").touch()
                saved = candidate.folder.parent / "backup" / f"{candidate.name}.sqlite3"
                saved.unlink(missing_ok=True)


def supervise(found: list[Candidate], app: Path) -> int:
    db = app.parent / "kamu.sqlite3"
    relay = _Relay()
    for candidate in found:
        unproven = candidate.unproven
        mark = None
        try:
            if unproven:
                backup(db, app, candidate.name)
            if candidate.folder:
                mark = updater.in_use(candidate.folder)
        except (OSError, sqlite3.Error, RuntimeError) as error:
            log.warning("%s başlatılmadı (%s)", candidate.name, type(error).__name__)
            continue
        try:
            code = relay.run(candidate)
        finally:
            if mark:
                mark.unlink(missing_ok=True)
        if code is not None:
            return code
        if candidate.folder is None:
            break
        log.warning("%s sürümü başlamadı", candidate.name)
        if unproven:
            updater.mark_bad(app, candidate.name)
            try:
                restore(db, app, candidate.name)
            except (OSError, sqlite3.Error) as error:
                log.warning("veritabanı geri yüklenemedi (%s)", type(error).__name__)
    return 1


# --- updating -----------------------------------------------------------------------


def _update_quietly(source: updater.Source, app: Path, current: str, uv: str, delay: float) -> None:
    time.sleep(delay)
    try:
        if found := updater.update(source, app, current, uv):
            log.warning("%s sürümü kuruldu; bir sonraki açılışta kullanılacak", found)
    except Exception as error:  # the running session must never notice
        log.warning("güncelleme yapılamadı: %s", str(error)[:500] or type(error).__name__)


def main(source: updater.Source = updater.GITHUB, delay: float = _START_DELAY) -> None:
    logging.basicConfig(
        level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s"
    )
    try:
        bundled = updater.version_of(ROOT)
        app = data_dir() / "app"
        found = candidates(app, bundled)
        uv = os.environ.get("UV") or shutil.which("uv")
        if uv and wants_updates(dict(os.environ)):
            arguments = (source, app, found[0].name, uv, delay)
            threading.Thread(target=_update_quietly, args=arguments, daemon=True).start()
    except Exception as error:  # nothing about updating may keep the program from starting
        log.warning("güncellemeler kullanılamıyor (%s)", type(error).__name__)
        serve_bundled()
        return
    if len(found) == 1:
        serve_bundled()
        return
    try:
        code = supervise(found, app)
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
