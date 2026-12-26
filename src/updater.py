"""Installs a newer release of the bundle beside the running one.

Standard library only (certifi is used when it is there). Everything that goes wrong
raises UpdateError and leaves the installed versions as they were.
"""

import hashlib
import io
import json
import logging
import os
import re
import shutil
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

log = logging.getLogger("kamu_ilan_mcp.updater")

REPOSITORY = "https://github.com/menasy/kamu-ilan-mcp"
ASSET = "kamu-ilan-mcp.mcpb"
MAX_NOTE = 4_096
MAX_BUNDLE = 20 * 1024 * 1024
MAX_UNPACKED = 40 * 1024 * 1024
MAX_FILES = 500
_DOWNLOAD_SECONDS = 300.0
_SYNC_SECONDS = 600.0
_TEST_SECONDS = 90.0
_STALE_SECONDS = 30 * 60
_KEPT = 2
_VERSION = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})")


class UpdateError(Exception):
    pass


# Nothing outside the code can change where updates come from: no environment
# variable, no file. Tests pass their own Source.
@dataclass(frozen=True)
class Source:
    base: str
    scheme: str = "https"
    hosts: tuple[str, ...] = ("github.com", ".githubusercontent.com")
    timeout: float = 20.0

    def allows(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        return parts.scheme == self.scheme and any(
            host == allowed or (allowed.startswith(".") and host.endswith(allowed))
            for allowed in self.hosts
        )


GITHUB = Source(f"{REPOSITORY}/releases")


def parse(version: str) -> tuple[int, int, int]:
    found = _VERSION.fullmatch(version)
    if not found:
        raise UpdateError(f"not a version number: {version[:40]!r}")
    return int(found[1]), int(found[2]), int(found[3])


def _context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    # A downloaded Python on macOS may see no system certificates.
    with suppress(ImportError, OSError):
        import certifi

        context.load_verify_locations(certifi.where())
    return context


def fetch(url: str, source: Source, cap: int) -> bytes:
    class Guard(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self, req: Any, fp: Any, code: int, msg: str, hdrs: Any, new: str
        ) -> Any:
            if not source.allows(new):
                raise UpdateError("redirected away from GitHub")
            return super().redirect_request(req, fp, code, msg, hdrs, new)

    if not source.allows(url):
        raise UpdateError("the address is not allowed")
    handlers: list[urllib.request.BaseHandler] = [Guard()]
    if source.scheme == "https":
        handlers.append(urllib.request.HTTPSHandler(context=_context()))
    opener = urllib.request.build_opener(*handlers)
    deadline = time.monotonic() + _DOWNLOAD_SECONDS
    data = bytearray()
    try:
        with opener.open(url, timeout=source.timeout) as response:
            while chunk := response.read1(65536):
                data += chunk
                if len(data) > cap:
                    raise UpdateError("the file is larger than expected")
                if time.monotonic() > deadline:
                    raise UpdateError("the download took too long")
    except (OSError, ValueError, urllib.error.URLError) as error:
        raise UpdateError(f"download failed ({type(error).__name__})") from error
    return bytes(data)


def latest(source: Source) -> tuple[str, str, int]:
    note = fetch(f"{source.base}/latest/download/latest.json", source, MAX_NOTE)
    try:
        found = json.loads(note)
        version, digest, size = str(found["version"]), str(found["sha256"]), int(found["size"])
    except (ValueError, KeyError, TypeError) as error:
        raise UpdateError("latest.json cannot be read") from error
    parse(version)
    if not 0 < size <= MAX_BUNDLE:
        raise UpdateError("the announced size is not believable")
    return version, digest, size


def download(source: Source, version: str, digest: str, size: int) -> bytes:
    # The asset of that very tag: "latest" may move between the two requests.
    data = fetch(f"{source.base}/download/v{version}/{ASSET}", source, size)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise UpdateError("the download does not match latest.json")
    return data


def extract(data: bytes, target: Path) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES:
                raise UpdateError("too many files in the bundle")
            total = 0
            for entry in entries:
                name = PurePosixPath(entry.filename)
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if (
                    name.is_absolute()
                    or ".." in name.parts
                    or "\\" in entry.filename
                    or ":" in entry.filename
                    or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                ):
                    raise UpdateError("the bundle holds a path that is not allowed")
                if entry.is_dir():
                    continue
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as content:
                    found = content.read(MAX_UNPACKED - total + 1)
                total += len(found)
                if total > MAX_UNPACKED:
                    raise UpdateError("the bundle unpacks too large")
                path.write_bytes(found)
    except (zipfile.BadZipFile, OSError) as error:
        raise UpdateError(f"the bundle cannot be unpacked ({type(error).__name__})") from error


def version_of(root: Path) -> str:
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    return str(tomllib.loads(text)["project"]["version"])


def python_of(root: Path) -> Path:
    inside = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    return root.joinpath(".venv", *inside)


def server_command(root: Path) -> list[str]:
    return [str(python_of(root)), "-I", "-m", "kamu_ilan_mcp.server"]


def sync(root: Path, uv: str) -> None:
    env = {
        k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
    }
    try:
        # Not editable: the folder is renamed once it is complete.
        done = subprocess.run(  # noqa: S603  (the uv that started us)
            [uv, "sync", "--frozen", "--no-dev", "--no-editable"],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_SYNC_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UpdateError(f"uv sync did not run ({type(error).__name__})") from error
    if done.returncode:
        raise UpdateError(f"uv sync failed: {done.stderr.decode(errors='replace')[-400:]}")


def self_test(root: Path, version: str) -> None:
    """The new version must start, name itself and list its tools, on an empty database."""
    hello = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "update-test", "version": "1"},
    }
    requests: list[dict[str, Any]] = [
        {"id": 1, "method": "initialize", "params": hello},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list", "params": {}},
    ]
    with tempfile.TemporaryDirectory() as data:
        try:
            process = subprocess.Popen(  # noqa: S603  (the version just installed)
                [*server_command(root), "--self-test"],
                env=os.environ | {"KAMU_ILAN_DATA_DIR": data},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            raise UpdateError("the new version does not start") from error
        with process:  # closes the pipes
            try:
                answers = _ask(process, requests)
            finally:
                process.kill()
    try:
        name = answers[1]["serverInfo"]["version"]
        tools = answers[2]["tools"]
    except (KeyError, TypeError) as error:
        raise UpdateError("the new version does not answer") from error
    if name != version or not tools:
        raise UpdateError(f"the new version calls itself {str(name)[:40]!r}")


def _ask(process: subprocess.Popen[bytes], requests: list[dict[str, Any]]) -> dict[int, Any]:
    assert process.stdin and process.stdout  # noqa: S101  (asked for above)
    timer = threading.Timer(_TEST_SECONDS, process.kill)
    timer.start()
    answers: dict[int, Any] = {}
    try:
        for request in requests:
            process.stdin.write((json.dumps({"jsonrpc": "2.0"} | request) + "\n").encode())
            process.stdin.flush()
            while "id" in request and request["id"] not in answers:
                if not (line := process.stdout.readline()):
                    return answers
                found = json.loads(line)
                if "result" in found:
                    answers[found["id"]] = found["result"]
    except (OSError, ValueError):
        pass
    finally:
        timer.cancel()
    return answers


# --- the folder of installed versions -----------------------------------------


def installed(app: Path) -> list[tuple[str, Path]]:
    """Ready versions that have not been marked bad, newest first."""
    found = []
    with suppress(OSError):
        for path in app.iterdir():
            if (
                _VERSION.fullmatch(path.name)
                and (path / "ready").exists()
                and not is_bad(app, path.name)
            ):
                found.append((path.name, path))
    return sorted(found, key=lambda f: parse(f[0]), reverse=True)


def is_bad(app: Path, version: str) -> bool:
    return (app / "bad" / version).exists()


def mark_bad(app: Path, version: str) -> None:
    (app / "bad").mkdir(parents=True, exist_ok=True)
    (app / "bad" / version).touch()


def in_use(root: Path) -> Path:
    """Say that this process runs that version; remove the file when it stops."""
    mark = root / "running" / str(os.getpid())
    mark.parent.mkdir(exist_ok=True)
    mark.touch()
    return mark


def _gone(pid: str) -> bool:
    """A process of this machine that no longer exists; never known on Windows."""
    if os.name != "posix":  # a signal 0 would interrupt the process there
        return False
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError):
        return True
    except OSError:
        return False
    return False


