"""Kariyer Kapısı: the public RSS feed lists, two JSON addresses give the detail."""

import hashlib
import json
import logging
import re
import unicodedata
from datetime import date, datetime, time
from email.utils import parsedate_to_datetime
from typing import Any
from uuid import UUID
from xml.etree.ElementTree import Element, ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from ..http import PoliteClient
from ..models import (
    ISTANBUL,
    ApplicationMethod,
    InstitutionType,
    Job,
    JobType,
    PlaceSet,
    Position,
    SourceName,
    job_id,
    position_id,
)
from ..places import parse_places, provinces
from ..text import fold, split_clauses, strip_bbcode
from .base import JobRef, SourceError

log = logging.getLogger(__name__)

FEED_URL = "https://kariyerkapisi.gov.tr/RSS"
API = "https://api.kariyerkapisi.gov.tr"
DETAIL_URL = f"{API}/api/ilan/GetIlanPreviewPublic"
POSITIONS_URL = f"{API}/api/altilan/GetAltIlanInfoByIlanIdPublic"
PAGE_URL = "https://kariyerkapisi.gov.tr/IlanDetay?i="

# Keys are folded values of ``ilanTuru``. "Merkezi Yerleştirme" says how people are
# placed, not what kind of job it is.
_JOB_TYPES = {
    "sozlesmeli personel ilanlari": JobType.sozlesmeli,
    "a grubu memur (kariyer meslek)": JobType.memur,
    "b grubu memur": JobType.memur,
    "askeri personel ilanlari": JobType.askeri,
    "surekli isci": JobType.surekli_isci,
    "gecici isci": JobType.gecici_isci,
    "isci ilanlari": JobType.isci,
    "yurt disi egitim ilanlari": JobType.diger,
}


# --- Reading what a source sent ----------------------------------------------
# Far above the longest real values, so that nothing genuine is cut.

INSTITUTION_CHARS = 300
TITLE_CHARS = 500
PLACE_CHARS = 100
URL_CHARS = 2000
TEXT_CHARS = 200_000
JOB_TEXT_CHARS = 600_000  # the announcement and its positions together
POSITION_LIMIT = 500
_MAX_DIGITS = 18


class _Visible(dict[int, int | None]):
    """A translation table that drops control, direction and zero-width characters."""

    def __missing__(self, code: int) -> int | None:
        char = chr(code)
        value: int | None = code
        if char in "\n\r\f\v\x85\u2028\u2029":
            value = ord("\n")
        elif char.isspace():
            value = code if unicodedata.category(char) == "Zs" else ord(" ")
        elif unicodedata.category(char) in ("Cc", "Cf", "Cs"):
            value = None
        self[code] = value
        return value


_VISIBLE = _Visible()

# The markup removal in ``text`` rescans the line from every "[" that is never
# closed, so such a bracket is replaced before the text gets there.
_UNCLOSED = re.compile(r"\[(?![^\]\n]{0,1000}\])")


def clean_text(value: object, limit: int = TEXT_CHARS) -> str:
    """Multi-line text without invisible characters, cut at ``limit``."""
    if not isinstance(value, str):
        return ""
    visible = value.replace("\r\n", "\n").translate(_VISIBLE)[:limit]
    return _UNCLOSED.sub("(", visible)


def collapse(value: object, limit: int = TITLE_CHARS) -> str:
    """One line of visible text, cut at ``limit``."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.translate(_VISIBLE).split())[:limit].rstrip()


def plausible(day: date) -> bool:
    return 2000 <= day.year <= 2100


def count_of(value: object) -> int | None:
    """A number of people to be hired."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value <= 100_000 else None


def _short_integer(digits: str) -> int | None:
    return int(digits) if len(digits) <= _MAX_DIGITS else None


def read_json(content: bytes) -> Any:
    """Parse JSON; an absurdly long number is left out instead of failing it all."""
    try:
        return json.loads(content, parse_int=_short_integer)
    except (ValueError, RecursionError) as error:
        raise SourceError("changed", "Kaynağın yanıtı okunamadı.") from error


_LOCAL_TYPES = (
    InstitutionType.belediye,
    InstitutionType.universite,
    InstitutionType.vakif_universitesi,
)
_REOPENS = re.compile(r"\biptal edilen\b.*\b(?:yeniden|tekrar)\b")


def institution_type(name: str) -> InstitutionType | None:
    folded = fold(name)
    if "belediye" in folded:
        return InstitutionType.belediye
    if "universite" in folded:
        if "vakif universite" in folded:
            return InstitutionType.vakif_universitesi
        return InstitutionType.universite
    if re.search(r"\bbakanligi\b", folded):
        return InstitutionType.bakanlik
    if re.search(r"\b(genel mudurlugu|kurumu|kurulu|ajansi|baskanligi)\b", folded):
        return InstitutionType.kurum
    return None


def is_cancellation(title: str) -> bool:
    """A full cancellation; partial ones and corrections are not."""
    folded = fold(title)
    if "iptal" not in folded or "kism" in folded or "duzelt" in folded:
        return False
    # A second "iptal" cancels the new opening itself.
    return not (folded.count("iptal") == 1 and _REOPENS.search(folded))


