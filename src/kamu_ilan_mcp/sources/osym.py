"""ÖSYM central placement: one announcement per institution of the current KPSS round.

The round and its documents are found from ÖSYM's own KPSS listing. The documents
are large, so they are downloaded only when the round's links change; what was
read is already in the store. After preferences closed no table is read: only an
install that lacks the round's code book downloads the code documents, once.
"""

import asyncio
import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from ..codes import Page, book_entries, guide_details, read_grid
from ..eligibility import with_codes
from ..http import PoliteClient
from ..models import (
    ISTANBUL,
    ApplicationMethod,
    CodeBook,
    CodeLevel,
    EducationLevel,
    Job,
    JobType,
    Position,
    PositionDetails,
    QualificationCode,
    SourceName,
    job_id,
    position_id,
)
from ..places import parse_places
from ..store import Store
from ..text import fold
from .base import JobRef, SourceError
from .kariyer_kapisi import PLACE_CHARS, collapse, count_of, institution_type
from .sbb import extract_pdf_text

LISTING_URL = "https://osym.gov.tr/SinavGrubu/Index/3"
DOCUMENT_HOST = "https://dokuman.osym.gov.tr/"
PARSER = 1  # raise it when the reading changes, so that stored rounds are read again
PDF_SECONDS = 90.0
MAX_REJECTED_SHARE = 0.05  # more than this and the layout has changed

log = logging.getLogger(__name__)

_SERIES = "kadro ve pozisyonlarina yerlestirme yapmak icin"  # folded title
_ROUND = re.compile(r"kpss[- ](20\d\d)/(\d{1,2})\b")
_MONTHS = (  # folded
    "ocak", "subat", "mart", "nisan", "mayis", "haziran",
    "temmuz", "agustos", "eylul", "ekim", "kasim", "aralik",
)  # fmt: skip
_MOMENT = re.compile(
    rf"(\d{{1,2}}) ({'|'.join(_MONTHS)}) (20\d\d) tarihinde saat (\d{{1,2}})[.:](\d\d)"
    r"\W{0,3}(?:\w{1,3} )?(baslayacak|sona er)"
)
_NINE = re.compile(r"\d{9}")
_CODE = re.compile(r"\d{4}")

# Link text on the round page (folded, how it starts) for each document.
_DOCUMENTS = {
    "genel": "genel bilgiler",
    "t1": "tablo-1",
    "t2": "tablo-2",
    "t3": "tablo-3",
    "ozel": "ozel kosullar",
    "ortaogretim": "ortaogretim mezunlari icin nitelik",
    "onlisans": "on lisans mezunlari icin nitelik",
    "lisans": "lisans mezunlari icin nitelik",
}
_TABLES = {"t1": EducationLevel.lise, "t2": EducationLevel.onlisans, "t3": EducationLevel.lisans}
_BOOKS: dict[str, CodeLevel] = {
    "ozel": "ozel",
    "ortaogretim": "ortaogretim",
    "onlisans": "onlisans",
    "lisans": "lisans",
}
_CODE_DOCUMENTS = ("genel", *_BOOKS)  # what explains the codes, without the tables
_COLUMNS = {
    "osym kodu": "osym_code",
    "kurum adi": "institution",
    "istihdam sekli": "employment",
    "kadro-unvani": "title",
    "il": "province",
    "ilce": "district",
    "birim adi": "unit",
    "teskilat": "branch",
    "adet": "count",
}
_NEEDED = {"osym_code", "institution", "employment", "title", "province", "district", "count"}


@dataclass(frozen=True)
class Row:
    osym_code: str
    institution: str
    employment: str
    title: str
    province: str
    district: str  # "" for the whole province
    unit: str
    branch: str
    count: int
    codes: tuple[str, ...]


