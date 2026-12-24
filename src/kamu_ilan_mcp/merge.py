"""Join the same announcement from several sources and apply notices to it.

A wrong join hides a job, a missed one only shows it twice, so anything
uncertain stays separate.

A merged id is always the id of one source job, so ``Store.get_job`` finds it.
Tracking, seen ids and reviews saved under an older id are found again with
:func:`resolve_id`.

A cancellation or extension that fits no single job comes out on its own, as a
``MergedJob`` whose primary is also listed in ``notices``.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date

from .models import ISTANBUL, Conflict, Job, JobType, MergedJob, SourceName
from .places import parse_places
from .store import Store
from .text import fold

_PRIORITY = {SourceName.kariyer_kapisi: 0, SourceName.sbb: 1, SourceName.kamu_ik: 2}

# --- institutions ------------------------------------------------------------

_ABBREVIATIONS = {
    "tcdd": "devlet demiryollari",
    "sydv": "sosyal yardimlasma ve dayanisma vakfi",
    "odtu": "orta dogu teknik universitesi",
    "teias": "turkiye elektrik iletim as",
    "dhmi": "devlet hava meydanlari isletmesi",
    "tuik": "turkiye istatistik kurumu",
    "msb": "milli savunma bakanligi",
}
_SPELLED_OUT = (
    ("anonim sirketi", "as"),
    ("belediyesi", "belediye"),
    ("belediye baskanligi", "belediye"),
)
_OFFICE_SUFFIXES = (
    " genel mudurlugu",
    " rektorlugu",
    " baskanligi",
    " isletmesi",
)
_PARENTHESES = re.compile(r"\(([^)]*)\)")


def _institution(name: str) -> tuple[str, frozenset[str]]:
    """Comparable name and the province written in brackets, if any."""
    provinces: set[str] = set()
    for inside in _PARENTHESES.findall(name):
        provinces |= parse_places(inside).provinces
    text = fold(_PARENTHESES.sub(" ", name))
    text = re.sub(r"\bt\s?\.\s?c\b\.?|\ba\s?\.\s?s\b\.?", lambda m: _short(m[0]), text)
    words = " ".join(re.findall(r"[a-z0-9]+", text))
    words = " ".join(_ABBREVIATIONS.get(word, word) for word in words.split())
    for long, short in _SPELLED_OUT:
        words = re.sub(rf"\b{long}\b", short, words)
    words = re.sub(r"^(?:tc |turkiye cumhuriyeti |cumhurbaskanligi (?=.+ ))+", "", words)
    stripped = True
    while stripped:
        stripped = False
        for suffix in _OFFICE_SUFFIXES:
            if words.endswith(suffix) and len(words) > len(suffix):
                words = words.removesuffix(suffix)
                stripped = True
    return words, frozenset(provinces)


def _short(abbreviation: str) -> str:
    return " tc " if abbreviation.startswith("t") else " as "


# --- what an announcement is for ---------------------------------------------

_NOT_COUNTS = re.compile(
    r"\d{1,2}[./]\d{1,2}[./]\d{2,4}"  # dates
    r"|\b(?:19|20)\d\d(?:\s?[/\-]\s?\d{1,4})?\b"  # years and terms: 2026/2
    r"|\b4\s?/?\s?[abcd]\b"  # 657 4/B
    r"|\b\d+\s+sayili\b"
    r"|\b\d+\s*\.(?!\d)"  # ordinals
)
_COUNT = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{3})+|\d+)(?![\w])")

_FACULTY = re.compile(r"ogretim uyesi|profesor|docent|\bdr\b.{0,6}\buyesi")
_ACADEMIC_STAFF = re.compile(r"ogretim (?:elemani|gorevlisi)|arastirma gorevlisi")
_KINDS = {
    "surekli": re.compile(r"\bsurekli isci"),
    "gecici": re.compile(r"\bgecici (?:\w+ )?(?:isci|personel)"),
    "sozlesmeli": re.compile(r"\bsozlesmeli"),
    "memur": re.compile(r"\bmemur"),
}
_JOB_KINDS = {
    JobType.surekli_isci: "surekli",
    JobType.gecici_isci: "gecici",
    JobType.sozlesmeli: "sozlesmeli",
    JobType.memur: "memur",
}
# Words that say nothing about the occupation, compared by their first letters.
_STEM = 5
_GENERIC = {
    word[:_STEM]
    for word in (  # noqa: SIM905
        "adayi adet aliyor alim alimi alinacak alacak alacaktir atama bakanligi baskanligi "
        "belediye birim bunyesinde dair donem duyurusu eleman enstitusu fakulte genel giris "
        "gorev gorevlisi hakkinda iliskin ilan ilani isci istihdam kadro kamu kanun kapsaminda "
        "kisi kisilik kurum kurumu madde memur merkez merkezi mudurlugu personel rektorlugu "
        "sayili sinav sinavi sozlesmeli surekli gecici sure temini universitesi uzere "
        "yapilacak yardimci yarisma yerlestirme yili destek hizmet hizmetleri "
        "iptal uzatim uzatma edildi edilmistir duzeltme mahkeme karari istinaden tasra teskilati"
    ).split()
}


@dataclass(frozen=True)
class _Facts:
    job: Job
    institution: str
    named_provinces: frozenset[str]
    provinces: frozenset[str]
    closes_on: date | None
    count: int | None
    academic: frozenset[str]
    kinds: frozenset[str]
    occupations: frozenset[str]


def _title_count(title: str) -> int | None:
    found = _COUNT.findall(_NOT_COUNTS.sub(" ", fold(title)))
    return int(found[0].replace(".", "")) if len(found) == 1 else None


def _facts(job: Job) -> _Facts:
    institution, named = _institution(job.institution)
    provinces: set[str] = set(named)
    for position in job.positions:
        provinces |= position.places.provinces

    counts = [p.count for p in job.positions]
    stated = [c for c in counts if c]
    count = sum(stated) if stated and len(stated) == len(counts) else _title_count(job.title)

    title = fold(job.title)
    positions = [fold(p.title) for p in job.positions]
    names = " | ".join([title, *positions])
    # Kamu İK titles are generated sentences; only its post names say what they are.
    wording = " | ".join(positions) if job.source == SourceName.kamu_ik else names
    academic = {
        name
        for name, pattern in (("faculty", _FACULTY), ("staff", _ACADEMIC_STAFF))
        if pattern.search(names)
    }
    kinds = {name for name, pattern in _KINDS.items() if pattern.search(title)}
    if job.job_type in _JOB_KINDS:
        kinds.add(_JOB_KINDS[job.job_type])

    own_name = set(fold(job.institution).split()) | set(institution.split())
    skip = _GENERIC | {word[:_STEM] for word in own_name}
    occupations = {
        word[:_STEM] for word in re.findall(r"[a-z]{3,}", wording) if word[:_STEM] not in skip
    }
    return _Facts(
        job=job,
        institution=institution,
        named_provinces=named,
        provinces=frozenset(provinces),
        closes_on=None if job.closes_at is None else job.closes_at.astimezone(ISTANBUL).date(),
        count=count,
        academic=frozenset(academic),
        kinds=frozenset(kinds),
        occupations=frozenset(occupations),
    )


def _same_employer(a: _Facts, b: _Facts) -> bool:
    if a.institution != b.institution:
        return False
    if a.named_provinces and b.named_provinces and not a.named_provinces & b.named_provinces:
        return False
    return not (a.provinces and b.provinces and not a.provinces & b.provinces)


def _contradicts(a: _Facts, b: _Facts) -> bool:
    return _differ(a, b) or _other_occupations(a, b)


def _other_occupations(a: _Facts, b: _Facts) -> bool:
    return bool(a.occupations and b.occupations and not a.occupations & b.occupations)


def _differ(a: _Facts, b: _Facts) -> bool:
    """Disagreement on anything firmer than wording."""
    if a.count is not None and b.count is not None and a.count != b.count:
        return True
    if a.academic and b.academic and a.academic != b.academic:
        return True
    return bool(a.kinds and b.kinds and not a.kinds & b.kinds)


def _fits(a: _Facts, b: _Facts) -> bool:
    """Enough agreement to call two sources' records one announcement."""
    if a.closes_on is None or a.closes_on != b.closes_on:
        return False
    if not _same_employer(a, b) or _contradicts(a, b):
        return False
    if a.count is None or b.count is None:
        return bool(a.occupations & b.occupations) or bool(a.academic & b.academic)
    return True


