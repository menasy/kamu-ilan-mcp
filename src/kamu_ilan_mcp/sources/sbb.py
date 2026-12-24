"""SBB Kamu İlan: one home page lists, each announcement is a PDF.

The detail links are tied to the visitor's session, so a job points to the home
page and carries the title to look for there.
"""

import asyncio
import hashlib
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from ..http import PoliteClient
from ..models import (
    ISTANBUL,
    Job,
    JobType,
    PlaceSet,
    Position,
    SourceName,
    job_id,
    position_id,
)
from ..places import parse_places, provinces
from ..text import fold, parse_day_range, split_clauses
from .base import JobRef, SourceError
from .kariyer_kapisi import (
    INSTITUTION_CHARS,
    PLACE_CHARS,
    TEXT_CHARS,
    TITLE_CHARS,
    clean_text,
    collapse,
    end_of_day,
    institution_type,
    is_cancellation,
)

HOME_URL = "https://kamuilan.sbb.gov.tr/"
PDF_SECONDS = 20.0
MIN_TEXT_CHARS = 400
MAX_TEXT_CHARS = TEXT_CHARS
MAX_PAGE_CHARS = 2_000_000  # the real home page is about 225 000
MAX_DEPTH = 1000  # the parser slows down with the square of the nesting
MAX_LINKS = 5000
MAX_ANCESTORS = 12  # a real link is two steps below its timeline entry
MAX_HREF_CHARS = 500
PDF_MEMORY_BYTES = 512 * 1024 * 1024  # the largest real sample peaks near 80 MB

_HREF = re.compile(r"ilanDetay\.aspx\?kod=[A-Za-z0-9._~%+/=-]+")

log = logging.getLogger(__name__)

# Runs in its own interpreter so that a hostile or huge file can be stopped.
_LIMITS = """
import sys
try:
    import resource
    for name, value in (("RLIMIT_AS", int(sys.argv[-2])), ("RLIMIT_CPU", int(sys.argv[-1]))):
        resource.setrlimit(getattr(resource, name), (value, value))
except (ImportError, OSError, ValueError):
    pass  # not every system has or enforces these
"""
_EXTRACT = (
    _LIMITS
    + """
import io
from pypdf import PdfReader
limit, found, size = int(sys.argv[1]), [], 0
for page in PdfReader(io.BytesIO(sys.stdin.buffer.read())).pages:
    found.append((page.extract_text() or "")[:limit])
    size += len(found[-1]) + 1
    if size > limit:
        break
sys.stdout.buffer.write("\\n".join(found)[:limit].encode("utf-8", "replace"))
"""
)

_MONTHS = [
    "ocak",
    "subat",
    "mart",
    "nisan",
    "mayis",
    "haziran",
    "temmuz",
    "agustos",
    "eylul",
    "ekim",
    "kasim",
    "aralik",
]


class SbbRef(JobRef):
    institution: str
    opens: date | None = None
    closes: date | None = None


# --- What the listing title and institution say ------------------------------

_P = "|".join(sorted({*(fold(name) for name in provinces()), "afyon"}, key=len, reverse=True))
# A province name alone is not a place ("Hava Kuvvetleri Ordu ..."): only these uses are.
_PLACE_USES = tuple(
    re.compile(pattern)
    for pattern in (
        rf"\((?P<province>{_P})\) (?:buyuksehir )?belediye",
        rf"^(?P<province>{_P}) (?:\w+ ){{0,6}}?(?:universitesi|yuksek teknoloji enstitusu)\b",
        rf"^(?P<province>{_P}) (?:buyuksehir )?(?:belediye baskanligi|belediyesi)\b",
        rf"^(?P<province>{_P}) (?:il ozel idaresi|su ve kanalizasyon idaresi)\b",
        rf"\b(?P<province>{_P}) (?:valiligi|il ozel idaresi|il mudurlugu)\b",
    )
)
_DISTRICT = re.compile(r"^([^()]+?)\s*\([^()]+\)\s+(?:BÜYÜKŞEHİR\s+)?BELEDİYE")


