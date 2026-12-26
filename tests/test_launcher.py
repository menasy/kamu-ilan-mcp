"""The entry point of the bundle: which version runs, and what happens when it breaks."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

import run_server
import updater
from kamu_ilan_mcp import store as store_module
from kamu_ilan_mcp.models import Profile
from kamu_ilan_mcp.store import Store
from tests.test_updater import Releases, fake_uv, script

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the fake versions are shell scripts")

# What a version does is named by its first argument.
FAKE = """\
import json, os, sqlite3, sys, time
name, does = sys.argv[1], sys.argv[2]
db = os.path.join(os.environ["KAMU_ILAN_DATA_DIR"], "kamu.sqlite3")
def run(sql):
    connection = sqlite3.connect(db)
    with connection:
        connection.execute(sql)
    connection.close()
if does == "migrate-crash":
    run("PRAGMA user_version=99")
if does == "noise":
    print("a library printed this", flush=True)
for line in sys.stdin:
    message = json.loads(line)
    if does in ("crash", "migrate-crash"):
        sys.exit(1)
    if does == "hang":
        time.sleep(60)
    if "id" not in message:
        continue
    if does == "refuses-first" and message["id"] == 1:
        print(json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}}), flush=True)
        continue
    if does == "write":
        run("CREATE TABLE IF NOT EXISTS added (x)")
        run("INSERT INTO added VALUES (1)")
    result = {"serverInfo": {"name": name}, "pid": os.getpid()}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""

DRIVER = """\
import subprocess, sys
from pathlib import Path
sys.argv = ["x"]
here = Path(__file__).parent
import run_server, updater
run_server.ROOT = here / "bundle"
run_server.BUNDLED_COMMAND = [sys.executable, str(here / "fake.py"), "bundled", "ok"]
run_server.HANG_SECONDS = 1.0
def serve():
    raise SystemExit(subprocess.call(run_server.BUNDLED_COMMAND))
if not sys.argv_real:
    run_server.serve_bundled = serve
run_server.RESCUE_SECONDS = 15.0
source = updater.Source(sys.argv_source, scheme="http", hosts=("127.0.0.1",), timeout=1)
run_server.main(source=source, delay=0)
"""


