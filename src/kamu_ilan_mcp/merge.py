"""Join the same announcement from several sources and apply notices to it.

A wrong join hides a job, a missed one only shows it twice, so anything
uncertain stays separate.

A merged id is always the id of one source job, so ``Store.get_job`` finds it.
Tracking, seen ids and reviews saved under an older id are found again with
:func:`resolve_id`.

A cancellation or extension that fits no single job comes out on its own, as a
``MergedJob`` whose primary is also listed in ``notices``; jobs it may concern
name it in ``related_notices``.

Kamu İK often lists one official announcement as several records; those are
joined when their counts add up to the official one. :func:`job_view` gives the
rows to show for a merged job.
"""

import logging
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cache

from pydantic import BaseModel, Field

from .models import (
    ISTANBUL,
    ApplicationMethod,
    Conflict,
    Job,
    JobType,
    MergedJob,
    Position,
    PositionDetails,
    SourceName,
)
from .notices import NoticeKind, keeps_open, notice_kind
from .places import parse_places, provinces
from .store import Store
from .text import fold

log = logging.getLogger(__name__)

_PRIORITY = {
    SourceName.osym: 0,  # the tables themselves; other sources only announce them
    SourceName.kariyer_kapisi: 1,
    SourceName.sbb: 2,
    SourceName.kamu_ik: 3,
}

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
_PARENTHESES = re.compile(r"\(([^()]*)\)")


def _institution(name: str) -> tuple[str, frozenset[str]]:
    """Comparable name and the province written in brackets or before it, if any."""
    provinces_found = set(parse_places("\n".join(_PARENTHESES.findall(name))).provinces)
    text = fold(_PARENTHESES.sub(" ", name))
    text = re.sub(r"\bt\s?\.\s?c\b\.?|\ba\s?\.\s?s\b\.?", lambda m: _short(m[0]), text)
    words = " ".join(re.findall(r"[a-z0-9]+", text))
    words = " ".join(_ABBREVIATIONS.get(word, word) for word in words.split())
    for long, short in _SPELLED_OUT:
        words = re.sub(rf"\b{long}\b", short, words)
    words = re.sub(r"^(?:tc |turkiye cumhuriyeti |cumhurbaskanligi (?=[^ ]+ ))+", "", words)
    # "Istanbul Buyuksehir Belediye Istanbul Su ... Idaresi" is the water authority.
    words = re.sub(r"^\w+ buyuksehir belediye (?=.+ idaresi$)", "", words)
    # "Antalya Akseki Belediye" is Akseki's, in Antalya.
    first, _, rest = words.partition(" ")
    if first in _province_names() and re.match(r"(?!buyuksehir )(\w+ )+belediye\b", rest):
        words = rest
        provinces_found.add(_province_names()[first])
    stripped = True
    while stripped:
        stripped = False
        for suffix in _OFFICE_SUFFIXES:
            if words.endswith(suffix) and len(words) > len(suffix):
                words = words.removesuffix(suffix)
                stripped = True
    return words, frozenset(provinces_found)


@cache
def _province_names() -> dict[str, str]:
    return {fold(name): name for name in provinces()}


def _sub_unit(a: str, b: str) -> bool:
    """One name is a ministry's unit and the other the ministry or the unit alone."""
    longer, shorter = sorted((a, b), key=len, reverse=True)
    found = re.match(r"(.+? bakanligi) (.+)$", longer)
    return found is not None and shorter in found.groups()


def _directorate_unit(a: Job, b: Job) -> bool:
    """One name is a general directorate and the other a unit that begins with it."""
    shorter, longer = sorted((fold(a.institution), fold(b.institution)), key=len)
    return shorter.endswith(" genel mudurlugu") and longer.startswith(f"{shorter} ")


def _short(abbreviation: str) -> str:
    return " tc " if abbreviation.startswith("t") else " as "


# --- what an announcement is for ---------------------------------------------

