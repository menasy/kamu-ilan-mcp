"""Editable goal filters.

Each filter answers "match", "no_match" or "unknown" for one position. A listing
that does not state a fact is never treated as failing it silently: it is
counted in ``FilterResult.unknown_counts``.

``FilterResult.removed_by_filter`` holds, per filter id, the number of positions
that only this filter removes, i.e. what dropping it would bring back.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from difflib import SequenceMatcher
from functools import cached_property
from typing import Literal

from .conditions import extract
from .models import (
    ISTANBUL,
    Candidate,
    Condition,
    ConditionKind,
    Filter,
    FilterResult,
    Goal,
    Job,
    JobType,
    OptionCount,
    Position,
    SourceName,
    Status,
)
from .text import fold

Match = Literal["match", "no_match", "unknown"]


@dataclass
class _View:
    job: Job
    position: Position
    sources: list[SourceName] = field(default_factory=list)
    status: Status | None = None

    @cached_property
    def conditions(self) -> list[Condition]:
        return extract(self.job, self.position)

    @property
    def body(self) -> str:
        """The position's own wording; an SBB announcement is the position's wording."""
        whole = self.job.source == SourceName.sbb
        return self.position.text or (self.job.text if whole else "")

    def of(self, kind: ConditionKind) -> list[Condition]:
        return [c for c in self.conditions if c.kind == kind]

    def options(self, kind: ConditionKind) -> list[str]:
        return [option for c in self.of(kind) for option in c.value.options]


def _decide(known: bool, hit: bool) -> Match:
    if not known:
        return "unknown"
    return "match" if hit else "no_match"


def _one_of(values: Iterable[str], wanted: list[str]) -> Match:
    have = {fold(v) for v in values}
    return _decide(bool(have), bool(have & {fold(w) for w in wanted}))


def _number(text: str) -> float | None:
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return None


def _day(text: str) -> date | None:
    for form in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text.strip(), form).date()
        except ValueError:
            continue
    return None


def _compare(have: float | date | None, f: Filter, parse: Callable[[str], object]) -> Match:
    wanted = [v for v in (parse(x) for x in f.values) if v is not None]
    if have is None or not wanted:
        return "unknown"
    if f.op == "gte":
        return _decide(True, any(have >= v for v in wanted))  # type: ignore[operator]
    if f.op == "lte":
        return _decide(True, any(have <= v for v in wanted))  # type: ignore[operator]
    return _decide(True, have in wanted)


_YES = frozenset({"evet", "true", "var", "gerekli"})
_NO = frozenset({"hayir", "false", "yok", "gerekmez", "kpsssiz", "girmeyen_puani_sayilir"})


def _yes_no(required: bool | None, f: Filter) -> Match:
    wanted = {fold(v) for v in f.values}
    if required is None or not wanted & (_YES | _NO):
        return "unknown"
    return _decide(True, bool(wanted & (_YES if required else _NO)))


# --- Fields ------------------------------------------------------------------


def _places(stated: set[str], view: _View, f: Filter) -> Match:
    wanted = {fold(v) for v in f.values}
    have = {fold(v) for v in stated}
    # "Not Ankara" keeps a position that is also open somewhere else.
    if have and (have <= wanted if f.effect == "exclude" else have & wanted):
        return "match"
    open_ended = view.position.places.nationwide or view.position.places.unknown
    return _decide(bool(have) and not open_ended, False)


def _province(view: _View, f: Filter) -> Match:
    return _places(view.position.places.provinces, view, f)


def _district(view: _View, f: Filter) -> Match:
    return _places(view.position.places.districts, view, f)


def _institution(view: _View, f: Filter) -> Match:
    name = fold(view.job.institution)
    return _decide(bool(name), any(fold(v) in name for v in f.values))


def _institution_type(view: _View, f: Filter) -> Match:
    kind = view.job.institution_type
    return _one_of([kind.value] if kind else [], f.values)


_ROLE_WORDS = frozenset(
    {
        "gorevlisi",
        "isci",
        "iscisi",
        "personeli",
        "personel",
        "isi",
        "isleri",
        "elemani",
        "eleman",
        "alimi",
        "ve",
        "hizmetleri",
        "hizmet",
    }
)
_WIDE_TITLE_WORDS = _ROLE_WORDS | {
    "destek",
    "hizmetli",
    "beden",
    "genel",
    "surekli",
    "sozlesmeli",
    "kadrosu",
    "pozisyonu",
    "yardimci",
    "gecici",
}


def _stem(word: str) -> str:
    # temizlik -> temizliği
    pattern = re.escape(word[:-1]) + "[kg]" if word.endswith("k") else re.escape(word)
    return rf"\b{pattern}" + (r"\b" if len(word) < 4 else "")


def _occupation(view: _View, f: Filter) -> Match:
    title = fold(view.position.title)
    text = fold(view.body)
    words = re.findall(r"[a-z]+", title)
    whole = view.job.source == SourceName.sbb  # one "position" for the whole announcement
    wide = whole or all(w in _WIDE_TITLE_WORDS for w in words)
    mentioned = False
    for value in f.values:
        wanted = re.findall(r"[a-z]+", fold(value))
        stems = [_stem(w) for w in wanted if w not in _ROLE_WORDS] or [_stem(w) for w in wanted]
        if not stems:
            continue
        if all(re.search(s, title) for s in stems):
            return "match"
        mentioned = mentioned or all(re.search(s, text) for s in stems)
    if wide and mentioned:
        return "match"
    if whole:
        return _decide(bool(text), False)
    return _decide(not wide, False)


def _department(view: _View, f: Filter) -> Match:
    stated = [fold(x) for x in view.position.structured.departments]
    stated += view.options(ConditionKind.department)
    wanted = [fold(v) for v in f.values]
    if stated:
        return _decide(True, any(w in s for w in wanted for s in stated))
    text = fold(view.body)
    return _decide(any(w in text for w in wanted), True)


def _education(view: _View, f: Filter) -> Match:
    stated = view.position.structured.education
    levels = [stated] if stated else []
    levels = levels or [x for c in view.of(ConditionKind.education) for x in c.value.levels]
    return _one_of([x.value for x in levels], f.values)


def _job_type(view: _View, f: Filter) -> Match:
    have = view.job.job_type
    if have is None:
        return "unknown"
    workers = {JobType.surekli_isci, JobType.gecici_isci}
    wanted = {fold(v) for v in f.values}
    if have.value in wanted or (have in workers and "isci" in wanted):
        return "match"
    if have == JobType.isci and wanted & {w.value for w in workers}:
        return "unknown"
    return "no_match"


def _kpss_requirement(view: _View) -> bool | None:
    stated = view.position.structured.kpss_requirement
    if stated in ("gerekli", "gerekmez", "girmeyen_puani_sayilir"):
        return stated == "gerekli"
    found = view.of(ConditionKind.kpss)
    return not any(c.value.not_mandatory for c in found) if found else None


def _kpss_type(view: _View, f: Filter) -> Match:
    if _kpss_requirement(view) is False:
        return "no_match"
    have = view.position.structured.kpss_types or view.options(ConditionKind.kpss)
    return _one_of(have, f.values)


def _kpss_floor(view: _View) -> float | None:
    stated = view.position.structured.kpss_min
    if stated is not None:
        return stated
    for c in view.of(ConditionKind.kpss):
        if c.value.minimum is not None:
            return c.value.minimum
    return 0 if _kpss_requirement(view) is False else None


def _kpss_min(view: _View, f: Filter) -> Match:
    return _compare(_kpss_floor(view), f, _number)


def _kpss_required(view: _View, f: Filter) -> Match:
    return _yes_no(_kpss_requirement(view), f)


def _count(view: _View, f: Filter) -> Match:
    return _compare(view.position.count, f, _number)


def _published(view: _View, f: Filter) -> Match:
    return _compare(view.job.published, f, _day)


def _deadline(view: _View, f: Filter) -> Match:
    closes = view.job.closes_at
    return _compare(closes.astimezone(ISTANBUL).date() if closes else None, f, _day)


def _application_method(view: _View, f: Filter) -> Match:
    return _one_of([m.value for m in view.job.application_methods], f.values)


def _residence(view: _View, f: Filter) -> Match:
    stated = view.position.structured.residence
    have = [fold(stated)] if stated else []
    have += [fold(x) for x in view.options(ConditionKind.residence)]
    return _decide(bool(have), any(fold(v) in h for v in f.values for h in have))


def _age_limits(view: _View) -> tuple[float | None, float | None]:
    details = view.position.structured
    minimum: float | None = details.age_min
    maximum: float | None = details.age_max
    for c in view.of(ConditionKind.age):
        minimum = c.value.minimum if minimum is None else minimum
        maximum = c.value.maximum if maximum is None else maximum
    return minimum, maximum


def _age(view: _View, f: Filter) -> Match:
    """ "is 30": open to a 30 year old. "gte"/"lte": compares the upper age limit."""
    minimum, maximum = _age_limits(view)
    if f.op in ("gte", "lte"):
        return _compare(maximum, f, _number)
    ages = [v for v in map(_number, f.values) if v is not None]
    results = []
    for age in ages:
        if (minimum is not None and age < minimum) or (maximum is not None and age > maximum):
            results.append("no_match")
        elif maximum is None or age == maximum:
            results.append("unknown")
        else:
            return "match"
    return "unknown" if not results or "unknown" in results else "no_match"


def _gender(view: _View, f: Filter) -> Match:
    stated = view.position.structured.gender
    return _one_of([stated] if stated else view.options(ConditionKind.gender), f.values)


def _licence(view: _View, f: Filter) -> Match:
    have = view.position.structured.licences or view.options(ConditionKind.licence)
    if "*" in have:
        return "match"
    return _one_of(have, f.values)


def _experience(view: _View, f: Filter) -> Match:
    details = view.position.structured
    years = details.experience_years
    if years is None:
        found = [c.value.minimum for c in view.of(ConditionKind.experience)]
        years = next((y for y in found if y is not None), None)
    if years is None and details.experience_required is False:
        years = 0
    required = True if years else details.experience_required
    if {fold(v) for v in f.values} & (_YES | _NO):
        return _yes_no(False if years == 0 else required, f)
    return _compare(years, f, _number)


def _language(view: _View, f: Filter) -> Match:
    score = view.position.structured.language_min
    if score is None:
        found = [c.value.minimum for c in view.of(ConditionKind.language)]
        score = next((s for s in found if s is not None), None)
    return _compare(score, f, _number)


def _ales(view: _View, f: Filter) -> Match:
    stated = view.position.structured.ales
    found = view.of(ConditionKind.ales)
    required = stated.required if stated else (True if found else None)
    if {fold(v) for v in f.values} & (_YES | _NO):
        return _yes_no(required, f)
    score = stated.min_score if stated else next((c.value.minimum for c in found), None)
    return _compare(score, f, _number)


def _military(view: _View, f: Filter) -> Match:
    stated = view.position.structured.military or view.of(ConditionKind.military)
    return _yes_no(True if stated else None, f)


def _durations(view: _View) -> list[str]:
    stated = view.position.structured.duration
    if stated:
        return [stated]
    by_type = {JobType.surekli_isci: "daimi", JobType.gecici_isci: "gecici"}
    job_type = view.job.job_type
    return [by_type[job_type]] if job_type in by_type else []


def _duration(view: _View, f: Filter) -> Match:
    return _one_of(_durations(view), ["daimi" if fold(v) == "surekli" else v for v in f.values])


def _quota_type(view: _View, f: Filter) -> Match:
    stated = view.position.structured.quota_type
    return _one_of([stated] if stated else view.options(ConditionKind.quota_type), f.values)


_STATUS_NAMES = {
    "uygun": Status.eligible,
    "uygun olabilir": Status.maybe,
    "uygun degil": Status.not_eligible,
} | {s.value: s for s in Status}


def _status(view: _View, f: Filter) -> Match:
    wanted = {_STATUS_NAMES.get(fold(v)) for v in f.values}
    return _decide(view.status is not None, view.status in wanted)


def _source(view: _View, f: Filter) -> Match:
    return _one_of([s.value for s in view.sources or [view.job.source]], f.values)


def _text(view: _View, f: Filter) -> Match:
    job, position = view.job, view.position
    haystack = fold(" ".join((job.title, position.title, job.text, position.text)))
    if any(fold(v) in haystack for v in f.values):
        return "match"
    read = job.text_status == "ok" and bool(job.text or position.text)
    return _decide(read, False)


FIELDS: dict[str, Callable[[_View, Filter], Match]] = {
    "province": _province,
    "district": _district,
    "institution": _institution,
    "institution_type": _institution_type,
    "occupation": _occupation,
    "department": _department,
    "education": _education,
    "job_type": _job_type,
    "kpss_type": _kpss_type,
    "kpss_min": _kpss_min,
    "kpss_required": _kpss_required,
    "count": _count,
    "published": _published,
    "deadline": _deadline,
    "application_method": _application_method,
    "residence": _residence,
    "age": _age,
    "gender": _gender,
    "licence": _licence,
    "experience": _experience,
    "language": _language,
    "ales": _ales,
    "military": _military,
    "duration": _duration,
    "quota_type": _quota_type,
    "status": _status,
    "source": _source,
    "text": _text,
}


def _evaluate(f: Filter, view: _View) -> Match:
    evaluator = FIELDS.get(f.field)
    return evaluator(view, f) if evaluator else "unknown"


def match_filter(f: Filter, job: Job, position: Position) -> Match:
    """ "status" is always unknown here; apply_filters reads it from the candidate."""
    return _evaluate(f, _View(job, position))


def apply_filters(goal: Goal, candidates: list[Candidate]) -> FilterResult:
    """An unsupported saved field removes nothing and is counted as unknown."""
    result = FilterResult()
    unknown: Counter[str] = Counter()
    removed: Counter[str] = Counter()
    active = [f for f in goal.filters if f.active]
    for candidate in candidates:
        view = _View(candidate.job, candidate.position, candidate.sources, candidate.status)
        failed: list[Filter] = []
        unclear: list[str] = []
        apart = False
        hits = 0
        for f in active:
            outcome = _evaluate(f, view)
            if f.field not in FIELDS:
                unclear.append(f.field)
            elif f.effect == "prefer":
                hits += outcome == "match"
            elif f.effect == "exclude":
                if outcome == "match":
                    failed.append(f)
                elif outcome == "unknown":
                    unclear.append(f.field)
            elif f.field == "province" and outcome == "unknown" and not f.include_unknown:
                apart = True
            else:
                if outcome == "unknown":
                    unclear.append(f.field)
                if outcome != "match" and not (outcome == "unknown" and f.include_unknown):
                    failed.append(f)

        others = {f.field for f in failed}
        unknown.update(name for name in set(unclear) if not others - {name})
        if failed:
            if len(failed) == 1 and not apart:
                removed[failed[0].id] += 1
            continue
        if hits:
            result.prefer_hits[candidate.position.id] = hits
        if not apart:
            result.kept.append(candidate)
        elif candidate.position.places.nationwide:
            result.nationwide.append(candidate)
        else:
            result.unknown_place.append(candidate)
    result.unknown_counts = dict(unknown)
    result.removed_by_filter = dict(removed)
    return result


# --- Options -----------------------------------------------------------------

_OPTIONS: dict[str, Callable[[_View], Iterable[str]]] = {
    "province": lambda v: v.position.places.provinces,
    "district": lambda v: v.position.places.districts,
    "institution": lambda v: [v.job.institution],
    "institution_type": lambda v: [v.job.institution_type.value] if v.job.institution_type else [],
    "occupation": lambda v: [v.position.title],
    "department": lambda v: v.position.structured.departments,
    "education": lambda v: (
        [v.position.structured.education.value]
        if v.position.structured.education
        else [x.value for c in v.of(ConditionKind.education) for x in c.value.levels]
    ),
    "job_type": lambda v: [v.job.job_type.value] if v.job.job_type else [],
    "kpss_type": lambda v: v.position.structured.kpss_types or v.options(ConditionKind.kpss),
    "application_method": lambda v: [m.value for m in v.job.application_methods],
    "residence": lambda v: (
        [v.position.structured.residence]
        if v.position.structured.residence
        else v.options(ConditionKind.residence)
    ),
    "gender": lambda v: (
        [v.position.structured.gender]
        if v.position.structured.gender
        else v.options(ConditionKind.gender)
    ),
    "licence": lambda v: v.position.structured.licences or v.options(ConditionKind.licence),
    "duration": _durations,
    "quota_type": lambda v: (
        [v.position.structured.quota_type]
        if v.position.structured.quota_type
        else v.options(ConditionKind.quota_type)
    ),
    "source": lambda v: [v.job.source.value],
}

_CLOSE_ENOUGH = 0.6


def filter_options(field: str, query: str | None, jobs: list[Job]) -> list[OptionCount]:
    """Values that open jobs really have, with job counts; the closest to ``query`` first.

    Numbers, dates, free text and yes/no fields have no list of values.
    """
    read = _OPTIONS.get(field)
    if read is None:
        return []
    counts: Counter[str] = Counter()
    for job in jobs:
        if job.cancelled or job.missing:
            continue
        counts.update({value for p in job.positions for value in read(_View(job, p)) if value})

    wanted = fold(query or "")
    scored = []
    for value, count in counts.items():
        score = 1.0
        if wanted:
            have = fold(value)
            if wanted not in have:
                score = SequenceMatcher(None, wanted, have).ratio()
        if score >= _CLOSE_ENOUGH:
            scored.append((-score, -count, fold(value), value, count))
    return [OptionCount(value=value, count=count) for *_, value, count in sorted(scored)]