def _used(root: Path) -> bool:
    if os.name != "posix":
        return False  # there the rename below fails while a program inside runs
    for mark in root.glob("running/*"):
        if _gone(mark.name):
            mark.unlink(missing_ok=True)
            continue
        return True
    return False


def _remove(app: Path, path: Path) -> None:
    trash = app / f"tmp-trash-{os.getpid()}-{path.name}"
    with suppress(OSError):
        path.rename(trash)
        shutil.rmtree(trash, ignore_errors=True)


def clean_up(app: Path) -> None:
    """Old versions, half-made ones and leftovers; called under the lock."""
    for path in app.glob("tmp-*"):
        shutil.rmtree(path, ignore_errors=True)
    keep = {path for _, path in installed(app)[:_KEPT]}
    for path in list(app.iterdir()):
        if _VERSION.fullmatch(path.name) and path not in keep and not _used(path):
            _remove(app, path)


@contextmanager
def locked(app: Path, wait: float = 0) -> Iterator[bool]:
    """One updater at a time; a lock left by a killed one expires."""
    app.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = app / "update.lock"
    deadline = time.monotonic() + wait
    while not (mine := _take(lock)) and time.monotonic() < deadline:
        time.sleep(0.2)
    if not mine:
        yield False
        return
    try:
        yield True
    finally:
        lock.unlink(missing_ok=True)