# --- grouping ----------------------------------------------------------------


@dataclass
class _Group:
    ids: list[str]  # ids this group has been known by
    members: list[_Facts] = field(default_factory=list)
    notices: list[Job] = field(default_factory=list)

    @property
    def sources(self) -> set[SourceName]:
        return {m.job.source for m in self.members}


def _notice_kind(job: Job) -> str | None:
    title = fold(job.title)
    if "iptal" in title:
        return "cancel"
    if "sure uzat" in title:
        return "extension"
    return None


def resolve_chain(ident: str, aliases: Mapping[str, str]) -> str:
    seen = {ident}
    while (target := aliases.get(ident)) is not None and target not in seen:
        ident = target
        seen.add(ident)
    return ident


def _clash(parts: list[_Group]) -> bool:
    """Whether joined groups would hold two records of a source or ones that disagree."""
    members = [m for part in parts for m in part.members]
    if len({m.job.source for m in members}) != len(members):
        return True
    for n, a in enumerate(parts):
        for b in parts[n + 1 :]:
            for x in a.members:
                for y in b.members:
                    if _differ(x, y) or not _same_employer(x, y):
                        return True
                    # Different wording is fine when a third record agrees with both.
                    if _other_occupations(x, y) and not any(
                        x.occupations & m.occupations and y.occupations & m.occupations
                        for m in members
                    ):
                        return True
    return False