def infer_places(institution: str, title: str) -> PlaceSet:
    """The province the institution or title clearly names; otherwise unknown."""
    for stated in (institution, title):
        folded = re.sub(r"^t\. ?c\. ?", "", fold(stated))
        for use in _PLACE_USES:
            if found := use.search(folded):
                name = found["province"]
                if district := _DISTRICT.match(stated):
                    return parse_places(f"{name}/{district[1]}")
                return parse_places(name)
    return PlaceSet(unknown=True)


def job_type_from_title(title: str) -> JobType | None:
    folded = fold(title)
    if re.search(r"\b(subay|astsubay|erbas|sozlesmeli er)\b", folded):
        return JobType.askeri
    found = {
        job_type
        for pattern, job_type in (
            (r"\bsurekli isci\b", JobType.surekli_isci),
            (r"\bgecici isci\b", JobType.gecici_isci),
            (r"\bsozlesmeli\b", JobType.sozlesmeli),
            (r"\bmemuru?\b", JobType.memur),
            (r"\b(ogretim (uyesi|elemani|gorevlisi)|arastirma gorevlisi)\b", JobType.akademik),
        )
        if re.search(pattern, folded)
    }
    if not found and re.search(r"\bisci\b", folded):
        return JobType.isci
    return found.pop() if len(found) == 1 else None


def stated_count(title: str) -> int | None:
    found = re.match(r"(\d{1,5})(?: adet)? (?!yili\b)[^\W\d]", fold(title))
    return int(found[1]) if found and int(found[1]) > 0 else None


# --- The home page -----------------------------------------------------------


def _text(node: LexborNode | None, limit: int = PLACE_CHARS) -> str:
    return collapse(node.text(), limit) if node is not None else ""


def _published(link: LexborNode, today: date, days: dict[int, date | None]) -> date | None:
    """The day heading of the timeline entry the link sits in.

    The date after "#" in the logo address is only the day the page was served.
    """
    node = link.parent
    for _ in range(MAX_ANCESTORS):
        if node is None or node.tag == "li":
            break
        node = node.parent
    if node is None or node.tag != "li":
        return None
    # One entry may hold many links; its heading is searched for once.
    if node.mem_id not in days:
        days[node.mem_id] = _heading_date(node, today)
    return days[node.mem_id]


def _heading_date(node: LexborNode, today: date) -> date | None:
    day = _text(node.css_first("time.cbp_tmtime h4"))
    month = fold(_text(node.css_first("time.cbp_tmtime h3")))
    if not day.isdecimal() or len(day) > 2 or month not in _MONTHS:
        return None
    for year in (today.year, today.year - 1):
        try:
            stated = date(year, _MONTHS.index(month) + 1, int(day))
        except ValueError:
            continue
        if stated <= today + timedelta(days=1):
            return stated
    return None


def _ref(link: LexborNode, today: date, days: dict[int, date | None]) -> SbbRef | None:
    href = link.attributes.get("href") or ""
    if len(href) > MAX_HREF_CHARS or not _HREF.fullmatch(href):
        return None
    period = link.css_first(".h5date, em")
    stated_range = _text(period).strip("() ")
    if period is not None:
        period.decompose()  # in the list it sits inside the title element
    institution = _text(link.css_first(".black, .alt_p1"), INSTITUTION_CHARS)
    title = _text(link.css_first(".patrol, .alt_p2"), TITLE_CHARS)
    if not institution or not title:
        return None
    published = _published(link, today, days)
    period_days = parse_day_range(stated_range, published or today)
    identity = "|".join(fold(part) for part in (institution, title, stated_range))
    key = hashlib.sha256(identity.encode()).hexdigest()[:16]
    return SbbRef(
        key=key,
        title=title,
        url=urljoin(HOME_URL, href),
        published=published,
        fingerprint=key,
        institution=institution,
        opens=period_days[0] if period_days else None,
        closes=period_days[1] if period_days else None,
    )


_TAG = re.compile(r"<(/?)([A-Za-z][^\s/>]*)")
# Never nest by themselves: void elements and those the next one closes.
_FLAT = frozenset(
    {"area", "base", "br", "col", "dd", "dt", "embed", "hr", "img", "input", "li", "link"}
    | {"meta", "option", "p", "param", "source", "tbody", "td", "th", "thead", "tr", "track", "wbr"}
)


