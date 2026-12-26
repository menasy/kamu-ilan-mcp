"""Makes a release: `uv run python scripts/release.py <patch|minor|major>`.

A dry run unless --publish is given: it checks, builds and tries the bundle, then puts
the version back. Publishing needs --notes FILE. Nothing is ever force-pushed, and
`stable` (what `uvx --from git+...@stable` installs) moves only after the release is out.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_VERSION_LINE = re.compile(r'^version = "(\d+\.\d+\.\d+)"$', re.M)
_FALSE_RESULT = re.compile(r"^yanlış Uygun(?: değil)?\s*:\s*(\d+)", re.M)


class ReleaseError(Exception):
    pass


def run(root: Path, *command: str) -> str:
    done = subprocess.run(command, cwd=root, capture_output=True, text=True)  # noqa: S603
    if done.returncode:
        said = (done.stderr or done.stdout).strip()[-600:]
        raise ReleaseError(f"`{' '.join(command)}` başarısız: {said}")
    return done.stdout.strip()


def bumped(version: str, part: str) -> str:
    major, minor, patch = map(int, version.split("."))
    return {
        "major": f"{major + 1}.0.0",
        "minor": f"{major}.{minor + 1}.0",
        "patch": f"{major}.{minor}.{patch + 1}",
    }[part]


def false_results(output: str) -> bool:
    """The evaluation exits with 0 either way, so its counts are read."""
    counts = _FALSE_RESULT.findall(output)
    return not counts or any(int(c) for c in counts)


# --- what takes long, replaceable in tests ------------------------------------


def lock(root: Path) -> None:
    run(root, "uv", "lock")
    run(root, "uv", "sync", "--frozen")  # the installed version number follows


def checks(root: Path) -> list[str]:
    """The names of the checks that failed; all run at once."""
    python = ["uv", "run", "--no-sync"]
    wanted = {
        "pytest": [*python, "pytest", "-q"],
        "ruff check": [*python, "ruff", "check", "."],
        "ruff format": [*python, "ruff", "format", "--check", "."],
        "mypy": [*python, "mypy", "src", "scripts"],
        "doğruluk ölçümü": [*python, "python", "evals/run_accuracy.py"],
    }
    started = {}
    for name, command in wanted.items():
        output = tempfile.TemporaryFile("w+", encoding="utf-8")  # noqa: SIM115  (no pipe to fill)
        process = subprocess.Popen(  # noqa: S603
            command, cwd=root, stdout=output, stderr=subprocess.STDOUT
        )
        started[name] = (process, output)
    failed = []
    for name, (process, output) in started.items():
        code = process.wait()
        output.seek(0)
        text = output.read()
        output.close()
        if code or (name == "doğruluk ölçümü" and false_results(text)):
            failed.append(name)
            print(f"--- {name} ---\n{text[-2000:]}")
        else:
            print(f"{name}: geçti")
    return failed


def assets(root: Path, version: str) -> list[Path]:
    """The bundle and latest.json, after the bundle has started the way an update does."""
    sys.path[:0] = [str(root / "src"), str(root / "scripts")]
    import build_bundle  # noqa: I001  (found through the path above)
    import updater

    out = root / "dist" / "release"
    shutil.rmtree(out, ignore_errors=True)
    built = build_bundle.build(out)
    bundle = built.rename(out / updater.ASSET)
    data = bundle.read_bytes()
    uv = shutil.which("uv")
    if not uv:
        raise ReleaseError("uv bulunamadı.")
    with tempfile.TemporaryDirectory() as work:
        updater.extract(data, Path(work))
        updater.sync(Path(work), uv)
        updater.self_test(Path(work), version)
    note = {"version": version, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    latest = out / "latest.json"
    latest.write_text(json.dumps(note) + "\n", encoding="utf-8")
    return [bundle, latest]


@dataclass
class Tools:
    lock: Callable[[Path], None] = lock
    checks: Callable[[Path], list[str]] = checks
    assets: Callable[[Path, str], list[Path]] = assets


# --- the release --------------------------------------------------------------


def refuse_unless_ready(root: Path, tag: str) -> None:
    if run(root, "git", "rev-parse", "--abbrev-ref", "HEAD") != "main":
        raise ReleaseError("`main` dalında değilsiniz.")
    if run(root, "git", "status", "--porcelain"):
        raise ReleaseError("Commit edilmemiş değişiklik var.")
    run(root, "git", "fetch", "--quiet", "origin")
    if run(root, "git", "rev-parse", "HEAD") != run(root, "git", "rev-parse", "origin/main"):
        raise ReleaseError("`main`, `origin/main` ile aynı değil.")
    remote_tag = run(root, "git", "ls-remote", "origin", f"refs/tags/{tag}")
    if remote_tag or run(root, "git", "tag", "-l", tag):
        raise ReleaseError(f"{tag} etiketi zaten var.")
    if run(root, "git", "ls-remote", "origin", "refs/heads/stable"):
        try:
            run(root, "git", "merge-base", "--is-ancestor", "origin/stable", "HEAD")
        except ReleaseError:
            raise ReleaseError("`stable` dalında `main`de olmayan commit var.") from None


def verify_upload(root: Path, tag: str, files: list[Path]) -> None:
    with tempfile.TemporaryDirectory() as folder:
        run(root, "gh", "release", "download", tag, "--dir", folder)
        for path in files:
            found = Path(folder) / path.name
            if not found.exists() or found.read_bytes() != path.read_bytes():
                raise ReleaseError(f"Yüklenen {path.name} dosyası yerel dosyayla aynı değil.")


def publish(root: Path, tag: str, files: list[Path], notes: Path) -> None:
    """Each step with the command that does it, so a stop half way can be finished by hand."""
    names = [str(f) for f in files]
    create = ["gh", "release", "create", tag, *names, "--draft", "--verify-tag"]
    create += ["--title", tag, "--notes-file", str(notes)]
    commands: list[list[str]] = [
        ["git", "add", "pyproject.toml", "uv.lock"],
        ["git", "commit", "-m", f"release: {tag}"],
        ["git", "tag", tag],
        ["git", "push", "--atomic", "origin", "main", f"refs/tags/{tag}"],
        create,
        ["gh", "release", "download", tag, "--dir", "<boş klasör>"],
        ["gh", "release", "edit", tag, "--draft=false", "--latest"],
        ["git", "push", "origin", f"{tag}^{{commit}}:refs/heads/stable"],
    ]
    for number, command in enumerate(commands):
        try:
            if command[:3] == ["gh", "release", "download"]:
                verify_upload(root, tag, files)
            else:
                run(root, *command)
        except ReleaseError as error:
            done = "\n".join(f"  {' '.join(c)}" for c in commands[:number]) or "  (hiçbiri)"
            left = "\n".join(f"  {' '.join(c)}" for c in commands[number:])
            raise ReleaseError(
                f"{error}\nYapılan adımlar:\n{done}\nSorunu giderip kalanları sırayla "
                f"çalıştırın (indirme adımında dosyaları dist/release ile karşılaştırın):\n{left}"
            ) from None


def release(root: Path, part: str, notes: Path | None, tools: Tools) -> None:
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    found = _VERSION_LINE.search(text)
    if not found:
        raise ReleaseError("pyproject.toml içinde sürüm satırı yok.")
    version = bumped(found[1], part)
    tag = f"v{version}"
    refuse_unless_ready(root, tag)
    if notes and shutil.which("gh"):
        seen = run(root, "gh", "repo", "view", "--json", "visibility", "--jq", ".visibility")
        if seen.upper() != "PUBLIC":
            print("UYARI: depo herkese açık değil; kurulu eklentiler bu sürümü indiremez.")
    committed = False
    try:
        bumped_text = text[: found.start(1)] + version + text[found.end(1) :]
        (root / "pyproject.toml").write_text(bumped_text, encoding="utf-8")
        tools.lock(root)
        if failed := tools.checks(root):
            raise ReleaseError(f"Kontroller geçmedi: {', '.join(failed)}")
        files = tools.assets(root, version)
        if notes is None:
            print(f"Deneme tamam: {tag} hazır ({files[0].parent}). Hiçbir şey yayınlanmadı.")
            return
        head = run(root, "git", "rev-parse", "HEAD")
        try:
            publish(root, tag, files, notes)
        finally:
            committed = run(root, "git", "rev-parse", "HEAD") != head
        print(f"{tag} yayınlandı; `stable` bu sürüme ilerledi.")
    finally:
        if not committed:  # a dry run or a stop before the commit: the version goes back
            run(root, "git", "reset", "--quiet", "--", "pyproject.toml", "uv.lock")
            run(root, "git", "checkout", "--quiet", "--", "pyproject.toml", "uv.lock")
            tools.lock(root)


def main(argv: list[str] | None = None, root: Path = ROOT, tools: Tools | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sürüm çıkarır; --publish olmadan yalnız dener.")
    parser.add_argument("part", choices=("patch", "minor", "major"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="varsayılan")
    mode.add_argument("--publish", action="store_true")
    parser.add_argument("--notes", type=Path, help="sürüm notu dosyası")
    given = parser.parse_args(argv)
    try:
        if given.publish and not (given.notes and given.notes.is_file()):
            raise ReleaseError("Yayınlamak için --notes ile sürüm notu dosyası verin.")
        notes = given.notes.resolve() if given.publish else None
        release(root, given.part, notes, tools or Tools())
    except ReleaseError as error:
        print(f"Yayınlanmadı. {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