def _same_wording(parts: list[_Group]) -> bool:
    """Positive evidence, beyond the count, that the records are one announcement."""
    return all(
        any(x.occupations & y.occupations for x in a.members for y in b.members)
        for n, a in enumerate(parts)
        for b in parts[n + 1 :]
    )


def _join(groups: list[_Group]) -> list[_Group]:
    """Join groups that are each other's only possible partner in that source."""
    partners: list[dict[SourceName, list[int]]] = [{} for _ in groups]
    # Only records of one employer and closing day can fit; closed jobs pile up.
    buckets: dict[tuple[str, date], list[int]] = {}
    for i, group in enumerate(groups):
        for member in group.members:
            if member.closes_on is not None:
                bucket = buckets.setdefault((member.institution, member.closes_on), [])
                if i not in bucket:
                    bucket.append(i)
    for i, a in enumerate(groups):
        near = {
            j
            for m in a.members
            if m.closes_on is not None
            for j in buckets[m.institution, m.closes_on]
        }
        for j in sorted(near):
            b = groups[j]
            if j <= i or a.sources & b.sources:
                continue
            if any(_fits(x, y) for x in a.members for y in b.members):
                for source in b.sources:
                    partners[i].setdefault(source, []).append(j)
                for source in a.sources:
                    partners[j].setdefault(source, []).append(i)

    # A group with a rival for one of its sources keeps to itself for that source.
    links: list[set[int]] = [set() for _ in groups]
    for i, found in enumerate(partners):
        for candidates in found.values():
            if len(candidates) != 1:
                continue
            j = candidates[0]
            if all(partners[j][source] == [i] for source in groups[i].sources):
                links[i].add(j)
                links[j].add(i)

    joined: list[_Group] = []
    done: set[int] = set()
    for start in range(len(groups)):
        if start in done:
            continue
        component, waiting = [], [start]
        done.add(start)
        while waiting:
            current = waiting.pop()
            component.append(current)
            for other in links[current] - done:
                done.add(other)
                waiting.append(other)
        parts = [groups[i] for i in sorted(component)]
        if len(parts) > 1 and _clash(parts):
            # A supplementary record that disagrees must not split the official ones.
            official = [p for p in parts if SourceName.kamu_ik not in p.sources]
            if 1 < len(official) < len(parts) and not _clash(official) and _same_wording(official):
                joined.extend(p for p in parts if p not in official)
                parts = official
            else:
                joined.extend(parts)
                continue
        ids = [ident for part in parts for ident in part.ids]
        joined.append(_Group(ids, [m for part in parts for m in part.members]))
    return joined


def _may_refer_to(notice: _Facts, group: _Group, kind: str) -> bool:
    for member in group.members:
        job = member.job
        if not _same_employer(notice, member):
            return False
        if notice.job.published and job.published and job.published > notice.job.published:
            return False
        if kind == "extension":
            # Still open when the extension came out, and not already past it.
            if member.closes_on is None or notice.closes_on is None:
                return False
            opened = notice.job.published
            if member.closes_on > notice.closes_on or (opened and member.closes_on < opened):
                return False
        # A cancellation repeats the application window of what it cancels.
        elif notice.closes_on and member.closes_on and notice.closes_on != member.closes_on:
            return False
    if any(_contradicts(notice, member) for member in group.members):
        return False
    if kind == "extension":
        return True
    # A cancellation also needs something that points at this very announcement.
    return any(
        (notice.count is not None and notice.count == member.count)
        or bool(notice.occupations & member.occupations)
        or bool(notice.academic & member.academic)
        or (notice.closes_on is not None and notice.closes_on == member.closes_on)
        for member in group.members
    ) and not (notice.count is not None and all(m.count is None for m in group.members))


# --- result ------------------------------------------------------------------


def _merged_id(group: _Group, order: Mapping[str, int], preferred: Collection[str]) -> str:
    """A preferred id if there is one, else the oldest.

    Only ids already in use compete: a saved merged id, or a job seen on its own.
    """
    return min(group.ids, key=lambda ident: (ident not in preferred, order.get(ident, -1), ident))


