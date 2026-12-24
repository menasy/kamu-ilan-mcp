"""Kamu İK: one public JSON index, used as a supplementary source.

It gives structured fields and no announcement text, so every job has
``text_status="missing"``. The index is not a documented API: anything it does
not state in a recognised form is left unset.
"""

import hashlib
import json
import logging
import math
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
    upper,
)
from ..places import parse_places
from ..text import fold
from .base import JobRef, SourceError
from .kariyer_kapisi import (
    INSTITUTION_CHARS,
    PLACE_CHARS,
    POSITION_LIMIT,
    TITLE_CHARS,
    collapse,
    count_of,
    end_of_day,
    plausible,
    read_json,
)

SITE = "https://www.kamuik.com"
INDEX_URL = f"{SITE}/veri/kadro-indeks.json"
LABEL_CHARS = 300
LIST_LIMIT = 200

# An id and a path reach the user's output, so both are taken only in a plain form.
_KEY = re.compile(r"[\w-]{1,64}")
_PATH = re.compile(r"/(?!/)[A-Za-z0-9._~/%-]{0,300}")

log = logging.getLogger(__name__)


class KamuIkRef(JobRef):
    record: dict[str, Any]
    provinces: dict[str, str]  # slug -> name
    districts: dict[str, str]
    departments: dict[str, str]
    closes_at: datetime | None = None
    close_time_known: bool = False


# --- Reading values that may be anything -------------------------------------


def _number(value: object, highest: float = 100) -> float | None:
    """A score or a number of years; anything outside 0..``highest`` is not stated."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return float(value) if 0 <= value <= highest else None


def _age(value: object) -> int | None:
    number = _number(value)
    if number is None or not number.is_integer() or not 14 <= number <= 80:
        return None
    return int(number)


def _one_of(value: object, choices: dict[str, Any]) -> Any:
    return choices.get(value) if isinstance(value, str) else None


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value[:LIST_LIMIT] if (text := collapse(item, LABEL_CHARS))]


def _labels(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        collapse(str(key)): text
        for key, label in value.items()
        if (text := collapse(label, PLACE_CHARS))
    }


def _day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if plausible(day) else None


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
        kpss_types=[upper(name) for name in _strings(row.get("pt"))],
        kpss_min=_number(row.get("tb")),
        age_min=_age(row.get("ya")),
        age_max=_age(row.get("yu")),
        gender=_one_of(row.get("c"), {"kadin": "female", "erkek": "male"}),
        licences=[upper(name) for name in _strings(row.get("eh"))],
        experience_required=True if row.get("dg") == 1 else None,
        experience_years=_number(row.get("dy"), 60),
        residence=collapse(row.get("ikr"), LABEL_CHARS) or None,
        departments=[ref.departments[s] for s in _strings(row.get("b")) if s in ref.departments],
        language_min=_number(row.get("yd")) or None,
        ales=ales,
        military=_one_of(row.get("as"), {"tamam": "tamam", "tecil": "tecil"}),
        duration=_one_of(row.get("cs"), {"d": "daimi", "g": "gecici"}),
        quota_type=_one_of(row.get("ok"), {"engelli": "engelli", "eski_hukumlu": "eski_hukumlu"}),
    )


def _rows(record: dict[str, Any]) -> list[dict[str, Any]]:
    rows = record.get("kd")
    if not isinstance(rows, list):
        return []
    return [row for row in rows[:POSITION_LIMIT] if isinstance(row, dict)]


def _joined(names: list[str]) -> str:
    """All names, or as many whole ones as fit and how many are left."""
    title = ", ".join(names)
    shown = len(names)
    while len(title) > TITLE_CHARS and shown > 1:
        shown -= 1
        title = f"{', '.join(names[:shown])} ve {len(names) - shown} kadro daha"
    return title[:TITLE_CHARS]


def _title(record: dict[str, Any]) -> str:
    """The position names; the site's own headline only when there are none."""
    names = dict.fromkeys(name for row in _rows(record) if (name := collapse(row.get("u"))))
    return _joined(list(names)) or collapse(record.get("bk")) or collapse(record.get("b"))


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
        self.skipped = 0  # records left out of the last listing

    async def _read_index(self) -> dict[str, Any]:
        response = await self._client.request("GET", INDEX_URL, headers=self._validators)
        if response.status_code == 304:
            if self._index is None:
                raise SourceError("changed", "Kamu İK boş yanıt verdi.")
            return self._index
        index = read_json(response.content)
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
        self.skipped = 0
        for record in index["ilanlar"]:
            try:
                ref = self._ref(record, labels)
            except Exception:
                ref = None
            if ref is None:
                self.skipped += 1
                continue
            recognised += 1
            if ref.closes_at is None or ref.closes_at >= now:
                refs[ref.key] = ref
        if self.skipped:
            log.warning("Kamu İK: %d kayıt atlandı", self.skipped)
        if index["ilanlar"] and not recognised:
            raise SourceError("changed", "Kamu İK listesindeki ilanlar tanınmadı.")
        return list(refs.values())

    def _ref(self, record: object, labels: dict[str, dict[str, str]]) -> KamuIkRef | None:
        if not isinstance(record, dict):
            return None
        key = record.get("id")
        path = record.get("y")
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            return None
        if not isinstance(path, str) or not _PATH.fullmatch(path):
            return None
        title = _title(record)
        if not title or not collapse(record.get("k")):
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
        try:
            return self._job(ref)
        except Exception as error:
            raise SourceError("changed", "Kamu İK ilanı okunamadı.") from error

    def _job(self, ref: KamuIkRef) -> Job:
        record = ref.record
        job = job_id(self.name, ref.key)
        positions = []
        for number, row in enumerate(_rows(record) or [{}], 1):
            places = _places(row, ref)
            positions.append(
                Position(
                    id=position_id(job, number),
                    title=collapse(row.get("u")) or ref.title,
                    count=count_of(row.get("a")),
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
            institution=collapse(record.get("k"), INSTITUTION_CHARS),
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