def table_rows(pages: list[Page]) -> tuple[list[Row], int]:
    """The rows of one position table and how many could not be read."""
    rows: list[Row] = []
    rejected = 0
    columns: dict[str, int] = {}
    codes: list[int] = []
    for page in pages:
        for cells in page:
            names = [fold(cell) for cell in cells]
            if "osym kodu" in names:
                columns = {_COLUMNS[n]: i for i, n in enumerate(names) if n in _COLUMNS}
                codes = [i for i, n in enumerate(names) if re.fullmatch(r"nit\d{1,2}", n)]
                if not columns.keys() >= _NEEDED or not codes:
                    raise SourceError("changed", "ÖSYM tablosunun sütunları değişmiş.")
                continue
            if not columns or len(cells) <= max(codes):
                continue
            cell = {name: cells[i] for name, i in columns.items()}
            found = [cells[i] for i in codes if cells[i]]
            numbered = any(_CODE.fullmatch(code) for code in found)
            if not cell["osym_code"] and not cell["count"] and not numbered:
                continue  # a title line, not a row
            number = cell["count"]
            count = count_of(int(number)) if re.fullmatch(r"[0-9]{1,6}", number) else None
            if (
                not _NINE.fullmatch(cell["osym_code"])
                or count is None
                or not cell["institution"]
                or not cell["title"]
                or not found
                or not all(_CODE.fullmatch(code) for code in found)
            ):
                rejected += 1
                continue
            district = cell["district"]
            rows.append(
                Row(
                    osym_code=cell["osym_code"],
                    institution=collapse(cell["institution"]),
                    employment=collapse(cell["employment"]),
                    title=collapse(cell["title"]),
                    province=collapse(cell["province"], PLACE_CHARS),
                    district=(
                        ""
                        if fold(district) in ("", "-", "tum ilceler")
                        else collapse(district, PLACE_CHARS)
                    ),
                    unit=collapse(cell.get("unit", "").strip("- ")),
                    branch=collapse(cell.get("branch", "").strip("- ")),
                    count=count,
                    codes=tuple(found),
                )
            )
    if not columns:
        raise SourceError("changed", "ÖSYM tablosunda başlık satırı bulunamadı.")
    return rows, rejected


def _job_type(employment: str) -> JobType:
    text = fold(employment)
    if "sozlesmeli" in text:
        return JobType.sozlesmeli
    if "memur" in text:
        return JobType.memur
    if "surekli isci" in text:
        return JobType.surekli_isci
    return JobType.isci if "isci" in text else JobType.diger


def _position(job: str, number: int, row: Row, level: EducationLevel) -> Position:
    places = parse_places(f"{row.province}/{row.district}" if row.district else row.province)
    text = [f"İstihdam şekli: {row.employment}", row.branch and f"Teşkilat: {row.branch}"]
    text.append(row.unit and f"Birim: {row.unit}")
    return Position(
        id=position_id(job, number),
        title=row.title,
        count=row.count,
        places=places,
        text="\n".join(part for part in text if part),
        structured=PositionDetails(provinces=sorted(places.provinces), education=level),
        codes=list(row.codes),
        osym_code=row.osym_code,
    )


class OSYMRef(JobRef):
    closes: date | None = None


@dataclass(frozen=True)
class _Round:
    name: str  # "KPSS-2026/2"
    number: str  # "2026-2"
    url: str
    opens_at: datetime | None
    closes_at: datetime
    documents: dict[str, str]

    @property
    def version(self) -> str:
        parts = [str(PARSER), self.closes_at.isoformat(), *sorted(self.documents.values())]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