def _conflicts(primary: Job, others: list[_Facts], count: int | None) -> list[Conflict]:
    found = []
    for other in others:
        job = other.job
        if primary.closes_at and job.closes_at:
            same_day = primary.closes_at.astimezone(ISTANBUL).date() == other.closes_on
            both_timed = primary.close_time_known and job.close_time_known
            if not same_day or (both_timed and primary.closes_at != job.closes_at):
                found.append(
                    Conflict(
                        field="closes_at",
                        kept=primary.closes_at.isoformat(),
                        other=job.closes_at.isoformat(),
                        source=job.source,
                    )
                )
        if count is not None and other.count is not None and count != other.count:
            found.append(
                Conflict(field="count", kept=str(count), other=str(other.count), source=job.source)
            )
    return found


def _build(group: _Group, ident: str) -> MergedJob:
    ordered = sorted(group.members, key=lambda m: _PRIORITY[m.job.source])
    primary = ordered[0].job
    conflicts = _conflicts(primary, ordered[1:], ordered[0].count)
    cancelled = any(m.job.cancelled for m in ordered)
    for notice in group.notices:
        if _notice_kind(notice) == "cancel":
            cancelled = True
        elif notice.closes_at and primary.closes_at and notice.closes_at > primary.closes_at:
            conflicts.append(
                Conflict(
                    field="closes_at",
                    kept=notice.closes_at.isoformat(),
                    other=primary.closes_at.isoformat(),
                    source=primary.source,
                )
            )
            primary = primary.model_copy(
                update={
                    "closes_at": notice.closes_at,
                    "close_time_known": notice.close_time_known,
                }
            )
    return MergedJob(
        id=ident,
        primary=primary,
        sources=[m.job for m in ordered],
        conflicts=conflicts,
        cancelled=cancelled,
        notices=group.notices,
    )


def merge_jobs(
    jobs: list[Job],
    aliases: Mapping[str, str] | None = None,
    *,
    preferred: Collection[str] = (),
) -> list[MergedJob]:
    """Group ``jobs``, given oldest first.

    ``aliases`` maps a source job id to the merged id chosen earlier; jobs that
    share one stay together. ``preferred`` ids (tracked jobs) win when two known
    ids turn out to be one announcement.
    """
    aliases = aliases or {}
    order = {job.id: n for n, job in enumerate(jobs)}
    known: dict[str, _Group] = {}
    groups: list[_Group] = []
    notices: list[_Facts] = []
    targets = {resolve_chain(ident, aliases) for ident in aliases}
    for job in jobs:
        if _notice_kind(job):
            notices.append(_facts(job))
            continue
        root = resolve_chain(job.id, aliases)
        if root not in targets:
            groups.append(_Group([job.id], [_facts(job)]))
            continue
        if root not in known:
            known[root] = _Group([root])
            groups.append(known[root])
        known[root].members.append(_facts(job))

    groups = _join(groups)
    loose: list[Job] = []
    for notice in notices:
        kind = _notice_kind(notice.job) or ""
        found = [g for g in groups if _may_refer_to(notice, g, kind)]
        if len(found) == 1:
            found[0].notices.append(notice.job)
        else:
            loose.append(notice.job)

    merged = [_build(g, _merged_id(g, order, preferred)) for g in groups]
    merged.extend(MergedJob(id=job.id, primary=job, sources=[job], notices=[job]) for job in loose)
    return merged


# --- with the store ----------------------------------------------------------


def resolve_id(store: Store, ident: str) -> str:
    """The merged id an older id now belongs to."""
    seen = {ident}
    while (target := store.resolve_alias(ident)) not in seen:
        ident = target
        seen.add(ident)
    return ident


def merge_stored(store: Store, *, save: bool = True) -> list[MergedJob]:
    """Merge every stored job and remember which ids were joined.

    Pass ``save=False`` while a sync is running: a job that looks like the only
    candidate may get a rival a moment later, and a saved join is permanent.
    """
    jobs = store.list_jobs()
    aliases: dict[str, str] = {}
    waiting = [job.id for job in jobs]
    while waiting:
        ident = waiting.pop()
        target = store.resolve_alias(ident)
        if target != ident and ident not in aliases:
            aliases[ident] = target
            waiting.append(target)
    tracked = {resolve_chain(t.job_id, aliases) for t in store.list_tracking()}
    merged = merge_jobs(jobs, aliases, preferred=tracked)
    if save:
        for item in merged:
            for job in item.sources:
                # Only ids that are not yet joined to anything get a row, so the
                # store's "first alias stays" rule never blocks a later join.
                root = resolve_chain(job.id, aliases)
                if root != item.id:
                    store.save_alias(root, item.id)
    return merged
