"""Call the real server over stdio, against a database built from the samples.

One command prepares a commit for testing (source snapshot, database, wrapper script):

    python evals/mcp_bridge.py prepare HEAD /some/empty/dir

Then, with the wrapper it wrote:

    /some/empty/dir/kamu help
    /some/empty/dir/kamu call kamu_search_jobs '{}'

``call`` prints the text content a client model receives, nothing else. The clock is
fixed and nothing is read from the network; the user's data directory is never used.
"""

import argparse
import asyncio
import io
import json
import shlex
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# The tree this file is in, not an installed copy of the package.
sys.path.insert(0, str(ROOT / "src"))

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

DATABASE = "kamu.sqlite3"


def clock() -> datetime:
    from kamu_ilan_mcp.models import ISTANBUL

    return datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)


class _SampleSource:
    """A switched-on source that is never read."""

    def __init__(self, name: Any) -> None:
        self.name = name


async def _serve(folder: Path) -> None:
    from kamu_ilan_mcp import server
    from kamu_ilan_mcp.models import Job, SourceName
    from kamu_ilan_mcp.store import Store
    from kamu_ilan_mcp.sync import SyncService

    class FrozenSync(SyncService):
        """The database is the data: no background refresh, no re-read of one job."""

        def start(self) -> None:
            return None

        async def refresh_one(self, job_id: str) -> Job | None:
            return None

    store = Store(folder / DATABASE)
    try:
        sources: Any = [_SampleSource(name) for name in SourceName]
        sync = FrozenSync(store, sources, clock=clock)
        await server.create_server(store, sync, clock, first_wait=0).run_stdio_async()
    finally:
        store.close()


def build(folder: Path, samples: Path) -> int:
    """Load every sample announcement into a new database; returns how many."""
    import run_accuracy

    from kamu_ilan_mcp.merge import merge_stored
    from kamu_ilan_mcp.models import SourceName
    from kamu_ilan_mcp.store import Store

    labelled = [
        e["source_key"] for e in run_accuracy.load_labels() if e["source"] == SourceName.sbb.value
    ]
    jobs = asyncio.run(run_accuracy.load_jobs(samples, labelled))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / DATABASE).unlink(missing_ok=True)
    store = Store(folder / DATABASE)
    try:
        store.set_enabled_sources(SourceName)
        for name in SourceName:
            found = list({j.source_key: j for j in jobs if j.source == name}.values())
            store.upsert_jobs(name, found, True, clock())
            store.record_source(name, True, None, clock(), 0)
        merge_stored(store)
        return len(store.list_jobs())
    finally:
        store.close()


def prepare(commit: str, folder: Path) -> Path:
    """Snapshot a commit, build its database and write the ``kamu`` wrapper."""
    if folder.exists() and any(folder.iterdir()):
        raise SystemExit(f"Klasör boş olmalı: {folder}")
    source = folder.resolve() / "source"
    source.mkdir(parents=True)
    archive = subprocess.run(  # noqa: S603  (git on this repository, no shell)
        ["git", "-C", str(ROOT), "archive", commit, "src"],  # noqa: S607
        check=True,
        capture_output=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(source, filter="data")
    # The eval code is this checkout's, so it can measure an older commit too.
    shutil.copytree(ROOT / "evals", source / "evals", ignore=shutil.ignore_patterns("__pycache__"))
    script = source / "evals" / "mcp_bridge.py"
    subprocess.run(  # noqa: S603  (our own script)
        [sys.executable, str(script), "--db", str(folder.resolve() / "db"), "build",
         str(ROOT / "plans" / "samples")],
        check=True,
    )  # fmt: skip
    wrapper = folder.resolve() / "kamu"
    run = shlex.join([sys.executable, str(script)])
    wrapper.write_text(
        "#!/bin/sh\n"
        "# KAMU_DB picks another database copy; calls are logged beside it.\n"
        f'db="${{KAMU_DB:-{folder.resolve() / "db"}}}"\n'
        f'exec {run} --db "$db" --log "$db/calls.jsonl" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


async def _talk(folder: Path, tool: str | None, arguments: dict[str, Any]) -> tuple[str, int]:
    """One session with a fresh server: the text to print and the structured size."""
    server = StdioServerParameters(
        command=sys.executable,
        args=[__file__, "--db", str(folder), "serve"],
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        started = await session.initialize()
        if tool is None:
            tools = (await session.list_tools()).tools
            parts = ["# Server instructions", started.instructions or "", "", "# Tools"]
            for one in tools:
                schema = json.dumps(one.input_schema, ensure_ascii=False)
                parts += ["", f"## {one.name}", one.description or "", f"Input schema: {schema}"]
            return "\n".join(parts), 0
        result = await session.call_tool(tool, arguments)
        text = "\n".join(c.text for c in result.content if c.type == "text")
        structured = result.structured_content
        size = len(json.dumps(structured, ensure_ascii=False)) if structured else 0
        return text, size


def talk(folder: Path, tool: str | None = None, arguments: str = "{}") -> tuple[str, int]:
    if not (folder / DATABASE).is_file():
        raise SystemExit(f"Veritabanı yok: {folder} (önce prepare ya da build)")
    return asyncio.run(_talk(folder.resolve(), tool, json.loads(arguments)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="directory holding the database copy")
    parser.add_argument("--log", type=Path, help="append every call and its answer here")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve")
    commands.add_parser("help", help="server instructions and tools")
    call_parser = commands.add_parser("call")
    call_parser.add_argument("tool")
    call_parser.add_argument("arguments", nargs="?", default="{}")
    build_parser = commands.add_parser("build")
    build_parser.add_argument("samples", type=Path)
    prepare_parser = commands.add_parser("prepare")
    prepare_parser.add_argument("commit")
    prepare_parser.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        print(prepare(args.commit, args.folder))
        return 0
    if args.db is None:
        parser.error("--db is required")
    if args.command == "serve":
        asyncio.run(_serve(args.db))
    elif args.command == "build":
        print(f"{build(args.db, args.samples)} ilan yüklendi: {args.db}")
    else:
        tool = args.tool if args.command == "call" else None
        arguments = args.arguments if args.command == "call" else "{}"
        text, structured = talk(args.db, tool, arguments)
        print(text)
        if args.log and tool:
            entry = {
                "tool": tool,
                "arguments": json.loads(arguments),
                "chars": len(text),
                "structured_chars": structured,
                "answer": text,
            }
            with args.log.open("a", encoding="utf-8") as out:
                out.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