_NOT_COUNTS = re.compile(
    r"\d{1,2}[./]\d{1,2}[./]\d{2,4}"  # dates
    r"|\b(?:19|20)\d\d(?:\s?[/\-]\s?\d{1,4})?\b"  # years and terms: 2026/2
    r"|\b4\s?/?\s?[abcd]\b"  # 657 4/B
    r"|\b\d+\s+sayili\b"
    r"|(?<!\d)\d+\s*\.(?!\d)"  # ordinals
)
_COUNT = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{3})+|\d+)(?![\w])")

_FACULTY = re.compile(r"ogretim uyesi|profesor|docent|\bdr\b.{0,6}\buyesi")
_ACADEMIC_STAFF = re.compile(
    r"ogretim (?:elemani|gorevlisi)|arastirma gorevlisi|\bars\. ?gor|\bogr\. ?gor"
)
# "Ogretim elemani" is also used for faculty, so on its own it proves nothing.
_ANY_ACADEMIC = re.compile(r"ogretim elemani")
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
        "iptal kismi uzatim uzatma edildi edilmistir duzeltme mahkeme karari istinaden "
        "tasra teskilati "
        # Academic titles are compared as faculty or staff, not as occupations.
        "ogretim ogr uyesi uyeligi docent profesor doktor akademik arastirma ars gor"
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
    broad_academic: bool


def _title_count(title: str) -> int | None:
    found = _COUNT.findall(_NOT_COUNTS.sub(" ", fold(title)))
    if len(found) != 1 or len(found[0]) > 9:  # no announcement has so many posts
        return None
    return int(found[0].replace(".", ""))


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
        broad_academic=bool(_ANY_ACADEMIC.search(names)),
    )


def _same_employer(a: _Facts, b: _Facts) -> bool:
    return a.institution == b.institution and _same_area(a, b)


def _same_area(a: _Facts, b: _Facts) -> bool:
    if a.named_provinces and b.named_provinces and not a.named_provinces & b.named_provinces:
        return False
    return not (a.provinces and b.provinces and not a.provinces & b.provinces)


def _employers_fit(a: _Facts, b: _Facts) -> bool:
    """The same employer, or a ministry's unit with the same posts."""
    if _same_employer(a, b):
        return True
    return (
        (_sub_unit(a.institution, b.institution) or _directorate_unit(a.job, b.job))
        and _same_area(a, b)
        and a.count is not None
        and a.count == b.count
        and bool(a.occupations & b.occupations)
    )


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


_STATED_ROUND = re.compile(r"\b(20\d\d)\s?[/-]\s?(\d{1,2})\b")


def _announces(tables: _Facts, other: _Facts) -> bool:
    """An empty announcement of one institution's posts in ÖSYM's tables.

    Only the institution and the round may prove it: the round by its preference
    days, and by the title when the title names one.
    """
    job, round_ = other.job, tables.job.code_round
    if job.source != SourceName.kariyer_kapisi or job.text_status == "ok" or job.text:
        return False
    if ApplicationMethod.osym not in job.application_methods or round_ is None:
        return False
    if tables.institution != other.institution or not _same_area(tables, other):
        return False
    if tables.closes_on is None or tables.closes_on != other.closes_on:
        return False
    if tables.job.opens_at is None or job.opens_at is None:
        return False
    if job.opens_at.astimezone(ISTANBUL).date() < tables.job.opens_at.astimezone(ISTANBUL).date():
        return False
    return all(f"KPSS-{year}/{int(n)}" == round_ for year, n in _STATED_ROUND.findall(job.title))


def _fits(a: _Facts, b: _Facts) -> bool:
    """Enough agreement to call two sources' records one announcement."""
    if SourceName.osym in (a.job.source, b.job.source):
        return False  # joined by institution and round only, see _join_announcements
    if a.closes_on is None or a.closes_on != b.closes_on:
        return False
    if not _employers_fit(a, b) or _contradicts(a, b):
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


def _notice_kind(job: Job) -> NoticeKind | None:
    return notice_kind(job.title)


def notice_notes(merged: MergedJob) -> list[str]:
    """What to tell about partial cancellations and corrections of a listed job."""
    return [
        f"Kısmi iptal veya düzeltme duyurusu var: “{n.title[:120]}” {n.official_url}"
        for n in merged.notices
        if _notice_kind(n) == "partial"
    ]