def _take(lock: Path) -> bool:
    with suppress(OSError):
        old = time.time() - lock.stat().st_mtime > _STALE_SECONDS
        holder = lock.read_text()  # empty only while its owner is writing it
        if old or (holder and _gone(holder)):
            # Renaming first: of two processes that see it stale, one removes it.
            stale = lock.with_name(f"update.lock.{os.getpid()}")
            lock.rename(stale)
            stale.unlink()
    try:
        handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(handle, str(os.getpid()).encode())
        os.close(handle)
    except OSError:
        return False
    return True


def update(source: Source, app: Path, current: str, uv: str, wait: float = 0) -> str | None:
    """Install the latest release if it is newer than ``current`` and everything installed.

    ``wait``: how long to wait for another process that is updating.
    """
    with locked(app, wait) as mine:
        if not mine:
            return None
        clean_up(app)
        version, digest, size = latest(source)
        have = [current, *(v for v, _ in installed(app))]
        if parse(version) <= max(map(parse, have)) or is_bad(app, version):
            return None
        data = download(source, version, digest, size)
        work = Path(tempfile.mkdtemp(prefix="tmp-", dir=app))
        try:
            extract(data, work)
            try:
                named = version_of(work)
            except (OSError, ValueError, KeyError) as error:
                raise UpdateError("the bundle names no version") from error
            if named != version:
                raise UpdateError("the bundle holds another version")
            sync(work, uv)
            self_test(work, version)
            (work / "ready").touch()
            target = app / version
            if target.exists():  # an unfinished or damaged copy
                _remove(app, target)
            os.replace(work, target)
        except OSError as error:
            raise UpdateError(f"the files cannot be written ({type(error).__name__})") from error
        finally:
            shutil.rmtree(work, ignore_errors=True)
        clean_up(app)
    return version