def _too_deep(html: str) -> bool:
    """A linear estimate of the nesting, taken before the page is parsed."""
    opened: dict[str, int] = {}
    depth = 0
    for closing, name in _TAG.findall(html):
        name = name.lower()
        if name in _FLAT:
            continue
        if not closing:
            opened[name] = opened.get(name, 0) + 1
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif opened.get(name):
            opened[name] -= 1
            depth -= 1
    return False


def _parse_home(html: str, today: date) -> tuple[list[SbbRef], int]:
    """The listed announcements and how many links could not be read."""
    refs: dict[str, SbbRef] = {}
    days: dict[int, date | None] = {}
    skipped = 0
    for link in LexborHTMLParser(html).css('a[href^="ilanDetay.aspx?kod="]')[:MAX_LINKS]:
        try:
            ref = _ref(link, today, days)
        except Exception:
            ref = None
        if ref is None:
            skipped += 1
            continue
        # The same announcement is in the slider and in the timeline; only the
        # timeline says when it was published.
        known = refs.get(ref.key)
        if known is None or known.published is None:
            refs[ref.key] = ref
    return list(refs.values()), skipped


async def extract_pdf_text(data: bytes, seconds: float) -> str:
    """Text of a PDF, or "" when it cannot be read in time."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        _EXTRACT,
        str(MAX_TEXT_CHARS),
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
    except TimeoutError:
        return ""
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()
    if process.returncode != 0:
        return ""
    return output.decode("utf-8", "replace")[:MAX_TEXT_CHARS]


class SBB:
    name = SourceName.sbb

    def __init__(
        self,
        client: PoliteClient,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(ISTANBUL),
        pdf_timeout: float = PDF_SECONDS,
    ) -> None:
        self._client = client
        self._clock = clock
        self._pdf_timeout = pdf_timeout
        self.skipped = 0  # links left out of the last listing

    async def list_refs(self) -> list[JobRef]:
        response = await self._client.request("GET", HOME_URL)
        html = response.text
        if len(html) > MAX_PAGE_CHARS or _too_deep(html):
            raise SourceError("changed", "SBB ana sayfası beklenenden büyük veya karmaşık.")
        today = self._clock().astimezone(ISTANBUL).date()
        try:
            refs, self.skipped = await asyncio.to_thread(_parse_home, html, today)
        except Exception as error:
            raise SourceError("changed", "SBB ana sayfası okunamadı.") from error
        if self.skipped:
            log.warning("SBB: %d kayıt atlandı", self.skipped)
        if not refs:
            raise SourceError("changed", "SBB ana sayfasında ilan bulunamadı.")
        return list(refs)

    async def fetch(self, ref: JobRef) -> Job:
        if not isinstance(ref, SbbRef):
            raise TypeError("SBB.fetch needs a ref from SBB.list_refs")
        response = await self._client.request("GET", ref.url, headers={"Referer": HOME_URL})
        if not response.content.startswith(b"%PDF-"):
            raise SourceError("changed", "SBB ilan metni yerine başka bir sayfa geldi.")
        text = clean_text(await extract_pdf_text(response.content, self._pdf_timeout))
        readable = len("".join(text.split())) >= MIN_TEXT_CHARS
        text = text.strip() if readable else ""
        job = job_id(self.name, ref.key)
        return Job(
            id=job,
            source=self.name,
            source_key=ref.key,
            institution=ref.institution,
            title=ref.title,
            job_type=job_type_from_title(ref.title),
            institution_type=institution_type(ref.institution),
            published=ref.published,
            opens_at=None if ref.opens is None else datetime.combine(ref.opens, time(0), ISTANBUL),
            closes_at=None if ref.closes is None else end_of_day(ref.closes),
            official_url=HOME_URL,
            official_search_title=f"{ref.institution} - {ref.title}",
            text=text,
            clauses=split_clauses(text),
            positions=[
                Position(
                    id=position_id(job, 1),
                    title=ref.title,
                    count=stated_count(ref.title),
                    places=infer_places(ref.institution, ref.title),
                )
            ],
            cancelled=is_cancellation(ref.title),
            text_status="ok" if readable else "unreadable",
            fingerprint=ref.fingerprint,
        )