class World:
    def __init__(self, root: Path) -> None:
        self.root, self.data = root, root / "data"
        self.app, self.db = self.data / "app", self.data / "kamu.sqlite3"
        self.data.mkdir()
        (root / "bundle").mkdir()
        (root / "bundle" / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
        (root / "fake.py").write_text(FAKE)
        self.source = "http://127.0.0.1:9"  # nothing listens there
        self.real = False  # True: the bundled version is the real server
        self.env = os.environ | {"KAMU_ILAN_DATA_DIR": str(self.data), "UV": fake_uv(root / "uv")}

    def install(
        self, version: str, does: str = "ok", served: bool = False, schema: int = 99
    ) -> Path:
        folder = self.app / version
        code = folder / "src" / "kamu_ilan_mcp" / "store.py"
        code.parent.mkdir(parents=True)
        code.write_text(f"SCHEMA_VERSION = {schema}\n")
        script(
            folder / ".venv" / "bin" / "python",
            f'exec "{sys.executable}" "{self.root}/fake.py" {version} {does}',
        )
        (folder / "ready").touch()
        if served:
            (folder / "served").touch()
        return folder

    def start(self) -> subprocess.Popen[str]:
        driver = self.root / "driver.py"
        code = DRIVER.replace("sys.argv_source", repr(self.source))
        driver.write_text(code.replace("sys.argv_real", repr(self.real)))
        return subprocess.Popen(  # noqa: S603
            [sys.executable, str(driver)],
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def talk(self, requests: int = 1) -> tuple[list[dict], str, int]:
        """Send initialize and more, wait for the answers, then close as a client does."""
        process = self.start()
        answers = []
        with process:
            for number in range(1, requests + 1):
                message = {"jsonrpc": "2.0", "id": number, "method": "initialize"}
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()
                answers.append(json.loads(process.stdout.readline()))
            process.stdin.close()
            rest, errors = process.stdout.read(), process.stderr.read()
            assert rest == ""
        return answers, errors, process.returncode

    def who(self) -> str:
        answers, _, code = self.talk()
        assert code == 0
        return answers[0]["result"]["serverInfo"]["name"]

    def profile_saved(self) -> None:
        store = Store(self.db)
        store.save_profile(Profile(residence_province="Konya"))
        store.close()

    def schema(self) -> int:
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0]

    def province(self) -> str | None:
        store = Store(self.db)
        found = store.get_profile().residence_province
        store.close()
        return found


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


def test_without_an_update_the_bundled_version_runs(world):
    assert world.who() == "bundled"


def test_the_newest_ready_version_runs(world):
    world.install("0.2.0")
    world.install("0.10.0")
    assert world.who() == "0.10.0"


def test_a_version_not_ready_or_not_newer_is_not_run(world):
    (world.install("0.3.0") / "ready").unlink()
    world.install("0.0.9")
    assert world.who() == "bundled"


def test_a_version_that_answered_is_remembered_and_keeps_what_it_saved(world):
    world.profile_saved()
    folder = world.install("0.2.0", "write")
    answers, _, _ = world.talk(requests=2)
    assert [a["id"] for a in answers] == [1, 2]
    assert (folder / "served").exists()
    assert not list((world.app / "backup").glob("*"))
    assert world.province() == "Konya"
    with closing(sqlite3.connect(world.db)) as db:
        assert db.execute("SELECT count(*) FROM added").fetchone()[0] == 2


@pytest.mark.parametrize("does", ["crash", "hang"])
def test_a_broken_version_is_marked_bad_and_the_same_session_goes_on(world, does):
    world.install("0.2.0", does)
    answers, errors, code = world.talk()
    assert answers[0]["result"]["serverInfo"]["name"] == "bundled" and code == 0
    assert updater.is_bad(world.app, "0.2.0")
    assert "0.2.0" in errors
    assert world.who() == "bundled"


def test_a_version_that_refused_a_request_is_alive_and_left_running(world):
    folder = world.install("0.2.0", "refuses-first")
    process = world.start()
    with process:
        process.stdin.write('{"jsonrpc":"2.0","id":1,"method":"server/discover"}\n')
        process.stdin.flush()
        assert "error" in json.loads(process.stdout.readline())
        time.sleep(1.5)  # longer than the silence that counts as hung
        process.stdin.write('{"jsonrpc":"2.0","id":2,"method":"initialize"}\n')
        process.stdin.flush()
        answer = json.loads(process.stdout.readline())
        process.stdin.close()
    assert answer["result"]["serverInfo"]["name"] == "0.2.0"
    assert (folder / "served").exists()


def test_a_broken_version_falls_back_to_the_previous_update(world):
    world.install("0.2.0", served=True)
    world.install("0.3.0", "crash")
    assert world.who() == "0.2.0"


def test_a_crash_after_a_migration_brings_the_database_back(world):
    world.profile_saved()
    before = world.schema()
    world.install("0.2.0", "migrate-crash")
    assert world.who() == "bundled"
    assert world.schema() == before
    assert world.province() == "Konya"
    assert (world.app / "backup" / "failed-0.2.0.sqlite3").exists()


def test_a_migration_cut_short_keeps_the_first_backup(world):
    world.profile_saved()
    before = world.schema()
    run_server.backup(world.db, world.app, "0.2.0")
    with closing(sqlite3.connect(world.db)) as db:
        db.execute("PRAGMA user_version=99")
    run_server.backup(world.db, world.app, "0.2.0")
    run_server.restore(world.db, world.app, "0.2.0", understands=99)
    assert world.schema() == before


def test_leaving_before_the_answer_does_not_condemn_a_version(world):
    world.install("0.2.0", "hang")
    process = world.start()
    with process:
        process.stdin.close()
        time.sleep(0.5)
        process.terminate()
    assert not updater.is_bad(world.app, "0.2.0")


def test_only_protocol_reaches_stdout(world):
    world.install("0.2.0", "noise")
    assert world.who() == "0.2.0"


def test_the_version_ends_with_a_killed_launcher(world):
    world.install("0.2.0", served=True)
    process = world.start()
    with process:
        process.stdin.write('{"jsonrpc":"2.0","id":1,"method":"initialize"}\n')
        process.stdin.flush()
        pid = json.loads(process.stdout.readline())["result"]["pid"]
        process.send_signal(signal.SIGKILL)
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail("the version is still running")


def test_two_launchers_at_once_both_serve(world):
    world.profile_saved()
    world.install("0.2.0", "ok")
    first, second = world.start(), world.start()
    for process in (first, second):
        with process:
            process.stdin.write('{"jsonrpc":"2.0","id":1,"method":"initialize"}\n')
            process.stdin.flush()
            assert json.loads(process.stdout.readline())["result"]["serverInfo"]["name"] == "0.2.0"
            process.stdin.close()
    assert world.province() == "Konya"


@pytest.fixture
def releases(world):
    found = Releases(world.root / "web")
    found.folder.mkdir()
    world.source = found.source.base
    yield found
    found.server.shutdown()
    found.server.server_close()


def waits_for_the_update(world: World, version: str) -> bool:
    process = world.start()
    with process:
        for _ in range(100):
            if (world.app / version / "ready").exists():
                break
            time.sleep(0.05)
        process.stdin.close()
        assert process.stdout.read() == ""
    return (world.app / version / "ready").exists()


def test_a_new_release_is_fetched_behind_the_running_version(world, releases):
    releases.publish("0.2.0")
    assert waits_for_the_update(world, "0.2.0")


@pytest.mark.parametrize("value", ["false", "False", "0"])
def test_updating_can_be_switched_off(world, releases, value):
    releases.publish("0.2.0")
    world.env["KAMU_ILAN_AUTO_UPDATE"] = value
    assert not waits_for_the_update(world, "0.2.0")
    world.install("0.3.0")
    assert world.who() == "0.3.0"  # what is installed still runs


@pytest.mark.parametrize("value", [None, "", "true", "${user_config.auto_update}"])
def test_anything_but_a_no_leaves_updating_on(value):
    environment = {} if value is None else {"KAMU_ILAN_AUTO_UPDATE": value}
    assert run_server.wants_updates(environment)


def test_without_uv_nothing_is_fetched(world, releases):
    releases.publish("0.2.0")
    del world.env["UV"]
    world.env["PATH"] = str(world.root / "empty")
    assert not waits_for_the_update(world, "0.2.0")


def test_deleting_my_data_removes_the_copies_and_keeps_the_program(world):
    world.profile_saved()
    folder = world.install("0.2.0")
    run_server.backup(world.db, world.app, "0.2.0")
    store = Store(world.db)
    store.delete_user_data()
    store.close()
    assert folder.exists() and not (world.app / "backup").exists()


def newer_database(world: World, version: int = 99) -> None:
    """As the other install path leaves it after updating first."""
    with closing(sqlite3.connect(world.db)) as db:
        db.execute(f"PRAGMA user_version={version}")


@pytest.mark.parametrize("understands, written", [(5, False), (99, True)])
def test_what_another_installation_wrote_is_never_restored_over(world, understands, written):
    world.profile_saved()
    run_server.backup(world.db, world.app, "0.2.0")
    if written:  # same schema, but something was saved after the copy
        store = Store(world.db)
        store.save_profile(Profile(residence_province="Ankara"))
        store.close()
    else:
        with closing(sqlite3.connect(world.db)) as db, db:
            db.execute("UPDATE profile SET data = replace(data, 'Konya', 'Ankara')")
    newer_database(world)
    run_server.restore(world.db, world.app, "0.2.0", understands=understands)
    assert world.schema() == 99
    with closing(sqlite3.connect(world.db)) as db:
        assert "Ankara" in db.execute("SELECT data FROM profile").fetchone()[0]


def test_a_version_refusing_a_newer_database_is_not_condemned(world):
    world.profile_saved()
    run_server.backup(world.db, world.app, "0.2.0")  # left by a start that was cut short
    newer_database(world)
    world.install("0.2.0", "crash", schema=5)
    world.talk()
    assert not updater.is_bad(world.app, "0.2.0")
    assert world.schema() == 99


def test_a_start_that_cannot_serve_updates_itself_and_serves(world, releases):
    world.real = True
    world.profile_saved()
    newer_database(world)
    releases.publish("0.2.0")
    started = time.monotonic()
    answers, errors, code = world.talk()
    assert answers[0]["result"]["serverInfo"]["version"] == "0.2.0" and code == 0
    assert time.monotonic() - started < 20
    assert "daha yeni bir sürüm" in errors and "taşıyın" not in errors
    assert world.schema() == 99


def test_broken_updates_and_bundle_are_replaced_in_the_same_session(world, releases):
    world.env["KAMU_ILAN_DATA_DIR"] = str(world.data)
    world.install("0.2.0", "crash", served=True)
    broken = 'name == "bundled" or does in ("crash"'
    (world.root / "fake.py").write_text(FAKE.replace('does in ("crash"', broken))
    releases.publish("0.3.0")
    answers, _, code = world.talk()
    assert answers[0]["result"]["serverInfo"]["version"] == "0.3.0" and code == 0


def test_a_running_update_is_waited_for_not_doubled(world, releases):
    world.real = True
    world.profile_saved()
    newer_database(world)
    releases.publish("0.2.0")
    lock = world.app / "update.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(str(os.getpid()))  # another window is updating
    process = world.start()
    with process:
        process.stdin.write('{"jsonrpc":"2.0","id":1,"method":"initialize"}\n')
        process.stdin.flush()
        time.sleep(1.5)
        assert process.poll() is None and not (world.app / "0.2.0").exists()
        lock.unlink()
        answer = json.loads(process.stdout.readline())
        process.stdin.close()
    assert answer["result"]["serverInfo"]["version"] == "0.2.0"


def test_a_client_that_left_still_gets_the_update_next_time(world, releases):
    world.real = True
    world.profile_saved()
    newer_database(world)
    releases.publish("0.2.0")
    process = world.start()
    with process:
        process.stdin.close()
        process.wait(timeout=30)
    assert (world.app / "0.2.0" / "ready").exists()


@pytest.mark.parametrize("why", ["off", "no uv"])
def test_nothing_is_fetched_for_a_broken_start_when_it_may_not(world, releases, why):
    world.real = True
    world.profile_saved()
    newer_database(world)
    releases.publish("0.2.0")
    if why == "off":
        world.env["KAMU_ILAN_AUTO_UPDATE"] = "false"
    else:
        del world.env["UV"]
        world.env["PATH"] = str(world.root / "empty")
    process = world.start()
    with process:
        assert process.wait(timeout=30) == 1
        process.stdin.close()
    assert not (world.app / "0.2.0").exists()


def test_the_launcher_compares_every_table_of_the_user():
    assert run_server.USER_TABLES == store_module._USER_TABLES
