"""Kariyer Kapısı: the public RSS feed lists, two JSON addresses give the detail."""

import hashlib
import json
import re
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
    Position,
    SourceName,
    job_id,
    position_id,
)
from ..places import parse_places
from ..text import fold, split_clauses, strip_bbcode
from .base import JobRef, SourceError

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


def collapse(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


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
    return "iptal" in folded and "kismi" not in folded and "duzeltme" not in folded


def end_of_day(day: date) -> datetime:
    return datetime.combine(day, time(23, 59, 59), ISTANBUL)


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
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
    address = collapse(value)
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


def _title(detail: dict[str, Any], institution: str) -> str:
    """The announcement title without the institution and unit it starts with."""
    full = collapse(detail.get("ilanBaslik"))
    repeated = {fold(institution), fold(collapse(detail.get("birimAdi")))}
    parts = full.split(" - ")
    while len(parts) > 1 and fold(parts[0]) in repeated:
        parts.pop(0)
    return " - ".join(parts)


def _position(row: dict[str, Any], number: int, job: str, fallback: str) -> Position:
    places = parse_places("")
    counts: list[int] = []
    rows = row.get("kontenjanList")
    for entry in rows if isinstance(rows, list) else []:
        if not isinstance(entry, dict):
            continue
        place = parse_places(collapse(entry.get("il")))
        places.provinces |= place.provinces
        places.districts |= place.districts
        places.nationwide |= place.nationwide
        if isinstance(count := entry.get("kontenjan"), int) and count > 0:
            counts.append(count)
    places.unknown = not places.provinces and not places.nationwide
    raw = row.get("ilanMetni")
    text = raw if isinstance(raw, str) else ""
    return Position(
        id=position_id(job, number),
        title=collapse(row.get("ilanBaslik")) or collapse(row.get("unvan")) or fallback,
        count=sum(counts) if counts else None,
        places=places,
        text=strip_bbcode(text).strip(),
        clauses=split_clauses(text, prefix=f"p{number}c"),
    )


class KariyerKapisi:
    name = SourceName.kariyer_kapisi

    def __init__(self, client: PoliteClient) -> None:
        self._client = client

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
        refs = [ref for item in items if (ref := self._ref(item)) is not None]
        if items and not refs:
            raise SourceError("changed", "Kariyer Kapısı akışındaki ilanlar tanınmadı.")
        return list({ref.key: ref for ref in refs}.values())

    def _ref(self, item: Element) -> JobRef | None:
        found = re.search(r"[?&]i=([0-9a-fA-F-]{36})\b", item.findtext("guid") or "")
        title = collapse(item.findtext("title"))
        if not found or not title:
            return None
        key = found[1].lower()
        stated = item.findtext("pubDate") or ""
        try:
            published = parsedate_to_datetime(stated).astimezone(ISTANBUL).date()
        except ValueError:
            published = None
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
        try:
            return response.json()
        except ValueError as error:
            raise SourceError("changed", "Kariyer Kapısı ilan yanıtı okunamadı.") from error

    async def fetch(self, ref: JobRef) -> Job:
        try:
            key = str(UUID(ref.key))
        except ValueError as error:
            raise SourceError("changed", "Kariyer Kapısı ilan kimliği geçersiz.") from error
        detail = await self._ask(DETAIL_URL, key)
        rows = await self._ask(POSITIONS_URL, key)
        if not isinstance(detail, dict) or not isinstance(rows, list):
            raise SourceError("changed", "Kariyer Kapısı ilan yanıtı beklenen biçimde değil.")
        institution = collapse(detail.get("kurumAdi"))
        title = _title(detail, institution)
        if not institution or not title or "ilanMetni" not in detail:
            raise SourceError("changed", "Kariyer Kapısı ilan yanıtında alanlar eksik.")

        job = job_id(self.name, ref.key)
        raw = detail.get("ilanMetni")
        raw = raw if isinstance(raw, str) else ""
        text = strip_bbcode(raw).strip()
        methods, application_url = _application(detail)
        opens = _moment(detail.get("basTarih"))
        closes = _moment(detail.get("bitTarih"))
        # A bare date, or midnight, names the day and not the hour.
        time_known = closes is not None and closes.time() != time(0)
        if closes is not None and not time_known:
            closes = end_of_day(closes.date())

        positions = [
            _position(row, number, job, title)
            for number, row in enumerate((r for r in rows if isinstance(r, dict)), 1)
        ]
        if not positions:
            count = detail.get("kontenjan")
            positions = [
                Position(
                    id=position_id(job, 1),
                    title=title,
                    count=count if isinstance(count, int) and count > 0 else None,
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
            application_methods=methods,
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