def resolve_chain(ident: str, aliases: Mapping[str, str]) -> str:
    seen = {ident}
    while (target := aliases.get(ident)) is not None and target not in seen:
        ident = target
        seen.add(ident)
    return ident


def _same_title(a: _Group, b: _Group) -> bool:
    """One title is the other, at most with the institution written before it."""
    for x in a.members:
        for y in b.members:
            short, long = sorted(
                (" ".join(re.findall(r"[a-z0-9]+", fold(m.job.title))) for m in (x, y)), key=len
            )
            if len(short) >= 30 and (long == short or long.endswith(f" {short}")):
                return True
    return False


def _clash(parts: list[_Group]) -> bool:
    """Whether joined groups would hold two records of a source or ones that disagree."""
    members = [m for part in parts for m in part.members]
    if len({m.job.source for m in members}) != len(members):
        return True
    for n, a in enumerate(parts):
        for b in parts[n + 1 :]:
            for x in a.members:
                for y in b.members:
                    # Their links were checked; here names only have to be related.
                    if _differ(x, y) or not (_related_names(x, y) and _same_area(x, y)):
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
    # Only records closing the same day can fit; closed jobs pile up.
    buckets: dict[date, list[int]] = {}
    for i, group in enumerate(groups):
        for member in group.members:
            if member.closes_on is not None and i not in buckets.setdefault(member.closes_on, []):
                buckets[member.closes_on].append(i)
    for i, a in enumerate(groups):
        near = {j for m in a.members if m.closes_on is not None for j in buckets[m.closes_on]}
        for j in sorted(near):
            b = groups[j]
            if j <= i or a.sources & b.sources:
                continue
            if any(_fits(x, y) for x in a.members for y in b.members):
                for source in b.sources:
                    partners[i].setdefault(source, []).append(j)
                for source in a.sources:
                    partners[j].setdefault(source, []).append(i)

    # Official records that repeat each other's title word for word settle a tie.
    for i, found in enumerate(partners):
        for source, candidates in found.items():
            exact = [j for j in candidates if _same_title(groups[i], groups[j])]
            if len(candidates) > 1 and exact:
                found[source] = exact

    # A group with a rival for one of its sources keeps to itself for that source.
    links: list[set[int]] = [set() for _ in groups]
    for i, found in enumerate(partners):
        for candidates in found.values():
            if len(candidates) != 1:
                continue
            j = candidates[0]
            if all(partners[j].get(source) == [i] for source in groups[i].sources):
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


def _join_announcements(groups: list[_Group]) -> list[_Group]:
    """Give ÖSYM's table rows the announcement that only says they exist.

    Only one announcement per institution is taken: with two, neither is proven.
    """
    tables = [g for g in groups if SourceName.osym in g.sources]
    alone = [g for g in groups if len(g.members) == 1 and SourceName.osym not in g.sources]
    taken: set[int] = set()
    for table in tables:
        found = [g for g in alone if _announces(table.members[0], g.members[0])]
        if len(found) == 1 and id(found[0]) not in taken:
            table.ids += found[0].ids
            table.members += found[0].members
            table.notices += found[0].notices
            taken.add(id(found[0]))
    return [g for g in groups if id(g) not in taken]


def _can_be_part(group: _Group, part: _Facts) -> bool:
    for member in group.members:
        if member.closes_on is None or member.closes_on != part.closes_on:
            return False
        if not _same_employer(member, part):
            return False
        if member.academic and part.academic and member.academic != part.academic:
            return False
        if member.kinds and part.kinds and not member.kinds & part.kinds:
            return False
    named = frozenset().union(*(m.occupations for m in group.members))
    return not (named and part.occupations and not named & part.occupations)


