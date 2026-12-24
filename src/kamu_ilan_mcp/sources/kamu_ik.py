"""Kamu İK: one public JSON index, used as a supplementary source.

It gives structured fields and no announcement text, so every job has
``text_status="missing"``. The index is not a documented API: anything it does
not state in a recognised form is left unset.
"""

import hashlib
import json
import re
from collections.abc import Callable
from datetime import date, datetime, time
from typing import Any

from ..http import PoliteClient
from ..models import (
    ISTANBUL,
    AlesRequirement,
    ApplicationMethod,
    EducationLevel,
    InstitutionType,
    Job,
    JobType,
    PlaceSet,
    Position,
    PositionDetails,
    SourceName,
    job_id,
    position_id,
)
from ..places import parse_places
from ..text import fold
from .base import JobRef, SourceError
from .kariyer_kapisi import collapse, end_of_day

SITE = "https://www.kamuik.com"
INDEX_URL = f"{SITE}/veri/kadro-indeks.json"


class KamuIkRef(JobRef):
    record: dict[str, Any]
    provinces: dict[str, str]  # slug -> name
    districts: dict[str, str]
    departments: dict[str, str]
    closes_at: datetime | None = None
    close_time_known: bool = False


# --- Reading values that may be anything -------------------------------------


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return float(value)


def _whole(value: object) -> int | None:
    number = _number(value)
    return int(number) if number is not None and number.is_integer() else None


def _one_of(value: object, choices: dict[str, Any]) -> Any:
    return choices.get(value) if isinstance(value, str) else None


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value if (text := collapse(item))]


def _labels(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): collapse(label) for key, label in value.items() if collapse(label)}


def _day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _closing(record: dict[str, Any]) -> tuple[datetime | None, bool]:
    day = _day(record.get("bit"))
    if day is None:
        return None, False
    try:
        hour = time.fromisoformat(collapse(record.get("sa")))
    except ValueError:
        return end_of_day(day), False
    if hour == time(0):
        return end_of_day(day), False
    return datetime.combine(day, hour.replace(tzinfo=None), ISTANBUL), True


# --- Positions ---------------------------------------------------------------


def _places(row: dict[str, Any], ref: KamuIkRef) -> PlaceSet:
    places = PlaceSet()
    for slug in _strings(row.get("il")):
        places.provinces |= parse_places(ref.provinces.get(slug, slug)).provinces
    district = ref.districts.get(collapse(row.get("ic")))
    if district and places.provinces:
        places.districts.add(district)
    if not places.provinces:
        places.nationwide = fold(collapse(ref.record.get("yer"))) == "turkiye geneli"
        places.unknown = not places.nationwide
    return places


def _details(row: dict[str, Any], ref: KamuIkRef, places: PlaceSet) -> PositionDetails:
    ales = None
    if row.get("al") == 1:
        ales = AlesRequirement(
            required=True, min_score=_number(row.get("ap")), types=_strings(row.get("at"))
        )
    same = {name: name for name in ("gerekli", "gerekmez", "girmeyen_puani_sayilir")}
    same |= {name: name for name in ("belirtilmemis", "belirsiz")}
    return PositionDetails(
        provinces=sorted(places.provinces),
        education=_one_of(row.get("e"), {level.value: level for level in EducationLevel}),
        kpss_requirement=_one_of(row.get("kp"), same),
        kpss_types=[name.upper() for name in _strings(row.get("pt"))],
        kpss_min=_number(row.get("tb")),
        age_min=_whole(row.get("ya")),
        age_max=_whole(row.get("yu")),
        gender=_one_of(row.get("c"), {"kadin": "female", "erkek": "male"}),
        licences=[name.upper() for name in _strings(row.get("eh"))],
        experience_required=True if row.get("dg") == 1 else None,
        experience_years=_number(row.get("dy")),
        residence=collapse(row.get("ikr")) or None,
        departments=[ref.departments[s] for s in _strings(row.get("b")) if s in ref.departments],
        language_min=_number(row.get("yd")) or None,
        ales=ales,
        military=_one_of(row.get("as"), {"tamam": "tamam", "tecil": "tecil"}),
        duration=_one_of(row.get("cs"), {"d": "daimi", "g": "gecici"}),
        quota_type=_one_of(row.get("ok"), {"engelli": "engelli", "eski_hukumlu": "eski_hukumlu"}),
    )


