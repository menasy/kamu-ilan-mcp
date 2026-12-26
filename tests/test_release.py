"""The release script, against a throwaway repository, a bare origin and a fake gh."""

import importlib.util
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("release", ROOT / "scripts/release.py")
assert _spec and _spec.loader
release = importlib.util.module_from_spec(_spec)
sys.modules["release"] = release
_spec.loader.exec_module(release)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the fake gh is a script")

FAKE_GH = """\
#!{python}
import json, os, shutil, sys
from pathlib import Path
store = Path({store!r})
args = sys.argv[1:]
with (store / "log").open("a") as log:
    log.write(" ".join(args) + "\\n")
if args[:2] == ["release", "create"]:
    for name in args[3:]:
        if Path(name).is_file() and not name.endswith(".md"):
            shutil.copy(name, store)
elif args[:2] == ["release", "download"]:
    target = Path(args[args.index("--dir") + 1])
    for name in ("kamu-ilan-mcp.mcpb", "latest.json"):
        shutil.copy(store / name, target)
    if (store / "corrupt").exists():
        (target / "kamu-ilan-mcp.mcpb").write_bytes(b"other bytes")
elif args[:2] == ["repo", "view"]:
    print("PRIVATE")
"""


def git(root: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
    done = subprocess.run(command, cwd=root, check=True, capture_output=True, text=True)  # noqa: S603
    return done.stdout


class Repo:
    def __init__(self, tmp: Path, monkeypatch) -> None:
        self.root, self.origin, self.store = tmp / "work", tmp / "origin.git", tmp / "gh"
        for folder in (self.root, self.store, tmp / "bin"):
            folder.mkdir()
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(self.root, "init", "-q", "-b", "main")
        (self.root / "pyproject.toml").write_text('[project]\nname = "k"\nversion = "0.1.0"\n')
        (self.root / "uv.lock").write_text("lock 0.1.0\n")
        (self.root / ".gitignore").write_text("/dist/\n/notes.md\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "start")
        git(self.root, "remote", "add", "origin", str(self.origin))
        git(self.root, "push", "-q", "origin", "main")
        (self.root / "notes.md").write_text("what changed\n")
        gh = tmp / "bin" / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable, store=str(self.store)))
        gh.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}")
        for key in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{key}_NAME", "t")
            monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.com")
        self.failing: list[str] = []

    def tools(self) -> "release.Tools":
        def assets(root: Path, version: str) -> list[Path]:
            out = root / "dist" / "release"
            out.mkdir(parents=True, exist_ok=True)
            (out / "kamu-ilan-mcp.mcpb").write_bytes(f"bundle {version}".encode())
            (out / "latest.json").write_text(json.dumps({"version": version}))
            return [out / "kamu-ilan-mcp.mcpb", out / "latest.json"]

        def lock(root: Path) -> None:
            version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
            (root / "uv.lock").write_text(f"lock {version}\n")

        return release.Tools(lock=lock, checks=lambda root: self.failing, assets=assets)

    def run(self, *args: str) -> int:
        return release.main(list(args), root=self.root, tools=self.tools())

    def remote(self, ref: str) -> str:
        found = git(self.root, "ls-remote", "origin", ref).split()
        return found[0] if found else ""

    def gh_log(self) -> str:
        log = self.store / "log"
        return log.read_text() if log.exists() else ""

    def untouched(self) -> None:
        assert git(self.root, "status", "--porcelain") == ""
        assert git(self.root, "tag", "-l") == ""
        assert 'version = "0.1.0"' in (self.root / "pyproject.toml").read_text()
        assert self.remote("refs/heads/stable") == "" == self.remote("refs/tags/v0.1.1")
        assert "release create" not in self.gh_log()


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    return Repo(tmp_path, monkeypatch)


def publish(repo: Repo) -> int:
    return repo.run("patch", "--publish", "--notes", str(repo.root / "notes.md"))


def test_a_dry_run_is_the_default_and_leaves_nothing_behind(repo, capsys):
    assert repo.run("patch") == 0
    repo.untouched()
    assert "v0.1.1" in capsys.readouterr().out
    assert (repo.root / "dist" / "release" / "latest.json").exists()


@pytest.mark.parametrize("part, version", [("minor", "0.2.0"), ("major", "1.0.0")])
def test_the_parts_of_the_version(part, version):
    assert release.bumped("0.1.5", part) == version


def test_publishing_releases_and_only_then_moves_stable(repo):
    assert publish(repo) == 0
    head = git(repo.root, "rev-parse", "HEAD").strip()
    assert git(repo.root, "log", "-1", "--format=%B").strip() == "release: v0.1.1"
    assert repo.remote("refs/heads/main") == repo.remote("refs/heads/stable") == head
    assert git(repo.root, "rev-parse", "v0.1.1^{commit}").strip() == head
    assert repo.remote("refs/tags/v0.1.1")
    calls = [" ".join(line.split()[:2]) for line in repo.gh_log().splitlines()]
    order = [c for c in calls if c.startswith("release")]
    assert order == ["release create", "release download", "release edit"]
    assert "--draft" in repo.gh_log() and "--draft=false" in repo.gh_log()


def test_publishing_needs_release_notes(repo):
    assert repo.run("patch", "--publish") != 0
    repo.untouched()


def test_a_failing_check_stops_before_anything_changes(repo, capsys):
    repo.failing = ["pytest"]
    assert publish(repo) != 0
    repo.untouched()
    assert "pytest" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["branch", "dirty", "behind", "tag", "stable"])
def test_a_repository_that_is_not_ready_is_refused(repo, state, capsys):
    if state == "branch":
        git(repo.root, "switch", "-qc", "other")
    elif state == "dirty":
        (repo.root / "new.txt").write_text("x")
    elif state == "behind":
        git(repo.root, "commit", "-qm", "local", "--allow-empty")
    elif state == "tag":
        git(repo.root, "tag", "v0.1.1")
        git(repo.root, "push", "-q", "origin", "v0.1.1")
        git(repo.root, "tag", "-d", "v0.1.1")
    else:  # stable holds a commit main does not have
        git(repo.root, "switch", "-qc", "elsewhere")
        git(repo.root, "commit", "-qm", "only on stable", "--allow-empty")
        git(repo.root, "push", "-q", "origin", "elsewhere:stable")
        git(repo.root, "switch", "-q", "main")
    head = git(repo.root, "rev-parse", "HEAD")
    assert publish(repo) != 0
    assert git(repo.root, "rev-parse", "HEAD") == head
    assert "release create" not in repo.gh_log()
    assert "Yayınlanmadı" in capsys.readouterr().out


def test_an_upload_that_differs_stops_and_says_how_to_go_on(repo, capsys):
    (repo.store / "corrupt").touch()
    assert publish(repo) != 0
    out = capsys.readouterr().out
    assert "release edit" not in repo.gh_log()
    assert repo.remote("refs/heads/stable") == ""
    assert "Yapılan" in out and "git push origin v0.1.1^{commit}:refs/heads/stable" in out


@pytest.mark.parametrize(
    "output, bad",
    [
        ("yanlış Uygun       : 0 (hedef 0)\nyanlış Uygun değil : 0\n", False),
        ("yanlış Uygun       : 1 (hedef 0)\nyanlış Uygun değil : 0\n", True),
        ("yanlış Uygun       : 0 (hedef 0)\nyanlış Uygun değil : 2\n", True),
        ("ÖLÇÜM YAPILMADI\n", True),
    ],
)
def test_the_accuracy_output_is_read_not_trusted_by_exit_code(output, bad):
    assert release.false_results(output) is bad