def _join_parts(groups: list[_Group]) -> list[_Group]:
    """Give an official announcement the Kamu İK records it was split into.

    All records that could belong to it are taken, never a picked subset, and only
    when their counts add up and none of them could belong elsewhere.
    """
    # An announcement that states no count cannot be told apart by one, so it
    # neither receives parts nor stands in the way.
    official = [
        g
        for g in groups
        if not g.sources & {SourceName.kamu_ik, SourceName.osym}
        and any(m.count is not None for m in g.members)
    ]
    loose = [g for g in groups if g.sources == {SourceName.kamu_ik} and len(g.members) == 1]
    owners = [[g for g in official if _can_be_part(g, part.members[0])] for part in loose]
    taken: set[int] = set()
    for group in official:
        head = min(
            (m for m in group.members if m.count is not None),
            key=lambda m: _PRIORITY[m.job.source],
        )
        mine = [i for i, found in enumerate(owners) if any(g is group for g in found)]
        counts = [loose[i].members[0].count for i in mine]
        if (
            len(mine) < 2
            or any(len(owners[i]) != 1 for i in mine)
            or any(c is None for c in counts)
            or sum(c or 0 for c in counts) != head.count
        ):
            continue
        for i in mine:
            group.ids += loose[i].ids
            group.members += loose[i].members
            taken.add(id(loose[i]))
    return [g for g in groups if id(g) not in taken]


def _may_refer_to(notice: _Facts, group: _Group, kind: NoticeKind) -> bool:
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
    if kind == "partial":
        # It names a share of the posts, so its count says nothing.
        return not any(_other_occupations(notice, member) for member in group.members)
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


# --- what could not be proven ------------------------------------------------


def _proven_apart(a: _Facts, b: _Facts) -> bool:
    """Different province, or faculty posts against research and teaching posts."""
    if not _same_area(a, b):
        return True
    if a.broad_academic or b.broad_academic:
        return False
    return bool(a.academic and b.academic and not a.academic & b.academic)


def _related_names(a: _Facts, b: _Facts) -> bool:
    if a.institution == b.institution or _sub_unit(a.institution, b.institution):
        return True
    return _directorate_unit(a.job, b.job)


def _mark_possible_duplicates(merged: list[MergedJob], groups: list[_Group]) -> None:
    by_day: dict[date, list[int]] = {}
    for i, group in enumerate(groups):
        for day in {m.closes_on for m in group.members if m.closes_on is not None}:
            by_day.setdefault(day, []).append(i)
    pairs: set[tuple[int, int]] = set()
    for same_day in by_day.values():
        for n, i in enumerate(same_day):
            for j in same_day[n + 1 :]:
                a, b = groups[i], groups[j]
                if a.sources & b.sources:
                    continue
                if any(
                    x.closes_on == y.closes_on and _related_names(x, y) and not _proven_apart(x, y)
                    for x in a.members
                    for y in b.members
                ):
                    pairs.add((i, j))
    for i, j in sorted(pairs):
        merged[i].possible_duplicates.append(merged[j].id)
        merged[j].possible_duplicates.append(merged[i].id)


def _may_concern(notice: _Facts, job: _Facts) -> bool:
    """Whether an unattached notice could be about this job."""
    if not _related_names(notice, job) or _proven_apart(notice, job):
        return False
    said_on, published = notice.job.published, job.job.published
    if said_on and published and published > said_on:
        return False
    if said_on and job.closes_on and job.closes_on < said_on:
        return False
    extension = _notice_kind(notice.job) == "extension"
    return not (
        extension and job.closes_on and notice.closes_on and job.closes_on > notice.closes_on
    )


# --- result ------------------------------------------------------------------


def _merged_id(group: _Group, order: Mapping[str, int], preferred: Collection[str]) -> str:
    """A preferred id if there is one, else the oldest.

    Only ids already in use compete: a saved merged id, or a job seen on its own.
    """
    return min(group.ids, key=lambda ident: (ident not in preferred, order.get(ident, -1), ident))


def _types_differ(kept: JobType, other: JobType) -> bool:
    """Two stated job types; "worker" alone fits either kind of worker."""
    if kept == other:
        return False
    workers = {JobType.surekli_isci, JobType.gecici_isci}
    return not (JobType.isci in (kept, other) and {kept, other} & workers)


