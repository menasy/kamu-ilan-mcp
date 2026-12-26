"""Builds dist/kamu-ilan-mcp-<version>.mcpb, the one-file install for Claude Desktop.

Standard library only. The same sources give the same bytes.
"""

import json
import struct
import sys
import tomllib
import zipfile
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENTRY = "src/run_server.py"
ICON_SIZE = 512
_FILES = ("pyproject.toml", "uv.lock", ".python-version", "README.md", "LICENSE")
# Without this a host that runs the entry point itself would also install the test tools.
# uv records it in the lock as well; a lock without the line is rewritten at first start.
_NO_DEV_GROUP = {
    "pyproject.toml": "[build-system]\n",
    "uv.lock": 'source = { editable = "." }\n',
}

TOOLS = [
    ("kamu_get_profile", "Kayıtlı profilinizi ve iş hedeflerinizi gösterir."),
    ("kamu_update_profile", "Onayınızla profil bilgilerinizi günceller."),
    ("kamu_save_goal", "İş hedefi oluşturur veya değiştirir."),
    ("kamu_delete_goal", "Bir iş hedefini siler."),
    ("kamu_delete_my_data", "Hakkınızda kaydedilen her şeyi, onayınızla siler."),
    ("kamu_list_filter_options", "Arama ölçütlerinin seçeneklerini sayılarıyla listeler."),
    ("kamu_search_jobs", "Açık kamu ilanlarını profilinize göre arar."),
    ("kamu_explain_codes", "Nitelik kodlarının anlamını açıklar."),
    ("kamu_get_job", "Bir ilanın ayrıntılarını ve şartlarını getirir."),
    ("kamu_save_review", "İlan şartlarını değerlendirme sonucunu kaydeder."),
    ("kamu_track_job", "Bir ilanı takibe alır veya gizler."),
    ("kamu_list_tracked", "Takip ettiğiniz ilanları son güne göre gösterir."),
    ("kamu_mark_seen", "Gördüğünüz ilanları işaretler."),
    ("kamu_source_status", "Kaynakların en son ne zaman güncellendiğini gösterir."),
    ("kamu_setup", "İlk kurulum formunu açar."),
]

LONG_DESCRIPTION = """\
Türkiye'deki açık kamu personel ilanlarını sohbet ederek arayın: mesleğiniz, bölümünüz, \
KPSS puanınız ve iliniz söylediğiniz kadarıyla dikkate alınır. Profiliniz yalnız bu \
bilgisayarda saklanır; T.C. kimlik numarası, şifre ve ödeme bilgisi istenmez.

İlanlar Kariyer Kapısı, Strateji ve Bütçe Başkanlığı, ÖSYM ve resmî olmayan Kamu İK \
sitesinden okunur. Bu eklenti hiçbir kurumun resmî ürünü değildir; başvurmadan önce resmî \
ilanı kontrol edin.

İlk açılışta gerekli dosyalar internetten indirilir; bu birkaç dakika sürebilir. Yeni \
sürümler GitHub'dan kendiliğinden indirilir; eklenti ayarlarından kapatabilirsiniz."""


def _version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return str(tomllib.loads(text)["project"]["version"])


def manifest(version: str) -> dict[str, Any]:
    return {
        "manifest_version": "0.4",
        "name": "kamu-ilan-mcp",
        "display_name": "Kamu İlan",
        "version": version,
        "description": "Açık kamu personel ilanlarını size göre bulur.",
        "long_description": LONG_DESCRIPTION,
        "author": {"name": "Kamu İlan MCP"},
        "license": "MIT",
        "icon": "icon.png",
        "server": {
            "type": "uv",
            "entry_point": ENTRY,
            "mcp_config": {
                "command": "uv",
                "args": ["run", "--directory", "${__dirname}", "--frozen", "--no-dev", ENTRY],
                "env": {"KAMU_ILAN_AUTO_UPDATE": "${user_config.auto_update}"},
            },
        },
        "tools": [{"name": name, "description": text} for name, text in TOOLS],
        "keywords": ["kamu", "ilan", "KPSS", "iş"],
        "user_config": {
            "auto_update": {
                "type": "boolean",
                "title": "Otomatik güncelleme",
                "description": "Yeni sürüm çıktığında arka planda indirilir ve uygulamanın "
                "bir sonraki açılışında kullanılır.",
                "default": True,
            }
        },
        "compatibility": {
            "platforms": ["darwin", "win32", "linux"],
            "runtimes": {"python": ">=3.11"},
        },
    }


def _colour(x: float, y: float) -> tuple[int, int, int] | None:
    """A magnifying glass over three lines of text; no emblem, no logo."""
    ring = ((x - 215) ** 2 + (y - 215) ** 2) ** 0.5
    if 130 <= ring <= 172:
        return (22, 86, 130)
    # The handle: a thick stroke from the ring towards the lower right corner.
    along, across = ((x - 215) + (y - 215)) / 2**0.5, abs((x - 215) - (y - 215)) / 2**0.5
    if 165 <= along <= 345 and across <= 32:
        return (22, 86, 130)
    if ring < 130:
        for top, right in ((160, 290), (205, 290), (250, 240)):
            if top <= y <= top + 22 and 140 <= x <= right:
                return (232, 143, 45)
        return (255, 255, 255)
    return None


def icon() -> bytes:
    rows = bytearray()
    for y in range(ICON_SIZE):
        rows.append(0)  # no filter
        for x in range(ICON_SIZE):
            found = _colour(x + 0.5, y + 0.5)
            rows += bytes((*found, 255)) if found else bytes(4)

    def chunk(kind: bytes, data: bytes) -> bytes:
        checked = kind + data
        return struct.pack(">I", len(data)) + checked + struct.pack(">I", zlib.crc32(checked))

    header = struct.pack(">IIBBBBB", ICON_SIZE, ICON_SIZE, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def _text(path: Path) -> bytes:
    # A checkout on Windows may carry CRLF; the bundle must not differ by that.
    return path.read_bytes().replace(b"\r\n", b"\n")


def contents() -> dict[str, bytes]:
    version = _version()
    found = {name: _text(ROOT / name) for name in _FILES}
    for name, anchor in _NO_DEV_GROUP.items():
        text = found[name].decode()
        if text.count(anchor) != 1 or "default-groups" in text or "[tool.uv]" in text:
            raise SystemExit(f"{name}: cannot add default-groups = [] at {anchor!r}.")
        setting = "default-groups = []\n"
        added = f"[tool.uv]\n{setting}\n{anchor}" if anchor.startswith("[") else anchor + setting
        found[name] = text.replace(anchor, added).encode()
    # Named kinds only: a data file or note left beside the sources never gets in.
    for pattern in ("*.py", "data/*.json"):
        for path in (ROOT / "src").rglob(pattern):
            if "__pycache__" not in path.parts:
                found[path.relative_to(ROOT).as_posix()] = _text(path)
    written = json.dumps(manifest(version), ensure_ascii=False, indent=2) + "\n"
    found["manifest.json"] = written.encode()
    found["icon.png"] = icon()
    return found


def build(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"kamu-ilan-mcp-{_version()}.mcpb"
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in sorted(contents().items()):
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.create_system = 3  # the same on every machine
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compresslevel=9)
    return target


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist"))