def end_of_day(day: date) -> datetime:
    return datetime.combine(day, time(23, 59, 59), ISTANBUL)


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if not plausible(parsed):
        return None
    return parsed.replace(tzinfo=ISTANBUL) if parsed.tzinfo is None else parsed


def _job_type(value: object) -> JobType | None:
    parts = [part for raw in collapse(value).split(",") if (part := fold(raw))]
    found = {_JOB_TYPES[part] for part in parts if part in _JOB_TYPES}
    # "İşçi" next to "Sürekli İşçi" is the same job, said less precisely.
    if found & {JobType.surekli_isci, JobType.gecici_isci}:
        found.discard(JobType.isci)
    return found.pop() if len(found) == 1 else None


def _web_address(value: object) -> str | None:
    # One character over the limit, so that a longer address is refused, not cut.
    address = collapse(value, URL_CHARS + 1)
    if len(address) > URL_CHARS:
        return None
    return address if re.fullmatch(r"https?://\S+", address) else None


def _application(detail: dict[str, Any]) -> tuple[list[ApplicationMethod], str | None]:
    if link := _web_address(detail.get("basvuruLinki")):
        host = re.sub(r"^https?://([^/:?#]*).*$", r"\1", link).lower()
        if host == "osym.gov.tr" or host.endswith(".osym.gov.tr"):
            method = ApplicationMethod.osym
        elif host.endswith(".iskur.gov.tr"):
            method = ApplicationMethod.iskur
        else:
            method = ApplicationMethod.kurum_sitesi
        return [method], link
    link = _web_address(detail.get("eDevletServisURL"))
    if link and str(detail.get("eDevletteGorunsun")) == "1":
        return [ApplicationMethod.kariyer_kapisi, ApplicationMethod.e_devlet], link
    return [], None


def _by_osym(methods: list[ApplicationMethod], kind: object, title: str) -> list[ApplicationMethod]:
    """A central placement is applied for through ÖSYM preferences, linked or not."""
    central = "merkezi yerlestirme" in fold(collapse(kind)) or (
        "osym merkezi yerlestirme" in fold(title)
    )
    if central and ApplicationMethod.osym not in methods:
        return [ApplicationMethod.osym, *methods]
    return methods


def _title(detail: dict[str, Any], institution: str) -> str:
    """The announcement title without the institution and unit it starts with."""
    full = collapse(detail.get("ilanBaslik"), TITLE_CHARS * 2)
    repeated = {fold(institution), fold(collapse(detail.get("birimAdi")))}
    parts = full.split(" - ")
    while len(parts) > 1 and fold(parts[0]) in repeated:
        parts.pop(0)
    return " - ".join(parts)[:TITLE_CHARS].rstrip()


def _position(row: dict[str, Any], number: int, job: str, fallback: str, room: int) -> Position:
    places = parse_places("")
    counts: list[int] = []
    rows = row.get("kontenjanList")
    for entry in rows if isinstance(rows, list) else []:
        if not isinstance(entry, dict):
            continue
        place = parse_places(collapse(entry.get("il"), PLACE_CHARS))
        places.provinces |= place.provinces
        places.districts |= place.districts
        places.nationwide |= place.nationwide
        if (count := count_of(entry.get("kontenjan"))) is not None:
            counts.append(count)
    places.unknown = not places.provinces and not places.nationwide
    text = clean_text(row.get("ilanMetni"), min(TEXT_CHARS, room))
    return Position(
        id=position_id(job, number),
        title=collapse(row.get("ilanBaslik")) or collapse(row.get("unvan")) or fallback,
        count=sum(counts) if counts else None,
        places=places,
        text=strip_bbcode(text).strip(),
        clauses=split_clauses(text, prefix=f"p{number}c"),
    )


def _home_province(institution: str) -> str | None:
    """The province a university or municipality is named after."""
    folded = fold(institution)
    if institution_type(institution) not in _LOCAL_TYPES:
        return None
    return next((n for n in provinces() if re.match(rf"{fold(n)}\b", folded)), None)


def _place_at_home(positions: list[Position], institution: str, texts: list[str]) -> list[Position]:
    """Read a local institution's "TÜRKİYE GENELİ" row as its own province.

    The site states it as the province of ads that open a post in one place.
    Anything that may name another workplace leaves the rows as stated.
    """
    home = _home_province(institution)
    if home is None or any(p.places.provinces - {home} for p in positions):
        return positions
    whole = fold(" ".join([*texts, *(f"{p.title} {p.text}" for p in positions)]))
    others = "|".join(fold(name) for name in provinces() if name != home)
    if parse_places(whole).nationwide or re.search(rf"\b(?:{others})\b", whole):
        return positions
    place = PlaceSet(provinces={home})
    return [
        p.model_copy(update={"places": place})
        if p.places.nationwide and not p.places.provinces
        else p
        for p in positions
    ]


