"""Downloading and installing a newer version. Local server, temporary folders only."""

import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import updater

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the fake uv is a shell script")

# A server that answers initialize and tools/list; its version is in a file beside it.
FAKE_SERVER = """\
import json, sys
from pathlib import Path
version = Path(__file__).with_name("version.txt").read_text()
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    result = {"serverInfo": {"name": "k", "version": version}, "tools": [{"name": "a"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
"""


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def fake_uv(path: Path, fail: bool = False) -> str:
    """`uv sync` that writes a python which runs the fake server of the synced folder."""
    body = (
        "exit 1"
        if fail
        else (
            "mkdir -p .venv/bin\n"
            "printf '#!/bin/sh\\nexec %s \"%s/src/fake.py\"\\n' "
            f'"{sys.executable}" \'$(dirname "$0")/../..\' > .venv/bin/python\n'
            "chmod 755 .venv/bin/python"
        )
    )
    return str(script(path, body))


def bundle(version: str, extra: dict[str, bytes] | None = None, says: str = "") -> bytes:
    files = {
        "pyproject.toml": f'[project]\nname = "kamu-ilan-mcp"\nversion = "{version}"\n'.encode(),
        "uv.lock": b"",
        "src/fake.py": FAKE_SERVER.encode(),
        "src/version.txt": (says or version).encode(),
        **(extra or {}),
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


class Releases:
    """A folder served like GitHub's release downloads."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        handler = partial(SimpleHTTPRequestHandler, directory=str(folder))
        handler.log_message = lambda *a: None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.source = updater.Source(base, scheme="http", hosts=("127.0.0.1",), timeout=2)

    def publish(self, tag: str, data: bytes | None = None, **claims: object) -> None:
        data = bundle(tag) if data is None else data
        asset = self.folder / "download" / f"v{tag}" / "kamu-ilan-mcp.mcpb"
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(data)
        latest = {"version": tag, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        note = self.folder / "latest" / "download" / "latest.json"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps(latest | claims))


@pytest.fixture
def releases(tmp_path):
    found = Releases(tmp_path / "web")
    found.folder.mkdir()
    yield found
    found.server.shutdown()
    found.server.server_close()


@pytest.fixture
def app(tmp_path) -> Path:
    return tmp_path / "data" / "app"


@pytest.fixture
def uv(tmp_path) -> str:
    return fake_uv(tmp_path / "bin" / "uv")


def update(releases, app, uv, current="0.1.0") -> str | None:
    return updater.update(releases.source, app, current, uv)


def names(app: Path) -> list[str]:
    return sorted(p.name for p in app.iterdir()) if app.exists() else []


def test_a_newer_release_is_installed_and_marked_ready(releases, app, uv):
    releases.publish("0.2.0")
    assert update(releases, app, uv) == "0.2.0"
    assert (app / "0.2.0" / "ready").exists()
    assert names(app) == ["0.2.0"]
    assert [v for v, _ in updater.installed(app)] == ["0.2.0"]


@pytest.mark.parametrize("version", ["0.1.0", "0.0.9"])
def test_an_equal_or_older_release_is_left_alone(releases, app, uv, version):
    releases.publish(version)
    assert update(releases, app, uv) is None
    assert updater.installed(app) == []


def test_versions_are_compared_as_numbers(releases, app, uv):
    releases.publish("0.10.0")
    assert update(releases, app, uv, current="0.9.0") == "0.10.0"


@pytest.mark.parametrize(
    "claims",
    [
        {"sha256": "0" * 64},
        {"size": 1},
        {"size": 10**9},
        {"version": "../9"},
        {"version": "9.9"},
    ],
    ids=["hash", "size", "oversize", "path", "shape"],
)
def test_a_download_that_does_not_match_installs_nothing(releases, app, uv, claims):
    releases.publish("0.2.0", **claims)
    with pytest.raises(updater.UpdateError):
        update(releases, app, uv)
    assert updater.installed(app) == []
    assert not [n for n in names(app) if n != "bad"]


def test_no_network_and_a_hanging_server_give_up(app, uv, tmp_path):
    import socket

    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen()
    port = silent.getsockname()[1]
    hanging = updater.Source(
        f"http://127.0.0.1:{port}", scheme="http", hosts=("127.0.0.1",), timeout=0.5
    )
    started = time.monotonic()
    with pytest.raises(updater.UpdateError):
        updater.update(hanging, app, "0.1.0", uv)
    silent.close()
    with pytest.raises(updater.UpdateError):
        updater.update(hanging, app, "0.1.0", uv)
    assert time.monotonic() - started < 5


def test_only_https_and_github_are_followed():
    github = updater.GITHUB
    assert github.allows("https://github.com/menasy/kamu-ilan-mcp/releases/latest")
    assert github.allows("https://release-assets.githubusercontent.com/x")
    assert not github.allows("http://github.com/x")
    assert not github.allows("https://github.com.example.com/x")
    assert not github.allows("https://example.com/x")


@pytest.mark.parametrize("name", ["../out.py", "/tmp/out.py", "src/../../out.py", "a\\..\\b"])  # noqa: S108
def test_a_path_that_leaves_the_folder_is_refused(releases, app, uv, name):
    releases.publish("0.2.0", bundle("0.2.0", {name: b"x"}))
    with pytest.raises(updater.UpdateError):
        update(releases, app, uv)
    assert updater.installed(app) == []
    assert not (app.parent / "out.py").exists()


def test_a_link_in_the_bundle_is_refused(releases, app, uv):
    out = io.BytesIO(bundle("0.2.0"))
    with zipfile.ZipFile(out, "a") as archive:
        link = zipfile.ZipInfo("src/link")
        link.create_system, link.external_attr = 3, 0o120777 << 16
        archive.writestr(link, "/etc/passwd")
    releases.publish("0.2.0", out.getvalue())
    with pytest.raises(updater.UpdateError):
        update(releases, app, uv)


def test_a_bundle_that_unpacks_too_large_is_refused(releases, app, uv, monkeypatch):
    monkeypatch.setattr(updater, "MAX_UNPACKED", 1000)
    releases.publish("0.2.0", bundle("0.2.0", {"src/big": b"0" * 5000}))
    with pytest.raises(updater.UpdateError):
        update(releases, app, uv)


def test_a_failed_dependency_install_keeps_the_current_version(releases, app, tmp_path):
    releases.publish("0.2.0")
    with pytest.raises(updater.UpdateError):
        update(releases, app, fake_uv(tmp_path / "bad" / "uv", fail=True))
    assert names(app) == []


def test_a_version_that_fails_its_own_test_is_not_marked_ready(releases, app, uv):
    releases.publish("0.2.0", bundle("0.2.0", says="0.1.0"))
    with pytest.raises(updater.UpdateError):
        update(releases, app, uv)
    assert names(app) == []


def test_a_version_marked_bad_is_not_fetched_again(releases, app, uv):
    updater.mark_bad(app, "0.2.0")
    releases.publish("0.2.0")
    assert update(releases, app, uv) is None


def test_only_the_newest_two_and_those_in_use_are_kept(releases, app, uv):
    for version in ("0.2.0", "0.3.0"):
        releases.publish(version)
        update(releases, app, uv)
    updater.in_use(app / "0.2.0")
    for version in ("0.4.0", "0.5.0"):
        releases.publish(version)
        update(releases, app, uv)
    assert names(app) == ["0.2.0", "0.4.0", "0.5.0"]


def test_two_updaters_at_once_install_one_whole_copy(releases, app, uv):
    releases.publish("0.2.0")
    found: list[str | None] = []
    threads = [
        threading.Thread(target=lambda: found.append(update(releases, app, uv))) for _ in "ab"
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(found, key=str) == ["0.2.0", None]
    assert names(app) == ["0.2.0"]


def test_a_lock_left_behind_expires(releases, app, uv):
    releases.publish("0.2.0")
    app.mkdir(parents=True)
    lock = app / "update.lock"
    lock.write_text(str(os.getpid()))  # its owner lives
    assert update(releases, app, uv) is None
    os.utime(lock, (0, 0))
    assert update(releases, app, uv) == "0.2.0"


def test_a_lock_of_a_process_that_is_gone_does_not_block(releases, app, uv):
    releases.publish("0.2.0")
    app.mkdir(parents=True)
    gone = subprocess.Popen(["/bin/true"])  # noqa: S603
    gone.wait()
    (app / "update.lock").write_text(str(gone.pid))
    assert update(releases, app, uv) == "0.2.0"
