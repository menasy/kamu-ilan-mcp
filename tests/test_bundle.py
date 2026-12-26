"""The one-file install bundle for Claude Desktop."""

import importlib.util
import json
import re
import struct
import tomllib
import zipfile
from pathlib import Path

import pytest
from packaging.markers import Marker
from packaging.requirements import Requirement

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
    top = {"manifest.json", "pyproject.toml", "uv.lock", ".python-version", "README.md", "LICENSE"}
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
        "user_config",
        "license",
    }  # fmt: skip
    assert manifest["manifest_version"] == "0.4"
    for key in ("name", "display_name", "description", "long_description", "icon"):
        assert isinstance(manifest[key], str) and manifest[key]
    assert manifest["version"] == VERSION
    assert set(manifest["author"]) == {"name"}
    assert manifest["license"] == "MIT"
    server = manifest["server"]
    assert set(server) == {"type", "entry_point", "mcp_config"} and server["type"] == "uv"
    assert set(server["mcp_config"]) == {"command", "args", "env"}
    assert all(isinstance(v, str) for v in server["mcp_config"]["env"].values())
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
    # uv writes the setting into the lock too; a lock without it is rewritten at first start.
    locked = tomllib.loads(_read(bundle, "uv.lock").decode())["package"]
    (own,) = [p for p in locked if p["name"] == "kamu-ilan-mcp"]
    assert own["default-groups"] == []
    assert _read(bundle, ".python-version").strip() == b"3.13"


def test_the_icon_is_a_512_pixel_png_with_transparency(bundle):
    data = _read(bundle, "icon.png")
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    assert (width, height, depth, colour) == (512, 512, 8, 6)


# A package without a ready wheel is compiled on the person's computer, which has no compiler.
_TARGETS = {
    "Windows x64": ("win32", "AMD64", r"win_amd64"),
    "Windows ARM64": ("win32", "ARM64", r"win_arm64"),
    "macOS Intel": ("darwin", "x86_64", r"macosx_\d+_\d+_(x86_64|universal2)"),
    "macOS ARM": ("darwin", "arm64", r"macosx_\d+_\d+_(arm64|universal2)"),
    "Linux x64": ("linux", "x86_64", r"manylinux[^-]*x86_64"),
}


@pytest.mark.parametrize("target", _TARGETS)
def test_every_locked_package_has_a_ready_wheel(target):
    system, machine, tag = _TARGETS[target]
    python = (ROOT / ".python-version").read_text().strip()
    environment = {
        "sys_platform": system,
        "platform_machine": machine,
        "platform_system": {"win32": "Windows", "darwin": "Darwin", "linux": "Linux"}[system],
        "platform_python_implementation": "CPython",
        "python_version": python,
        "python_full_version": f"{python}.0",
    }

    def applies(entry: dict) -> bool:
        markers = entry.get("resolution-markers") or filter(None, [entry.get("marker")])
        found = [Marker(m).evaluate(environment) for m in markers]
        return not found or any(found)

    locked = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    cp = "cp" + python.replace(".", "")
    ready = re.compile(rf"-(py3-none|py2\.py3-none|{cp}-{cp}|cp3\d+-abi3)-[^-]*({tag}|any)\.whl$")
    seen: set[str] = set()
    missing = []
    todo: list[tuple[dict, str]] = [({"name": "kamu-ilan-mcp"}, "")]
    while todo:
        wanted, extra = todo.pop()
        (package,) = [
            p
            for p in locked
            if p["name"] == wanted["name"]
            and wanted.get("version", p.get("version")) == p.get("version")
            and applies(p)
        ]
        if (key := f"{package['name']}[{extra}]") in seen:
            continue
        seen.add(key)
        if package["name"] != "kamu-ilan-mcp" and not any(
            ready.search(w["url"]) for w in package.get("wheels", [])
        ):
            missing.append(f"{package['name']} {package.get('version')}")
        depends = (
            package.get("optional-dependencies", {}).get(extra, [])
            if extra
            else package.get("dependencies", [])
        )
        for dependency in filter(applies, depends):
            todo += [(dependency, e) for e in ["", *dependency.get("extra", [])]]
    assert len(seen) > 20 and not missing


# `uvx --from git+...` reads neither uv.lock nor [tool.uv]: only this list protects it.
def _declared() -> list[Requirement]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    return [Requirement(d) for d in project["dependencies"]]


def test_a_new_major_version_cannot_arrive_by_itself():
    # tzdata is numbered by year and carries new time zone rules; it stays open.
    uncapped = [
        r.name
        for r in _declared()
        if r.name != "tzdata" and not any(s.operator == "<" for s in r.specifier)
    ]
    assert not uncapped


def test_intel_macs_are_held_to_a_cryptography_with_wheels():
    (cap,) = [r for r in _declared() if r.name == "cryptography"]
    assert str(cap.specifier) == "<49"
    assert cap.marker.evaluate({"sys_platform": "darwin", "platform_machine": "x86_64"})
    assert not cap.marker.evaluate({"sys_platform": "darwin", "platform_machine": "arm64"})


def test_updating_is_a_switch_that_starts_on(bundle):
    manifest = _manifest(bundle)
    switch = manifest["user_config"]["auto_update"]
    assert switch["type"] == "boolean" and switch["default"] is True
    assert switch["title"] == "Otomatik güncelleme" and switch["description"]
    assert manifest["server"]["mcp_config"]["env"] == {
        "KAMU_ILAN_AUTO_UPDATE": "${user_config.auto_update}"
    }