def _positions(rows: list[Any], job: str, fallback: str, room: int) -> list[Position]:
    positions: list[Position] = []
    for row in rows[:POSITION_LIMIT]:
        if not isinstance(row, dict):
            continue
        try:
            position = _position(row, len(positions) + 1, job, fallback, room)
        except Exception:
            log.warning("Kariyer Kapısı: bir kadro satırı okunamadı")
            continue
        room -= len(position.text)
        positions.append(position)
    return positions


class KariyerKapisi:
    name = SourceName.kariyer_kapisi

    def __init__(self, client: PoliteClient) -> None:
        self._client = client
        self.skipped = 0  # records left out of the last listing

    async def list_refs(self) -> list[JobRef]:
        response = await self._client.request("GET", FEED_URL)
        try:
            root: Element = fromstring(response.content)
        except (ParseError, DefusedXmlException, ValueError) as error:
            raise SourceError("changed", "Kariyer Kapısı akışı okunamadı.") from error
        channel = root.find("channel")
        if root.tag != "rss" or channel is None:
            raise SourceError("changed", "Kariyer Kapısı akışı beklenen biçimde değil.")
        items = channel.findall("item")
        refs = []
        for item in items:
            try:
                ref = self._ref(item)
            except Exception:
                ref = None
            if ref is not None:
                refs.append(ref)
        self.skipped = len(items) - len(refs)
        if self.skipped:
            log.warning("Kariyer Kapısı: %d kayıt atlandı", self.skipped)
        if items and not refs:
            raise SourceError("changed", "Kariyer Kapısı akışındaki ilanlar tanınmadı.")
        return list({ref.key: ref for ref in refs}.values())

    def _ref(self, item: Element) -> JobRef | None:
        found = re.search(r"[?&]i=([0-9a-fA-F-]{36})\b", item.findtext("guid") or "")
        title = collapse(item.findtext("title"))
        if not found or not title:
            return None
        key = found[1].lower()
        stated = (item.findtext("pubDate") or "")[:PLACE_CHARS]
        published = None
        try:
            moment = parsedate_to_datetime(stated)
            if plausible(moment):
                published = moment.astimezone(ISTANBUL).date()
        except (ValueError, OverflowError):
            pass
        listing = [
            title,
            stated,
            collapse(item.findtext("category")),
            collapse(item.findtext("description")),
        ]
        return JobRef(
            key=key,
            title=title,
            url=PAGE_URL + key,
            published=published,
            fingerprint=hashlib.sha256(json.dumps(listing).encode()).hexdigest()[:16],
        )

    async def _ask(self, url: str, key: str) -> Any:
        response = await self._client.request("POST", url, json={"ilanGuid": key})
        return read_json(response.content)

    async def fetch(self, ref: JobRef) -> Job:
        try:
            key = str(UUID(ref.key))
        except ValueError as error:
            raise SourceError("changed", "Kariyer Kapısı ilan kimliği geçersiz.") from error
        detail = await self._ask(DETAIL_URL, key)
        rows = await self._ask(POSITIONS_URL, key)
        try:
            return self._job(ref, detail, rows)
        except SourceError:
            raise
        except Exception as error:
            raise SourceError("changed", "Kariyer Kapısı ilanı okunamadı.") from error

    def _job(self, ref: JobRef, detail: Any, rows: Any) -> Job:
        if not isinstance(detail, dict) or not isinstance(rows, list):
            raise SourceError("changed", "Kariyer Kapısı ilan yanıtı beklenen biçimde değil.")
        institution = collapse(detail.get("kurumAdi"), INSTITUTION_CHARS)
        title = _title(detail, institution)
        if not institution or not title or "ilanMetni" not in detail:
            raise SourceError("changed", "Kariyer Kapısı ilan yanıtında alanlar eksik.")

        job = job_id(self.name, ref.key)
        raw = clean_text(detail.get("ilanMetni"))
        text = strip_bbcode(raw).strip()
        methods, application_url = _application(detail)
        opens = _moment(detail.get("basTarih"))
        closes = _moment(detail.get("bitTarih"))
        # A bare date, or midnight, names the day and not the hour.
        time_known = closes is not None and closes.time() != time(0)
        if closes is not None and not time_known:
            closes = end_of_day(closes.date())

        positions = _positions(rows, job, title, JOB_TEXT_CHARS - len(text))
        positions = _place_at_home(positions, institution, [title, text])
        if not positions:
            positions = [
                Position(
                    id=position_id(job, 1),
                    title=title,
                    count=count_of(detail.get("kontenjan")),
                )
            ]
        return Job(
            id=job,
            source=self.name,
            source_key=ref.key,
            institution=institution,
            title=title,
            job_type=_job_type(detail.get("ilanTuru")),
            institution_type=institution_type(institution),
            application_methods=_by_osym(methods, detail.get("ilanTuru"), title),
            application_url=application_url,
            published=ref.published,
            opens_at=opens,
            closes_at=closes,
            close_time_known=time_known,
            official_url=PAGE_URL + ref.key,
            text=text,
            clauses=split_clauses(raw),
            positions=positions,
            cancelled=is_cancellation(title),
            text_status="ok" if text else "missing",
            fingerprint=ref.fingerprint,
        )
