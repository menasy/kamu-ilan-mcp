"""SBB Kamu İlan: one home page lists, each announcement is a PDF.

The detail links are tied to the visitor's session, so a job points to the home
page and carries the title to look for there.
"""

import asyncio
import hashlib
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
from .kariyer_kapisi import collapse, end_of_day, institution_type, is_cancellation

HOME_URL = "https://kamuilan.sbb.gov.tr/"
PDF_SECONDS = 20.0
MIN_TEXT_CHARS = 400
MAX_TEXT_CHARS = 2_000_000

# Runs in its own interpreter so that a hostile or huge file can be stopped.
_EXTRACT = """
import io, sys
from pypdf import PdfReader
pages = PdfReader(io.BytesIO(sys.stdin.buffer.read())).pages
text = "\\n".join(page.extract_text() or "" for page in pages)
sys.stdout.buffer.write(text.encode("utf-8", "replace"))
"""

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


def _text(node: LexborNode | None) -> str:
    return collapse(node.text()) if node is not None else ""


def _published(link: LexborNode, today: date) -> date | None:
    """The day heading of the timeline entry the link sits in.

    The date after "#" in the logo address is only the day the page was served.
    """
    node = link.parent
    while node is not None and node.tag != "li":
        node = node.parent
    if node is None:
        return None
    day = _text(node.css_first("time.cbp_tmtime h4"))
    month = fold(_text(node.css_first("time.cbp_tmtime h3")))
    if not day.isdigit() or month not in _MONTHS:
        return None
    for year in (today.year, today.year - 1):
        try:
            stated = date(year, _MONTHS.index(month) + 1, int(day))
        except ValueError:
            continue
        if stated <= today + timedelta(days=1):
            return stated
    return None


def _ref(link: LexborNode, today: date) -> SbbRef | None:
    period = link.css_first(".h5date, em")
    stated_range = _text(period).strip("() ")
    if period is not None:
        period.decompose()  # in the list it sits inside the title element
    institution = _text(link.css_first(".black, .alt_p1"))
    title = _text(link.css_first(".patrol, .alt_p2"))
    if not institution or not title:
        return None
    published = _published(link, today)
    days = parse_day_range(stated_range, published or today)
    identity = "|".join(fold(part) for part in (institution, title, stated_range))
    key = hashlib.sha256(identity.encode()).hexdigest()[:16]
    return SbbRef(
        key=key,
        title=title,
        url=urljoin(HOME_URL, link.attributes.get("href") or ""),
        published=published,
        fingerprint=key,
        institution=institution,
        opens=days[0] if days else None,
        closes=days[1] if days else None,
    )


async def extract_pdf_text(data: bytes, seconds: float) -> str:
    """Text of a PDF, or "" when it cannot be read in time."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        _EXTRACT,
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

    async def list_refs(self) -> list[JobRef]:
        response = await self._client.request("GET", HOME_URL)
        page = LexborHTMLParser(response.text)
        today = self._clock().astimezone(ISTANBUL).date()
        refs: dict[str, SbbRef] = {}
        for link in page.css('a[href^="ilanDetay.aspx?kod="]'):
            ref = _ref(link, today)
            if ref is None:
                continue
            # The same announcement is in the slider and in the timeline; only the
            # timeline says when it was published.
            known = refs.get(ref.key)
            if known is None or known.published is None:
                refs[ref.key] = ref
        if not refs:
            raise SourceError("changed", "SBB ana sayfasında ilan bulunamadı.")
        return list(refs.values())

    async def fetch(self, ref: JobRef) -> Job:
        if not isinstance(ref, SbbRef):
            raise TypeError("SBB.fetch needs a ref from SBB.list_refs")
        response = await self._client.request("GET", ref.url, headers={"Referer": HOME_URL})
        if not response.content.startswith(b"%PDF-"):
            raise SourceError("changed", "SBB ilan metni yerine başka bir sayfa geldi.")
        text = (await extract_pdf_text(response.content, self._pdf_timeout)).replace("\f", "\n")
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