def _conflicts(primary: Job, others: list[_Facts], count: int | None) -> list[Conflict]:
    found = []
    # Parts of a split announcement each state their own share of the count.
    if sum(o.job.source == SourceName.kamu_ik for o in others) > 1:
        count = None
    for other in others:
        job = other.job
        kept, stated = primary.job_type, job.job_type
        if kept and stated and _types_differ(kept, stated):
            found.append(
                Conflict(field="job_type", kept=kept.value, other=stated.value, source=job.source)
            )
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
        # An hour only the other source states: the listing runs to midnight, say so.
        if primary.closes_at and job.closes_at and job.close_time_known:
            closes = job.closes_at.astimezone(ISTANBUL)
            unstated = not primary.close_time_known and (closes.hour, closes.minute) < (23, 59)
            if unstated and primary.closes_at.astimezone(ISTANBUL).date() == closes.date():
                found.append(
                    Conflict(
                        field="close_time", kept=None, other=closes.isoformat(), source=job.source
                    )
                )
        if count is not None and other.count is not None and count != other.count:
            found.append(
                Conflict(field="count", kept=str(count), other=str(other.count), source=job.source)
            )
    return found


def _build(group: _Group, ident: str) -> MergedJob:
    ordered = sorted(group.members, key=lambda m: (m.job.missing, _PRIORITY[m.job.source]))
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
    stated = (c.other for c in conflicts if c.field == "close_time" and c.other)
    # An extension moves the day; an hour stated for the old one does not follow.
    hours = [
        hour
        for hour in map(datetime.fromisoformat, stated)
        if primary.closes_at and hour.date() == primary.closes_at.astimezone(ISTANBUL).date()
    ]
    if hours:
        primary = primary.model_copy(update={"hour_elsewhere": min(hours)})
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
    jobs = [
        job.model_copy(update={"cancelled": False})
        if job.cancelled and keeps_open(job.title)
        else job
        for job in jobs
    ]
    facts: dict[str, _Facts] = {}
    for job in jobs:
        try:
            facts[job.id] = _facts(job)
        except Exception as error:  # one bad record must not lose the rest
            log.warning("Bir kayıt işlenemedi (%s)", type(error).__name__)
    if skipped := len(jobs) - len(facts):
        log.warning("%d kayıt okunamadığı için atlandı.", skipped)
        jobs = [job for job in jobs if job.id in facts]
    order = {job.id: n for n, job in enumerate(jobs)}
    known: dict[str, _Group] = {}
    groups: list[_Group] = []
    notices: list[_Facts] = []
    targets = {resolve_chain(ident, aliases) for ident in aliases}
    for job in jobs:
        if _notice_kind(job):
            notices.append(facts[job.id])
            continue
        root = resolve_chain(job.id, aliases)
        if root not in targets:
            groups.append(_Group([job.id], [facts[job.id]]))
            continue
        if root not in known:
            known[root] = _Group([root])
            groups.append(known[root])
        known[root].members.append(facts[job.id])

    groups = _join_announcements(_join_parts(_join(groups)))
    loose: list[Job] = []
    own: list[Job] = []  # partial cancellations listed as jobs of their own
    for notice in notices:
        kind = _notice_kind(notice.job) or "cancel"
        found = [g for g in groups if _may_refer_to(notice, g, kind)]
        if len(found) == 1:
            found[0].notices.append(notice.job)
        elif kind == "partial":
            own.append(notice.job)
        else:
            loose.append(notice.job)
    groups += [_Group([job.id], [facts[job.id]]) for job in own]

    merged = [_build(g, _merged_id(g, order, preferred)) for g in groups]
    _mark_possible_duplicates(merged, groups)
    for job in [*loose, *own]:
        notice = facts[job.id]
        for item, group in zip(merged, groups, strict=True):
            if job.id != item.id and any(_may_concern(notice, member) for member in group.members):
                item.related_notices.append(job.id)
    for job in loose:
        # A followed announcement that became its own cancellation must say so.
        cancelled = _notice_kind(job) == "cancel" and job.id in preferred
        merged.append(
            MergedJob(id=job.id, primary=job, sources=[job], notices=[job], cancelled=cancelled)
        )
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

    A saved join is permanent, so none is saved until every switched-on source
    has been read once. Pass ``save=False`` also while a sync is running: a job
    that looks like the only candidate may get a rival a moment later.
    """
    stored = store.list_jobs(include_missing=True)
    aliases: dict[str, str] = {}
    waiting = [job.id for job in stored]
    while waiting:
        ident = waiting.pop()
        target = store.resolve_alias(ident)
        if target != ident and ident not in aliases:
            aliases[ident] = target
            waiting.append(target)
    followed = store.followed_ids()
    tracked = followed | {resolve_chain(ident, aliases) for ident in followed}
    # A known cancellation is permanent: notices and followed jobs that left their
    # listing still take part. Nothing else that is missing does.
    listed = {(job.source, resolve_chain(job.id, aliases)) for job in stored if not job.missing}

    def takes_part(job: Job) -> bool:
        if not job.missing or _notice_kind(job):
            return True
        root = resolve_chain(job.id, aliases)
        # A record replaced by a newer one of the same source has nothing to add.
        return (job.id in tracked or root in tracked) and (job.source, root) not in listed

    jobs = [job for job in stored if takes_part(job)]
    merged = merge_jobs(jobs, aliases, preferred=tracked)
    if save and store.all_sources_read():
        for item in merged:
            for job in item.sources:
                # Only ids that are not yet joined to anything get a row, so the
                # store's "first alias stays" rule never blocks a later join.
                root = resolve_chain(job.id, aliases)
                if root != item.id:
                    store.save_alias(root, item.id)
    return _listed(merged)


def _listed(merged: list[MergedJob]) -> list[MergedJob]:
    """Without the jobs that only take part to keep a cancellation known."""
    kept = [m for m in merged if m.cancelled or m.notices or not all(j.missing for j in m.sources)]
    ids = {m.id for m in kept}
    for item in kept:
        item.possible_duplicates = [i for i in item.possible_duplicates if i in ids]
    return kept


# --- rows to show ------------------------------------------------------------


class JobView(BaseModel):
    """A merged job with the rows to show and check.

    ``job`` is the official record. ``details_from`` names, by position id, the
    rows whose content (all or part) is not the official one.
    """

    job: Job
    positions: list[Position]
    details_from: dict[str, SourceName] = Field(default_factory=dict)


def _placeholder(job: Job) -> bool:
    """Whether the job's only row is the adapter's stand-in for the announcement."""
    if job.source == SourceName.sbb:
        return True
    if job.source != SourceName.kariyer_kapisi or len(job.positions) != 1:
        return False
    row = job.positions[0]
    return row.title == job.title and row.places.unknown and not row.clauses


# Words around a post's name that do not name it: head count, pay, working hours.
_TERMS = re.compile(
    r"\s*\((?=[^()]*(?:\d+ *kisi|(?:tam|yari|kismi) zamanli|brut|sozlesme ucret))[^()]*\)"
)
_LIST_NUMBER = re.compile(r"^(?:[a-z]\.\d+\.|[a-z]\d{2} *-|20\d\d[-/][\d/]+) *")
_HEADS = re.compile(r"\((\d+) *kisi\b")


def _bare_title(row: Position) -> str:
    return _TERMS.sub("", _LIST_NUMBER.sub("", fold(row.title))).strip()


def _heads(row: Position) -> int | None:
    if row.count is not None:
        return row.count
    found = _HEADS.search(fold(row.title))
    return int(found[1]) if found else None


def _same_rows(rows: list[Position], like: Position) -> list[Position]:
    name, count = _bare_title(like), _heads(like)
    return [
        row
        for row in rows
        if _bare_title(row) == name and (count is None or _heads(row) in (None, count))
    ]


def _fill(official: Position, other: Position) -> Position:
    """The official row with only its empty places and fields taken from ``other``."""
    update: dict[str, object] = {}
    empty_places = not (official.places.provinces or official.places.nationwide)
    if empty_places and (other.places.provinces or other.places.nationwide):
        update["places"] = other.places
    details = {
        name: getattr(other.structured, name)
        for name in PositionDetails.model_fields
        if (name != "provinces" or "places" in update)
        and getattr(official.structured, name) in (None, [])
        and getattr(other.structured, name) not in (None, [])
    }
    if details:
        update["structured"] = official.structured.model_copy(update=details)
    return official.model_copy(update=update) if update else official


def job_view(merged: MergedJob, *, exclude: Collection[SourceName] = ()) -> JobView:
    """The rows of a merged job; ``exclude`` names switched-off sources."""
    job = merged.primary
    extras = [
        j
        for j in merged.sources
        if j.source == SourceName.kamu_ik and not j.missing and j.source not in exclude
    ]
    rows = [row for extra in extras for row in extra.positions]
    if job.source == SourceName.kamu_ik:
        return JobView(job=job, positions=rows if len(extras) > 1 else job.positions)
    return _lend_job_type(_official_view(job, rows), extras)


def _lend_job_type(view: JobView, extras: list[Job]) -> JobView:
    """Where the official record states no job type, what Kamu İK agrees on."""
    stated = {extra.job_type for extra in extras if extra.job_type}
    if view.job.job_type or len(stated) != 1:
        return view
    kind = stated.pop()
    positions = [row.model_copy(update={"borrowed_job_type": kind}) for row in view.positions]
    borrowed = {row.id: SourceName.kamu_ik for row in positions}
    return view.model_copy(
        update={"positions": positions, "details_from": view.details_from | borrowed}
    )


def _official_view(job: Job, rows: list[Position]) -> JobView:
    """An official job's rows, completed by the Kamu İK ``rows``."""
    if not rows:
        return JobView(job=job, positions=job.positions)
    if _placeholder(job):
        if len({_bare_title(row) for row in rows}) == 1:
            rows = [row.model_copy(update={"sole_post": True}) for row in rows]
        return JobView(
            job=job, positions=rows, details_from={row.id: SourceName.kamu_ik for row in rows}
        )
    positions, details_from = [], {}
    for row in job.positions:
        found = _same_rows(rows, row)
        # Both sides must be unambiguous.
        if len(found) == 1 and len(_same_rows(job.positions, found[0])) == 1:
            filled = _fill(row, found[0])
            if filled != row:
                details_from[row.id] = SourceName.kamu_ik
            row = filled
        positions.append(row)
    return JobView(job=job, positions=positions, details_from=details_from)


