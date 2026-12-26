"""The one-file install bundle for Claude Desktop."""

import importlib.util
import json
import struct
import tomllib
import zipfile
from pathlib import Path

import pytest

from tests.test_server import TOOLS

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("build_bundle", ROOT / "scripts/build_bundle.py")
assert _spec and _spec.loader
build_bundle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_bundle)

VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


@pytest.fixture(scope="module")
def bundle(tmp_path_factory) -> Path:
    return build_bundle.build(tmp_path_factory.mktemp("dist"))


def _read(bundle: Path, name: str) -> bytes:
    with zipfile.ZipFile(bundle) as archive:
        return archive.read(name)


def _manifest(bundle: Path) -> dict:
    return json.loads(_read(bundle, "manifest.json"))


def test_only_what_the_server_needs_is_inside(bundle):
    assert bundle.name == f"kamu-ilan-mcp-{VERSION}.mcpb"
    with zipfile.ZipFile(bundle) as archive:
        names = set(archive.namelist())
    top = {"manifest.json", "pyproject.toml", "uv.lock", ".python-version", "README.md"}
    top.add("icon.png")
    sources = {
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "src").rglob("*")
        if p.suffix in {".py", ".json"} and "__pycache__" not in p.parts
    }
    assert names == top | sources
    assert "src/run_server.py" in names and "src/kamu_ilan_mcp/data/provinces.json" in names


def test_two_builds_are_the_same_bytes(bundle, tmp_path):
    assert build_bundle.build(tmp_path).read_bytes() == bundle.read_bytes()


def test_the_manifest_keeps_to_the_0_4_schema(bundle):
    # The rules of schemas/mcpb-manifest-v0.4.schema.json for the fields we use.
    manifest = _manifest(bundle)
    assert set(manifest) <= {
        "manifest_version", "name", "display_name", "version", "description",
        "long_description", "author", "icon", "server", "tools", "keywords", "compatibility",
    }  # fmt: skip
    assert manifest["manifest_version"] == "0.4"
    for key in ("name", "display_name", "description", "long_description", "icon"):
        assert isinstance(manifest[key], str) and manifest[key]
    assert manifest["version"] == VERSION
    assert set(manifest["author"]) == {"name"}
    server = manifest["server"]
    assert set(server) == {"type", "entry_point", "mcp_config"} and server["type"] == "uv"
    assert set(server["mcp_config"]) == {"command", "args"}
    assert all(isinstance(a, str) for a in server["mcp_config"]["args"])
    assert all(set(t) == {"name", "description"} for t in manifest["tools"])
    assert set(manifest["compatibility"]) == {"platforms", "runtimes"}
    assert set(manifest["compatibility"]["platforms"]) <= {"darwin", "win32", "linux"}
    assert set(manifest["compatibility"]["runtimes"]) == {"python"}


def test_the_manifest_names_the_servers_tools(bundle):
    names = [t["name"] for t in _manifest(bundle)["tools"]]
    assert sorted(names) == sorted(TOOLS)


def test_both_ways_of_starting_point_at_the_same_file(bundle):
    server = _manifest(bundle)["server"]
    args = server["mcp_config"]["args"]
    assert server["mcp_config"]["command"] == "uv"
    assert args[-1] == server["entry_point"] == "src/run_server.py"
    assert "--frozen" in args and "${__dirname}" in args


def test_development_tools_are_not_installed_however_it_is_started(bundle):
    project = tomllib.loads(_read(bundle, "pyproject.toml").decode())
    assert project["tool"]["uv"]["default-groups"] == []
    assert "required-version" not in project["tool"]["uv"]
    assert _read(bundle, ".python-version").strip() == b"3.13"


def test_the_icon_is_a_512_pixel_png_with_transparency(bundle):
    data = _read(bundle, "icon.png")
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    assert (width, height, depth, colour) == (512, 512, 8, 6)
