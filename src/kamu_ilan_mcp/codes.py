"""Read ÖSYM's gridded PDFs and the meaning of the qualification codes of one round.

Every table and code list is drawn with ruled cells, so a cell is found from the
lines around it; nothing is guessed from the spacing of the words.
"""

import asyncio
import json
import os
import re
import sys

from .models import CodeLevel, QualificationCode
from .sources.base import SourceError
from .sources.kariyer_kapisi import clean_text, collapse
from .sources.sbb import _LIMITS, PDF_MEMORY_BYTES

MAX_PAGES = 200  # the largest real table has 55
MAX_ITEMS = 200_000  # text pieces; the largest real table has about 24 000
MAX_DETAIL = 6000
CELL_TEXT = 4000

# One row of cells per band between two ruled lines: [[cell, cell, ...], ...].
_GRID = (
    _LIMITS
    + """
import io, json
from bisect import bisect_right
from pypdf import PdfReader
max_pages, max_items = int(sys.argv[1]), int(sys.argv[2])
reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
if len(reader.pages) > max_pages:
    sys.exit(3)
pages, total = [], 0
for page in reader.pages:
    items, xs, ys = [], [], []
    def text(part, cm, tm, font, size):
        if part.strip():
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            items.append((x, y, part))
    def line(operator, args, cm, tm):
        if operator != b"re":
            return
        x, y, w, h = (float(value) for value in args)
        if abs(w) < 2 and abs(h) > 5:
            xs.append(x * cm[0] + y * cm[2] + cm[4])
        elif abs(h) < 2 and abs(w) > 5:
            ys.append(x * cm[1] + y * cm[3] + cm[5])
    page.extract_text(visitor_text=text, visitor_operand_before=line)
    total += len(items)
    if total > max_items:
        sys.exit(3)
    def merged(values):
        kept = []
        for value in sorted(values):
            if not kept or value - kept[-1] > 2:
                kept.append(value)
        return kept
    xs, ys = merged(xs), merged(ys)
    cells = {}
    for x, y, part in items:
        row, column = bisect_right(ys, y), bisect_right(xs, x + 1) - 1
        if 0 < row < len(ys) and 0 <= column < len(xs) - 1:
            cells.setdefault((row, column), []).append((y, x, part))
    rows = []
    for row in range(len(ys) - 1, 0, -1):
        found = []
        for column in range(len(xs) - 1):
            lines, last = [], None
            for y, x, part in sorted(cells.get((row, column), []), key=lambda p: (-p[0], p[1])):
                if last is None or last - y > 2:
                    lines.append(part)
                    last = y
                else:
                    lines[-1] += part
            found.append(" ".join(" ".join(lines).split()))
        if any(found):
            rows.append(found)
    pages.append(rows)
sys.stdout.write(json.dumps(pages))
"""
)

Page = list[list[str]]


async def read_grid(data: bytes, seconds: float) -> list[Page]:
    """The cells of every page, read in a separate, limited interpreter."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        _GRID,
        str(MAX_PAGES),
        str(MAX_ITEMS),
        str(PDF_MEMORY_BYTES),
        str(int(seconds) + 1),
        env={name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(seconds):
            output, _ = await process.communicate(data)
    except TimeoutError as error:
        raise SourceError("timeout", "ÖSYM PDF'i zamanında okunamadı.") from error
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()
    if process.returncode != 0:
        raise SourceError("changed", "ÖSYM PDF'i okunamadı.")
    pages: list[Page] = json.loads(output)
    return pages


# --- code books --------------------------------------------------------------

_CODE = re.compile(r"\d{4}")
_DEGREE = re.compile(
    r"^(?P<names>.+?)\s+(?:(?:(?:ön ?)?lisans)\s+)?(?:program(?:ı(?:ndan)?"
    r"|lar(?:ının|ından|nın)(?: herhangi)?(?: birinden)?)|bölümünden)\s+mezun olmak\.?$",
    re.IGNORECASE,
)


def programme_names(text: str) -> list[str]:
    """The programmes a degree code accepts, or nothing when the sentence says more."""
    found = _DEGREE.match(text)
    if found is None or found["names"].startswith("Herhangi"):
        return []
    names = [name.strip() for name in re.split(r",|\s+(?:veya|veyahut)\s+", found["names"])]
    return [name for name in names if name]


def book_entries(pages: list[Page], level: CodeLevel) -> dict[str, QualificationCode]:
    """Every code of one list: the first cell is the code, the second its meaning.

    A list of secondary-school codes repeats a code once for each field it accepts.
    """
    texts: dict[str, str] = {}
    fields: dict[str, list[str]] = {}
    last = ""
    for page in pages:
        for row in page:
            # The end of a sentence that a page break cut off.
            if len(row) >= 2 and not row[0] and row[1] and last and not texts[last].endswith("."):
                texts[last] = collapse(f"{texts[last]} {row[1]}", CELL_TEXT)
                continue
            if len(row) < 2 or not _CODE.fullmatch(row[0]) or not row[1]:
                continue
            code, text = row[0], collapse(row[1], CELL_TEXT)
            if len(text) > len(texts.get(code, "")):
                texts[code] = text
            names = fields.setdefault(code, [])
            last = code
            listed = level == "ortaogretim" and len(row) >= 5
            if listed and (name := collapse(row[-1])) and name not in names:
                names.append(name)
    return {
        code: QualificationCode(
            code=code,
            text=text,
            level=level,
            programs=(
                programme_names(text) if level in ("onlisans", "lisans") else fields.get(code, [])
            ),
        )
        for code, text in texts.items()
    }


# --- the guide's explanations ------------------------------------------------

_SECTIONS_END = re.compile(r"(?m)^[ \t]*3\.[ \t]+DİĞER HUSUSLAR")
_SECTION = re.compile(r"(?m)^(?=[ \t]*2\.\d{1,2}\.[ \t])")
_PAGE_NUMBER = re.compile(r"(?m)^[ \t]*\d{1,3}[ \t]*$")


def guide_details(guide: str, codes: set[str]) -> dict[str, str]:
    """The guide's section about a code: by the code in its heading, else by a quote."""
    end = _SECTIONS_END.search(guide)
    body = _PAGE_NUMBER.sub("", guide[: end.start()] if end else guide)
    sections = [part for part in _SECTION.split(body)[1:] if part.strip()]
    found: dict[str, str] = {}
    quoted: dict[str, str] = {}
    for section in sections:
        first, *rest = section.strip().split("\n")
        heading = [first]
        for line in rest:  # a long heading goes on in capitals
            if re.search(r"[a-zçğıöşü]", line):
                break
            heading.append(line)
        text = clean_text(" ".join(section.split()), MAX_DETAIL)
        for code in re.findall(r"\((\d{4})\)", " ".join(heading)):
            if code in codes:
                found[code] = f"{found[code]} {text}"[:MAX_DETAIL] if code in found else text
        for code in re.findall(r"“(\d{4}):\s*Bakınız", section):
            if code in codes:
                quoted[code] = text
    return quoted | found