def _rows(record: dict[str, Any]) -> list[dict[str, Any]]:
    rows = record.get("kd")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _title(record: dict[str, Any]) -> str:
    """The position names; the site's own headline only when there are none."""
    names = dict.fromkeys(name for row in _rows(record) if (name := collapse(row.get("u"))))
    return ", ".join(names) or collapse(record.get("bk")) or collapse(record.get("b"))


class KamuIK:
    name = SourceName.kamu_ik

    def __init__(
        self,
        client: PoliteClient,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(ISTANBUL),
    ) -> None:
        self._client = client
        self._clock = clock
        self._validators: dict[str, str] = {}
        self._index: dict[str, Any] | None = None

    async def _read_index(self) -> dict[str, Any]:
        response = await self._client.request("GET", INDEX_URL, headers=self._validators)
        if response.status_code == 304:
            if self._index is None:
                raise SourceError("changed", "Kamu İK boş yanıt verdi.")
            return self._index
        try:
            index = response.json()
        except ValueError as error:
            raise SourceError("changed", "Kamu İK listesi okunamadı.") from error
        if not isinstance(index, dict) or not isinstance(index.get("ilanlar"), list):
            raise SourceError("changed", "Kamu İK listesi beklenen biçimde değil.")
        self._index = index
        self._validators = {
            sent: value
            for received, sent in (
                ("etag", "If-None-Match"),
                ("last-modified", "If-Modified-Since"),
            )
            if (value := response.headers.get(received))
        }
        return index

    async def list_refs(self) -> list[JobRef]:
        index = await self._read_index()
        labels = {
            "provinces": _labels(index.get("iller")),
            "districts": _labels(index.get("ilceler")),
            "departments": _labels(index.get("bolumler")),
        }
        now = self._clock()
        refs: dict[str, KamuIkRef] = {}
        recognised = 0
        for record in index["ilanlar"]:
            ref = self._ref(record, labels)
            if ref is None:
                continue
            recognised += 1
            if ref.closes_at is None or ref.closes_at >= now:
                refs[ref.key] = ref
        if index["ilanlar"] and not recognised:
            raise SourceError("changed", "Kamu İK listesindeki ilanlar tanınmadı.")
        return list(refs.values())

    def _ref(self, record: object, labels: dict[str, dict[str, str]]) -> KamuIkRef | None:
        if not isinstance(record, dict):
            return None
        key = collapse(record.get("id"))
        path = collapse(record.get("y"))
        title = _title(record)
        if not key or not title or not collapse(record.get("k")):
            return None
        if not re.fullmatch(r"/(?!/)[^\s\\]*", path):
            return None
        canonical = json.dumps(record, sort_keys=True, ensure_ascii=False)
        closes_at, close_time_known = _closing(record)
        return KamuIkRef(
            key=key,
            title=title,
            url=SITE + path,
            published=_day(record.get("yay")),
            fingerprint=hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()[:16],
            record=record,
            closes_at=closes_at,
            close_time_known=close_time_known,
            **labels,
        )

    async def fetch(self, ref: JobRef) -> Job:
        """Build the job from the listed record; no further request is made."""
        if not isinstance(ref, KamuIkRef):
            raise TypeError("KamuIK.fetch needs a ref from KamuIK.list_refs")
        record = ref.record
        job = job_id(self.name, ref.key)
        positions = []
        for number, row in enumerate(_rows(record) or [{}], 1):
            places = _places(row, ref)
            count = _whole(row.get("a"))
            positions.append(
                Position(
                    id=position_id(job, number),
                    title=collapse(row.get("u")) or ref.title,
                    count=count or None,
                    places=places,
                    structured=_details(row, ref, places),
                )
            )
        methods = dict.fromkeys(
            _one_of(code, {m.value: m for m in ApplicationMethod}) or ApplicationMethod.diger
            for code in _strings(record.get("yol"))
        )
        return Job(
            id=job,
            source=self.name,
            source_key=ref.key,
            institution=collapse(record.get("k")),
            title=ref.title,
            job_type=_one_of(record.get("t"), {t.value: t for t in JobType}),
            institution_type=_one_of(record.get("kt"), {t.value: t for t in InstitutionType}),
            application_methods=list(methods),
            published=ref.published,
            closes_at=ref.closes_at,
            close_time_known=ref.close_time_known,
            official_url=ref.url,
            positions=positions,
            text_status="missing",
            fingerprint=ref.fingerprint,
        )