def find_position(
    store: Store, position_id: str, *, exclude: Collection[SourceName] = ()
) -> tuple[JobView, Position] | None:
    """The view and row for any position id ever shown, also one from before a merge."""
    ident = position_id.rpartition("#")[0]
    raw = store.get_job(ident) if ident else None
    own = next((p for p in raw.positions if p.id == position_id), None) if raw else None
    if raw is None or own is None:
        return None
    merged = merge_stored(store, save=False)
    root = resolve_id(store, ident)
    owner = next((m for m in merged if any(j.id == ident for j in [*m.sources, *m.notices])), None)
    owner = owner or next((m for m in merged if m.id == root), None)
    unavailable = raw.source == SourceName.kamu_ik and (raw.missing or raw.source in exclude)
    if owner is None:
        if raw.source in exclude:
            return None
        owner = MergedJob(id=raw.id, primary=raw, sources=[raw], cancelled=raw.cancelled)
    view = job_view(owner, exclude=exclude)
    if unavailable and view.job.source != SourceName.kamu_ik:
        # Its rows are gone; only an official announcement with one row can stand in.
        return (view, view.positions[0]) if len(view.positions) == 1 else None
    if unavailable and raw.source in exclude:
        return None
    for row in view.positions:
        if row.id == position_id:
            return view, row
    # That row is no longer shown. Judging its stored copy would leave out what
    # the shown rows add (an age limit, say), so only the shown row may stand in.
    found = _same_rows(view.positions, own)
    if len(found) != 1:
        found = view.positions
    return (view, found[0]) if len(found) == 1 else None