class OSYM:
    name = SourceName.osym

    def __init__(
        self,
        client: PoliteClient,
        store: Store,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(ISTANBUL),
        pdf_timeout: float = PDF_SECONDS,
    ) -> None:
        self._client = client
        self._store = store
        self._clock = clock
        self._pdf_timeout = pdf_timeout
        self._jobs: dict[str, Job] = {}  # the round read by this process
        self.rejected = 0  # table rows of the last read that could not be read

    async def list_refs(self) -> list[JobRef]:
        entries = await self._listing()
        round_ = await self._round(entries)
        stored = await asyncio.to_thread(self._stored)
        if self._clock() > round_.closes_at:
            # No positions any more; the codes still have to be explained.
            if await asyncio.to_thread(self._store.code_book, round_.name) is None:
                await self._read_closed_book(round_)
            return [_ref(job) for job in stored]
        version = round_.version
        held = [j for j in self._jobs.values() if j.fingerprint.startswith(version)]
        current = held or [j for j in stored if j.fingerprint.startswith(version)]
        if current and current[0].fingerprint == f"{version}:{len(current)}":
            return [_ref(job) for job in current]
        return [_ref(job) for job in await self._read(round_, version)]

    async def fetch(self, ref: JobRef) -> Job:
        job = self._jobs.get(ref.key)
        if job is None or job.fingerprint != ref.fingerprint:
            stored = await asyncio.to_thread(self._store.get_job, job_id(self.name, ref.key))
            if stored is None or stored.fingerprint != ref.fingerprint:
                raise SourceError("changed", "ÖSYM ilanı listede yok.")
            job = stored
        return job

    def _stored(self) -> list[Job]:
        jobs = self._store.list_jobs(include_missing=True)
        return [job for job in jobs if job.source == self.name]

    async def _page(self, url: str) -> LexborHTMLParser:
        response = await self._client.request("GET", url)
        return LexborHTMLParser(response.text)

    async def _listing(self) -> list[tuple[str, str]]:
        """Every (folded title, address) of the KPSS announcements."""
        tree = await self._page(LISTING_URL)
        entries = []
        for link in tree.css("a[href]"):
            title = link.attributes.get("title") or link.text()
            url = urljoin(LISTING_URL, link.attributes.get("href") or "")
            entries.append((fold(collapse(title)), url))
        return entries

    async def _round(self, entries: list[tuple[str, str]]) -> _Round:
        rounds: dict[tuple[int, int], str] = {}
        for title, url in entries:
            found = _ROUND.search(title)
            if found and _SERIES in title and "tercih kilavuzu ve tablolar" in title:
                rounds.setdefault((int(found[1]), int(found[2])), url)
        if not rounds:
            raise SourceError("changed", "ÖSYM KPSS sayfasında tercih kılavuzu bulunamadı.")
        year, number = max(rounds)
        label = f"kpss-{year}/{number}"
        url = rounds[year, number]

        moments: dict[str, list[datetime]] = {"baslayacak": [], "sona er": []}
        # The announcement of the dates, and any later extension of the same round.
        for title, address in entries:
            found = _ROUND.search(title)
            if not found or (int(found[1]), int(found[2])) != (year, number):
                continue
            if not ("tercih alinmasi" in title or "uzat" in title):
                continue
            tree = await self._page(address)
            body = tree.body.text(separator=" ") if tree.body else ""
            for day, month, when, hour, minute, kind in _MOMENT.findall(
                fold(" ".join(body.split()))
            ):
                try:
                    moment = datetime(
                        int(when), _MONTHS.index(month) + 1, int(day), int(hour), int(minute),
                        tzinfo=ISTANBUL,
                    )  # fmt: skip
                except ValueError:
                    continue
                moments[kind].append(moment)
        if not moments["sona er"]:
            raise SourceError("changed", f"{label.upper()} tercih tarihleri okunamadı.")
        closes = max(moments["sona er"])
        documents: dict[str, str] = {}
        if self._clock() <= closes:
            documents = await self._documents(url, tuple(_DOCUMENTS))
        return _Round(
            name=label.upper(),
            number=f"{year}-{number}",
            url=url,
            opens_at=min(moments["baslayacak"], default=None),
            closes_at=closes,
            documents=documents,
        )

    async def _documents(self, url: str, needed: tuple[str, ...]) -> dict[str, str]:
        """The addresses of the needed documents on a round's page."""
        tree = await self._page(url)
        found: dict[str, str] = {}
        for link in tree.css("a[href]"):
            address = urljoin(url, link.attributes.get("href") or "")
            text = fold(collapse(link.text()))
            if not address.startswith(DOCUMENT_HOST) or not address.endswith(".pdf"):
                continue
            for key in needed:
                if text.startswith(_DOCUMENTS[key]):
                    found.setdefault(key, address)
        if missing := len(needed) - len(found):
            raise SourceError("changed", f"ÖSYM sayfasında {missing} belge bulunamadı.")
        return found

    async def _read_closed_book(self, round_: _Round) -> None:
        try:
            documents = await self._documents(round_.url, _CODE_DOCUMENTS)
            files = {key: await self._download(url) for key, url in documents.items()}
            await self._save_book(round_.name, files)
        except SourceError as error:
            message = f"ÖSYM nitelik kodu belgeleri okunamadı: {error.message}"
            raise SourceError(error.kind, message) from error

    async def _save_book(self, round_name: str, files: dict[str, bytes]) -> CodeBook:
        codes: dict[str, QualificationCode] = {}
        for key, kind in _BOOKS.items():
            codes |= book_entries(await read_grid(files[key], self._pdf_timeout), kind)
        if not codes:
            raise SourceError("changed", "ÖSYM nitelik kodları okunamadı.")
        guide = await extract_pdf_text(files["genel"], self._pdf_timeout)
        see = {code for code, entry in codes.items() if fold(entry.text).startswith("bakiniz")}
        for code, detail in guide_details(guide, see).items():
            codes[code] = codes[code].model_copy(update={"detail": detail})
        book = CodeBook(round=round_name, codes=codes)
        await asyncio.to_thread(self._store.save_code_book, book)
        return book

    async def _download(self, url: str) -> bytes:
        response = await self._client.request("GET", url)
        if not response.content.startswith(b"%PDF"):
            raise SourceError("changed", "ÖSYM belgesi PDF değil.")
        return response.content

    async def _read(self, round_: _Round, version: str) -> list[Job]:
        files = {key: await self._download(url) for key, url in round_.documents.items()}
        tables: list[tuple[Row, EducationLevel]] = []
        rejected = 0
        for key, level in _TABLES.items():
            rows, bad = table_rows(await read_grid(files[key], self._pdf_timeout))
            tables += [(row, level) for row in rows]
            rejected += bad
        if not tables or rejected > MAX_REJECTED_SHARE * (len(tables) + rejected):
            raise SourceError(
                "changed", "ÖSYM tabloları okunamadı; belge düzeni değişmiş olabilir."
            )
        self.rejected = rejected
        if rejected:
            log.warning("ÖSYM: %d tablo satırı okunamadı", rejected)

        book = await self._save_book(round_.name, files)

        grouped: dict[str, list[tuple[Row, EducationLevel]]] = {}
        for row, level in tables:
            grouped.setdefault(fold(row.institution), []).append((row, level))
        mark = f"{version}:{len(grouped)}"
        jobs = [self._job(round_, mark, rows, book) for rows in grouped.values()]
        self._jobs = {job.source_key: job for job in jobs}
        return jobs

    def _job(
        self,
        round_: _Round,
        fingerprint: str,
        rows: list[tuple[Row, EducationLevel]],
        book: CodeBook,
    ) -> Job:
        institution = rows[0][0].institution
        digest = hashlib.sha256(fold(institution).encode()).hexdigest()[:10]
        key = f"{round_.number}-{digest}"
        ident = job_id(self.name, key)
        types = {_job_type(row.employment) for row, _ in rows}
        job = Job(
            id=ident,
            source=self.name,
            source_key=key,
            institution=institution,
            title=f"{round_.name} merkezî yerleştirme (ÖSYM tercihi)",
            job_type=types.pop() if len(types) == 1 else None,
            institution_type=institution_type(institution),
            application_methods=[ApplicationMethod.osym],
            published=None if round_.opens_at is None else round_.opens_at.date(),
            opens_at=round_.opens_at,
            closes_at=round_.closes_at,
            close_time_known=True,
            official_url=round_.url,
            text=(
                f"{round_.name} merkezî yerleştirme: tercihler ÖSYM üzerinden yapılır. "
                "Koşullar her kadronun nitelik kodlarındadır."
            ),
            positions=[_position(ident, n, row, level) for n, (row, level) in enumerate(rows, 1)],
            fingerprint=fingerprint,
            code_round=round_.name,
        )
        explained = [with_codes(job, position, book) for position in job.positions]
        return job.model_copy(update={"positions": explained})


def _ref(job: Job) -> OSYMRef:
    closes = None if job.closes_at is None else job.closes_at.astimezone(ISTANBUL).date()
    return OSYMRef(
        key=job.source_key,
        title=job.institution,
        url=job.official_url,
        published=job.published,
        fingerprint=job.fingerprint,
        closes=closes,
    )
