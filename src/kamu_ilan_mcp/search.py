"""Goal search over the stored announcements, and changes to tracked ones.

Nothing here talks to a source. A merged job is one result item; expired,
cancelled and ignored jobs never appear, and whatever a filter cannot decide is
counted or listed in its own section instead of being dropped silently.
"""

import logging
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any, Literal

from .conditions import LEVEL_NAMES, check, education_code, extract
from .eligibility import (
    GUIDE_NOTES,
    clauses_to_review,
    diploma_choice,
    faculty_apart,
    final_status,
    load_review,
    unlisted_department,
)
from .explain import position_fit
from .filters import (
    apply_filters,
    closest_programmes,
    filter_notes,
    known_programmes,
    only_any_programme,
    takes_any_programme,
    unknown_programme,
)
from .fitting import (
    asked_levels,
    enlisted_rank,
    general_clauses,
    level_field,
    missing_documents,
    names_department,
    other_level,
    reserved_out,
    studied_for,
    title_asks_ales,
)
from .merge import JobView, job_view, merge_stored, resolve_id
from .models import (
    ISTANBUL,
    ApplicationMethod,
    Candidate,
    Clause,
    CodeBook,
    CodeFit,
    Condition,
    ConditionKind,
    EducationLevel,
    Eligibility,
    Filter,
    FilterResult,
    Goal,
    Job,
    MergedJob,
    Position,
    PositionResult,
    Profile,
    RestrictiveFilter,
    ReviewClauses,
    SearchGroup,
    SearchItem,
    SearchResult,
    SourceName,
    SourceStatus,
    Status,
    TrackedChange,
    TrackState,
    Verdict,
)
from .notices import about_an_ad, notice_kind
from .sanitize import safe_id, safe_link, short
from .store import Store
from .text import fold, programme_key

# The last four list what the profile keeps out of the others, by reason.
Section = Literal[
    "main",
    "nationwide",
    "unknown_place",
    "open_to_all",
    "unknown_deadline",
    "missing_document",
    "other_field",
    "lower_level",
    "not_eligible",
    "notices",
]

log = logging.getLogger(__name__)

MAX_LIMIT = 30
AD_HOC_NAME = "Bu arama"
_STATUS_RANK = {Status.eligible: 0, Status.maybe: 1, None: 1, Status.not_eligible: 2}
_FAR = datetime(9999, 1, 1, tzinfo=ISTANBUL)
UNDECIDED_SHOWN = 5
DROPPED_SECTIONS = {
    "notice": "notices",
    "document": "missing_document",
    "field": "other_field",
    "level": "lower_level",
    "quota": "not_eligible",
    "refused": "not_eligible",
}


# --- the stored jobs ---------------------------------------------------------


@dataclass(frozen=True)
class OpenJob:
    merged: MergedJob
    view: JobView
    sources: list[SourceName]
    ids: frozenset[str]  # every source job id this announcement has been known by

    @property
    def is_notice(self) -> bool:
        return self.merged.primary.id in {n.id for n in self.merged.notices}

    @property
    def not_an_ad(self) -> bool:
        """A cancellation, correction or result notice; an open extension is an item."""
        title = self.view.job.title
        return about_an_ad(title) or (self.is_notice and not self.is_extension)

    @property
    def is_extension(self) -> bool:
        """An extension notice attached to no announcement; its own item while open."""
        return self.is_notice and notice_kind(self.view.job.title) == "extension"


def load_jobs(store: Store, now: datetime, exclude: Collection[SourceName] = ()) -> list[OpenJob]:
    """Every merged record, notices included, without switched-off sources."""
    found = []
    for merged in merge_stored(store, save=not store.sync_running(now)):
        if merged.primary.source in exclude:
            continue
        found.append(
            OpenJob(
                merged=merged,
                view=job_view(merged, exclude=exclude),
                sources=[j.source for j in merged.sources if j.source not in exclude],
                ids=frozenset([merged.id, *(j.id for j in [*merged.sources, *merged.notices])]),
            )
        )
    return found


def resolved(store: Store, idents: Iterable[str]) -> set[str]:
    found = set(idents)
    return found | {resolve_id(store, ident) for ident in found}


def closing_moment(job: Job) -> datetime | None:
    """The last moment to apply; the end of the day when no hour is stated."""
    if job.closes_at is None:
        return None
    if job.hour_elsewhere is not None:
        return job.hour_elsewhere.astimezone(ISTANBUL)
    local = job.closes_at.astimezone(ISTANBUL)
    if job.close_time_known:
        return local
    return datetime.combine(local.date(), time(23, 59, 59), ISTANBUL)


def is_expired(job: Job, now: datetime) -> bool:
    closes = closing_moment(job)
    return closes is not None and closes < now


# --- one position ------------------------------------------------------------

EXTENSION_NOTE = "Bu bir süre uzatma duyurusu; şartlar ilk ilanda."


def partial_notes(merged: MergedJob) -> list[str]:
    """Partial cancellations and corrections of a listed job."""
    return [
        f"Kısmi iptal veya düzeltme duyurusu var: “{short(n.title, 120)}” "
        f"{safe_link(n.official_url)}"
        for n in merged.notices
        if n.id != merged.primary.id and notice_kind(n.title) == "partial"
    ][:3]


def related_notes(merged: MergedJob, jobs: dict[str, Job]) -> list[str]:
    """Unattached notices that may concern this job."""
    return [
        f"Uyarı: bu ilanla ilgili olabilecek bir duyuru var: “{short(notice.title, 80)}” "
        f"{safe_link(notice.official_url)}"
        for ident in merged.related_notices[:3]
        if (notice := jobs.get(ident))
    ]


def still_unknown(
    store: Store,
    job: Job,
    position: Position,
    profile: Profile,
    now: datetime,
    education_indexes: list[int] | None = None,
) -> list[str]:
    """What stays open besides the conditions that are not met.

    A rejection names only what failed; the same judgement with the failures
    set aside lists what is still not known.
    """
    checks = [
        c.model_copy(update={"verdict": Verdict.met}) if c.verdict == Verdict.not_met else c
        for c in check(extract(job, position), profile, now, education_indexes)
    ]
    review = load_review(store, job, position, profile, education_indexes)
    if review:
        answers = [
            a.model_copy(update={"verdict": Verdict.met}) if a.verdict == Verdict.not_met else a
            for a in review.answers
        ]
        review = review.model_copy(update={"answers": answers})
        # A sentence read as no condition leaves nothing unknown.
        none = {a.clause_id for a in answers if a.verdict == Verdict.not_a_condition}
        checks = [
            c.model_copy(update={"verdict": Verdict.met}) if c.condition.clause_id in none else c
            for c in checks
        ]
    found = final_status(job, position, profile, checks, review, education_indexes)
    if found.status != Status.maybe:
        return []
    return [r for r in found.reasons if r not in GUIDE_NOTES]


def capped(owner: OpenJob | None, found: Eligibility | None) -> Eligibility | None:
    """An extension notice does not carry the conditions, so it is never certain."""
    if owner and owner.is_extension and found and found.status == Status.eligible:
        return found.model_copy(update={"status": Status.maybe})
    return found


def evaluate(
    store: Store,
    job: Job,
    position: Position,
    profile: Profile,
    now: datetime,
    education_indexes: list[int] | None = None,
) -> Eligibility | None:
    """The status with whatever review still holds; None without a profile."""
    if profile == Profile():
        return None
    checks = check(extract(job, position), profile, now, education_indexes)
    review = load_review(store, job, position, profile, education_indexes)
    return final_status(job, position, profile, checks, review, education_indexes)


@dataclass
class ReviewState:
    clauses: ReviewClauses
    needed: list[Clause]  # still without an answer
    eligibility: Eligibility | None
    pending: bool  # saving a review could still change the status


def review_state(
    store: Store,
    job: Job,
    position: Position,
    profile: Profile,
    now: datetime,
    education_indexes: list[int] | None = None,
) -> ReviewState:
    """What is left for the AI; with no profile nothing can be answered."""
    checks = check(extract(job, position), profile, now, education_indexes)
    clauses = clauses_to_review(job, position, checks, female=profile.gender == "female")
    if profile == Profile():
        return ReviewState(clauses, clauses.review, None, False)
    review = load_review(store, job, position, profile, education_indexes)
    eligibility = final_status(job, position, profile, checks, review, education_indexes)
    if eligibility.status == Status.not_eligible and eligibility.decided_by == "server":
        return ReviewState(clauses, [], eligibility, False)
    answered = {a.clause_id for a in review.answers} if review else set()
    needed = [c for c in clauses.review if c.id not in answered]
    official = job.source != SourceName.kamu_ik and job.text_status == "ok"
    readable = official and bool(job.clauses or position.clauses)
    # A placement row has no announcement text beyond the sentences listed here.
    pending = bool(needed) or (review is None and readable and job.source != SourceName.osym)
    return ReviewState(clauses, needed, eligibility, pending)


def _open_to_all(
    job: Job, position: Position, conditions: list[Condition], levels: set[EducationLevel]
) -> bool:
    """Does the post clearly take any department of the person's level?"""
    if position.structured.departments:
        return False
    if any(c.kind == ConditionKind.department for c in conditions):
        return False
    stated = position.structured.education
    education = {stated} if stated else set()
    education |= {
        level for c in conditions if c.kind == ConditionKind.education for level in c.value.levels
    }
    if levels and education and not education & levels:
        return False
    if position.codes:  # the education codes of a row say which programmes it takes
        texts = (c.text for c in position.clauses if education_code(c.id.removeprefix("k")))
        return any("herhangi bir" in fold(text) for text in texts)
    # An empty department list or a silent text is "not stated", never "any department".
    asked = levels & education if levels and education else levels or education
    return takes_any_programme(job, position, asked or set(EducationLevel))


# --- goals -------------------------------------------------------------------


def with_temporary(goal: Goal, temporary: Sequence[Filter], add: bool = False) -> Goal:
    """This search only: a filter replaces the goal's filters of the same field and
    effect, or with ``add`` widens them; one without values drops every goal
    filter on its field."""
    if not temporary:
        return goal
    cleared = {f.field for f in temporary if not f.values}
    replaced = set() if add else {(f.field, f.effect) for f in temporary}
    kept = [
        f for f in goal.filters if f.field not in cleared and (f.field, f.effect) not in replaced
    ]
    given = [f for f in temporary if f.values]
    if add:
        return goal.model_copy(update={"filters": _widened(kept, given, saved=bool(goal.id))})
    return goal.model_copy(update={"filters": kept + given})


def _widened(kept: list[Filter], given: list[Filter], *, saved: bool) -> list[Filter]:
    """ "Also İzmir": more values for what the goal already asks. A saved goal that
    does not limit a field takes every value of it already and is left alone."""
    filters = list(kept)
    for f in given:
        if f.effect != "must":
            filters.append(f)
            continue
        same = [
            n for n, x in enumerate(kept) if x.active and x.field == f.field and x.effect == "must"
        ]
        if not same:
            if not saved:
                filters.append(f)
            continue
        old = filters[same[0]]
        if old.op == f.op == "in":
            values = list(dict.fromkeys([*old.values, *f.values]))
            filters[same[0]] = old.model_copy(update={"values": values})
        else:
            group = old.group or f"ek-{old.id}"
            filters[same[0]] = old.model_copy(update={"group": group})
            filters.append(f.model_copy(update={"group": group}))
    return filters


@dataclass
class _Entry:
    job: OpenJob
    positions: dict[str, int] = field(default_factory=dict)  # position id -> prefer hits
    goals: list[Goal] = field(default_factory=list)
    # position id -> its best verdict and the goal that gave it
    best: dict[str, tuple["_Judged", Goal]] = field(default_factory=dict)

    def add(self, position: str, hits: int, goal: Goal, judged: "_Judged") -> None:
        self.positions[position] = max(hits, self.positions.get(position, 0))
        if goal not in self.goals:
            self.goals.append(goal)
        held = self.best.get(position)
        if held is None or _preference(judged, goal) < _preference(*held):
            self.best[position] = (judged, goal)

    @property
    def blind(self) -> bool:
        """A placement announcement whose level nobody states."""
        return all(
            judged.placement_levels is not None
            and not asked_levels(judged.candidate.position, judged.conditions)
            for judged, _ in self.best.values()
        )

    def rank(self, position: str) -> int:
        return _STATUS_RANK[self.best[position][0].candidate.status]

    @property
    def head(self) -> Goal:
        """The goal the job is listed under: the one with its best verdict."""
        return min(self.best.values(), key=lambda held: _preference(*held))[1]


@dataclass
class _Judged:
    candidate: Candidate
    job: OpenJob
    eligibility: Eligibility | None
    conditions: list[Condition]
    missing: dict[str, str]  # reason -> the empty profile field it is about
    fit: CodeFit | None = None
    # A table filled with a KPSS score type the person does not have: which one.
    other_score: str | None = None
    unlisted: bool = False  # the department is in no list of the row's codes
    apart: bool = False  # the faculty is not listed, equivalents are accepted
    documents: frozenset[str] = frozenset()  # required, and not in the profile
    unread: bool = False  # sentences no one has read yet
    stated: bool = False  # the department is established, by the row or by a review
    ales_by_title: bool = False  # an academic post, and no ALES score
    # An ÖSYM placement announcement with no level of its own, and its twins' levels.
    placement_levels: frozenset[EducationLevel | None] | None = None
    closeness: int = 2  # how the ad speaks of the person's field, see ``_closeness``

    @property
    def full(self) -> bool:
        return bool(self.fit and self.fit.full)


_Bucket = dict[str, _Entry]
_Choice = tuple[int, ...] | None


def _preference(judged: _Judged, goal: Goal) -> tuple[int, bool, bool, bool, bool]:
    """Better status first; at the same status a score the person has, full codes,
    then a goal without a diploma limit."""
    status = _STATUS_RANK[judged.candidate.status]
    other = judged.other_score is not None
    limited = goal.education_indexes is not None
    return (status, judged.unlisted, other, not judged.full, limited)


_TABLE_LEVELS = {  # level: (its name, the KPSS taken at it, how "anyone" reads)
    EducationLevel.lise: ("ortaöğretim", "P94", "ortaöğretim alanından"),
    EducationLevel.onlisans: ("ön lisans", "P93", "ön lisans programından"),
    EducationLevel.lisans: ("lisans", "P3", "lisans programından"),
}
_ANYONE = "Bu kadro herhangi bir programdan mezunlara açık."  # as the filter words it
_CODE_PREFIXES = {"2": EducationLevel.lise, "3": EducationLevel.onlisans}


def _table_level(position: Position) -> EducationLevel | None:
    """The level of the ÖSYM table a row stands in."""
    if not position.osym_code:
        return None
    if level := position.structured.education:
        return level if level in _TABLE_LEVELS else None
    found = {_CODE_PREFIXES.get(c[:1]) for c in position.codes} - {None}
    return found.pop() if len(found) == 1 else None


def table_note(position: Position, profile: Profile) -> str | None:
    """A table below the person's diploma is for those who sat the KPSS at its level."""
    level = _table_level(position)
    if level is None:
        return None
    name, score, _ = _TABLE_LEVELS[level]
    order = list(EducationLevel)
    higher = any(order.index(e.level) > order.index(level) for e in profile.educations)
    if not higher or any(k.type == score for k in profile.kpss):
        return None
    return f"Bu kadro {name} tablosunda: KPSS'ye {name} düzeyinde giren adaylar içindir."


def _other_score(job: Job, conditions: list[Condition], profile: Profile) -> str | None:
    """The score type a placement row needs when the person has other ones only."""
    have = {k.type for k in profile.kpss}
    if job.source != SourceName.osym or not have:
        return None
    needed = [  # a placement row carries it as ("kpss", "P94")
        x
        for c in conditions
        if c.kind == ConditionKind.qualification and c.value.options[:1] == ["kpss"]
        for x in c.value.options[1:]
    ]
    return None if not needed or have & set(needed) else "/".join(needed)


def _choice(goal: Goal, profile: Profile) -> _Choice:
    found = diploma_choice(profile, goal.education_indexes)
    return None if found is None else tuple(found)


def is_placement(job: Job) -> bool:
    """An announcement that only says posts are filled through an ÖSYM preference round."""
    if job.source == SourceName.osym:
        return False
    return ApplicationMethod.osym in job.application_methods or "osym merkezi yerlestirme" in fold(
        job.title
    )


def _placement_levels(
    job: OpenJob, known: dict[str, OpenJob]
) -> frozenset[EducationLevel | None] | None:
    """For a placement announcement, the levels its twins from the other sources state."""
    if not is_placement(job.view.job) or any(p.structured.education for p in job.view.positions):
        return None
    twins = [known[i] for i in job.merged.possible_duplicates if i in known]
    return frozenset(p.structured.education for t in twins for p in t.view.positions)


def _judge(
    store: Store, jobs: list[OpenJob], profile: Profile, now: datetime, choice: _Choice = None
) -> tuple[dict[str, _Judged], set[str]]:
    """One position that cannot be read is skipped, and its job id returned."""
    found = {}
    broken = set()
    indexes = None if choice is None else list(choice)
    known = {j.merged.id: j for j in jobs}
    for job in jobs:
        for position in job.view.positions:
            if not safe_id(position.id):
                log.warning("bir ilan okunamadı (geçersiz kimlik)")
                broken.add(job.merged.id)
                continue
            try:
                verdict = evaluate(store, job.view.job, position, profile, now, indexes)
                eligibility = capped(job, verdict)
                missing = (
                    _missing(job.view.job, position, profile, now, indexes) if eligibility else {}
                )
                conditions = extract(job.view.job, position)
                fit = position_fit(job.view.job, position, profile, now, indexes)
                review = load_review(store, job.view.job, position, profile, indexes)
                unlisted = bool(position.codes) and unlisted_department(
                    check(conditions, profile, now, indexes), review
                )
                unread = stated = ales = False
                closeness = 2
                documents: frozenset[str] = frozenset()
                if profile != Profile():
                    documents = missing_documents(job.view.job, position, profile)
                    ales = title_asks_ales(job.view.job, position, profile)
                    text = job.view.job
                    unread = review is None and (
                        text.source not in (SourceName.kamu_ik, SourceName.osym)
                        and text.text_status == "ok"
                        and bool(text.clauses or position.clauses)
                    )
                    closeness = _closeness(text, position, conditions, profile, indexes)
                    stated = review is not None or _takes_department(
                        text, position, conditions, profile, indexes
                    )
            except Exception as error:  # one bad announcement must not end the search
                log.warning("bir ilan okunamadı (%s)", type(error).__name__)
                broken.add(job.merged.id)
                continue
            found[position.id] = _Judged(
                candidate=Candidate(
                    job=job.view.job,
                    position=position,
                    sources=job.sources,
                    status=eligibility.status if eligibility else None,
                    ad_departments=_ad_departments(job),
                    diploma_levels=_levels(profile, indexes),
                ),
                job=job,
                eligibility=eligibility,
                conditions=conditions,
                missing=missing,
                fit=fit,
                other_score=_other_score(job.view.job, conditions, profile),
                unlisted=unlisted,
                apart=faculty_apart(check(conditions, profile, now, indexes)),
                closeness=closeness,
                ales_by_title=ales,
                placement_levels=_placement_levels(job, known),
                documents=documents,
                unread=unread,
                stated=stated,
            )
    return found, broken


def _departments(profile: Profile, indexes: Sequence[int] | None) -> list[str]:
    return [
        e.department
        for n, e in enumerate(profile.educations)
        if e.department and (indexes is None or n in indexes)
    ]


def _takes_department(
    job: Job,
    position: Position,
    conditions: list[Condition],
    profile: Profile,
    indexes: list[int] | None,
) -> bool:
    """Does the row clearly take the person's department, or any department?"""
    if names_department(position, _departments(profile, indexes)):
        return True
    levels = {e.level for n, e in enumerate(profile.educations) if indexes is None or n in indexes}
    return _open_to_all(job, position, conditions, levels)


def _closeness(
    job: Job,
    position: Position,
    conditions: list[Condition],
    profile: Profile,
    indexes: list[int] | None,
) -> int:
    """For the order of a list: 0 the ad names the person's field, 1 it takes any
    department, 2 it is not known, 3 it has no condition that could be read."""
    mine = _departments(profile, indexes)
    spoken = [position.title, *(c.text for c in position.clauses + general_clauses(job, position))]
    if names_department(position, mine) or any(fold(d) in fold(t) for d in mine for t in spoken):
        return 0
    levels = {e.level for n, e in enumerate(profile.educations) if indexes is None or n in indexes}
    if _open_to_all(job, position, conditions, levels):
        return 1
    return 2 if conditions else 3


def _named_work(goal: Goal) -> tuple[bool, bool]:
    """Does the search name the work, so that a lower level or another field is wanted?"""
    named = {f.field for f in goal.filters if f.active and f.effect == "must"}
    work = bool(named & {"occupation", "text"})
    return work or "education" in named, work or "department" in named


def _keeps_out(goal: Goal, judged: _Judged, profile: Profile) -> str | None:
    """Why a search does not list the position for this profile, or None."""
    if judged.job.not_an_ad:
        return "notice"
    if profile == Profile():
        return None
    if reserved_out(judged.candidate.position, judged.conditions, profile):
        return "quota"
    named = {f.field for f in goal.filters if f.active and f.effect == "must"}
    # A search for the post by name wants it, whether or not it can be applied for yet.
    if judged.documents or (judged.ales_by_title and not named & {"occupation", "text"}):
        return "document"
    return _misfit(goal, judged, profile)


# What a missing document would turn into a condition the profile does not meet.
_DOCUMENT_KINDS = frozenset(
    {
        ConditionKind.licence,
        ConditionKind.experience,
        ConditionKind.language,
        ConditionKind.ales,
    }
)


def _only_document(goal: Goal, judged: _Judged, profile: Profile, now: datetime) -> str | None:
    """The one document that alone keeps the position out, or None."""
    documents = judged.documents | ({"ALES puanın"} if judged.ales_by_title else set())
    if len(documents) != 1 or judged.apart or judged.other_score:
        return None
    if _misfit(goal, judged, profile):
        return None
    found = judged.eligibility
    if found and found.decided_by == "ai" and found.status == Status.not_eligible:
        return None
    rest = [c for c in judged.conditions if c.kind not in _DOCUMENT_KINDS]
    choice = _choice(goal, profile)
    checks = check(rest, profile, now, None if choice is None else list(choice))
    if any(c.verdict == Verdict.not_met for c in checks):
        return None
    return next(iter(documents))


def _near(found: Iterable[str]) -> dict[str, int]:
    """The two documents that bring back the most ads."""
    counts = Counter(found)
    # A licence of any class answers an ad that names none.
    classed = [d for d, _ in counts.most_common() if d.endswith(" ehliyetin")]
    if classed and "ehliyetin" in counts:
        counts[classed[0]] += counts.pop("ehliyetin")
    return dict(counts.most_common(2))


_BELOW_DEGREE = frozenset({EducationLevel.lise, EducationLevel.onlisans})


def holds_degree_of(levels: Iterable[str]) -> bool:
    degree = list(EducationLevel).index(EducationLevel.lisans)
    return any(list(EducationLevel).index(EducationLevel(x)) >= degree for x in levels)


def _misfit(goal: Goal, judged: _Judged, profile: Profile) -> str | None:
    """The field or the level that does not fit."""
    level_named, field_named = _named_work(goal)
    position = judged.candidate.position
    choice = _choice(goal, profile)
    other = names_department(position, _departments(profile, choice)) is False
    if not field_named and (judged.unlisted or (other and not judged.stated)):
        return "field"
    levels = _levels(profile, None if choice is None else list(choice))
    has_text = bool(judged.candidate.job.clauses or position.clauses)
    job = judged.candidate.job
    clauses = position.clauses + general_clauses(job, position)
    written = level_field(c.text for c in clauses)
    holds_degree = holds_degree_of(levels)
    stated = asked_levels(position, judged.conditions)
    # A placement announcement whose twins are all below a degree is not for its holder.
    twins = judged.placement_levels
    lower = twins is not None and bool(twins) and all(x in _BELOW_DEGREE for x in twins)
    enlisted = (
        enlisted_rank(f"{job.title} {position.title}") and EducationLevel.lisans not in stated
    )
    if not level_named and holds_degree and (enlisted or (lower and not stated)):
        return "level"
    own_trade = studied_for(position.title, _departments(profile, choice))
    if not (level_named or own_trade) and other_level(
        position, judged.conditions, levels, has_text=has_text, written=written
    ):
        return "level"
    return None


def _undecided(goal: Goal, judged: _Judged, profile: Profile) -> bool:
    if profile == Profile() or judged.candidate.status != Status.maybe:
        return False
    return judged.unread or not (judged.stated or _named_work(goal)[1])


def _ad_departments(job: OpenJob) -> list[str]:
    return [d for p in job.view.positions for d in p.structured.departments]


def _fit(judged: _Judged, goal: Goal, profile: Profile) -> tuple[bool, bool, bool]:
    """How a row suits the person, worst first: not in its department list, above
    their diplomas, another KPSS score type."""
    position = judged.candidate.position
    choice = _choice(goal, profile)
    own = [e for n, e in enumerate(profile.educations) if choice is None or n in choice]
    wanted = [e.department for e in own if e.department]
    wanted += [v for f in goal.filters if f.active and f.field == "department" for v in f.values]
    listed = any(
        fold(w) in fold(d) or programme_key(w) == programme_key(d)
        for w in wanted
        for d in position.structured.departments
    )
    types = set(position.structured.kpss_types)
    have = {k.type for k in profile.kpss}
    other = judged.other_score is not None or bool(types and have and not types & have)
    return (not listed, _above(judged, {e.level for e in own}) is not None, other)


def _above(judged: _Judged, levels: set[EducationLevel]) -> EducationLevel | None:
    """The level Kamu İK states for a row, when it is above every diploma."""
    position = judged.candidate.position
    stated = position.structured.education
    borrowed = judged.job.view.details_from.get(position.id) == SourceName.kamu_ik
    if not (stated and levels and (borrowed or position.id.startswith("kamu_ik:"))):
        return None
    order = list(EducationLevel)
    return stated if order.index(stated) > max(map(order.index, levels)) else None


def _levels(profile: Profile, indexes: Sequence[int] | None) -> list[str]:
    return [
        e.level.value for n, e in enumerate(profile.educations) if indexes is None or n in indexes
    ]


def _other_level(
    goal: Goal,
    listed: set[str],
    candidates: list[Candidate],
    judged: dict[str, _Judged],
    book: CodeBook | None,
) -> str | None:
    """Says how many "any programme" rows of another level a department filter left out."""
    any_level = [c.model_copy(update={"diploma_levels": []}) for c in candidates]
    left = [
        judged[p]
        for p in _passed(apply_filters(goal, any_level, book)) - listed
        if not _hidden(goal, judged[p])
    ]
    if not left:
        return None
    found = {j.candidate.position.structured.education for j in left}
    levels = ", ".join(sorted(level.value for level in found if level))
    return (
        f"{len(left)} kadro başka öğrenim düzeyinde olduğu için listelenmedi (“herhangi bir "
        "program” kadrosu ya da adı yalnız kelime olarak benzeyen bölüm); istenirse education "
        f"filtresiyle gösterilir (values: {levels})."
    )


def _occupation_advice(
    goal: Goal,
    profile: Profile,
    candidates: list[Candidate],
    judged: dict[str, _Judged],
    book: CodeBook | None,
) -> str | None:
    """Said instead of a bare zero when no open row has the occupation asked for."""
    # A grouped occupation already has its alternative beside it.
    asked = [
        f
        for f in goal.filters
        if f.active and f.field == "occupation" and f.effect == "must" and not f.group
    ]
    if not asked or not candidates:
        return None
    if _passed(apply_filters(goal.model_copy(update={"filters": asked}), candidates, book)):
        return None
    said = short(", ".join(v for f in asked for v in f.values), 80)
    start = f"“{said}” adıyla kadro yok"
    levels = _choice(goal, profile)
    departments = [
        e.department
        for n, e in enumerate(profile.educations)
        if e.department and (levels is None or n in levels)
    ]
    if not departments:
        names = known_programmes([c.position for c in candidates], book)
        near = closest_programmes(asked[0].values[0], names)
        nearest = f" En yakın resmî program adları: {', '.join(near)}." if near else ""
        return (
            f"{start}.{nearest} Bu bir meslek adıysa mezun olunan programın adıyla "
            "(department filtresi) yeniden arayın."
        )
    others = [f for f in goal.filters if f not in asked and f.field != "department"]
    instead = Filter(id="-", field="department", values=departments)
    by_department = goal.model_copy(update={"filters": [*others, instead]})
    found = {
        judged[c.position.id].job.merged.id
        for c in apply_filters(by_department, candidates, book).kept
        if not _hidden(goal, judged[c.position.id])
    }
    name = ", ".join(departments)
    if not found:
        return f"{start}; bölümünüz {name} ile de bu ölçütlerde ilan çıkmıyor."
    return (
        f"{start}; bölümünüz {name} ile {len(found)} ilan çıkıyor. İsterseniz hedefi meslek VEYA "
        "bölüm yapın: occupation filtresine bir group verip aynı group ile department filtresi "
        "ekleyin."
    )


def _programme_warnings(
    goals: Sequence[Goal], candidates: list[Candidate], book: CodeBook | None
) -> list[str]:
    """Department filters that name no programme of any open row or of the code list."""
    wanted = [
        v
        for g in goals
        for f in g.filters
        if f.active and f.field == "department" and f.effect == "must"
        for v in f.values
    ]
    names = known_programmes([c.position for c in candidates], book) if wanted else []
    return [line for v in wanted if names and (line := unknown_programme(v, names))]


def _filtered(
    goal: Goal,
    candidates: list[Candidate],
    judged: dict[str, _Judged],
    broken: set[str],
    book: CodeBook | None,
) -> FilterResult:
    """``apply_filters``, dropping for good the positions it raises on."""
    try:
        return apply_filters(goal, candidates, book)
    except Exception:  # find the culprits one by one
        for candidate in list(candidates):
            try:
                apply_filters(goal, [candidate], book)
            except Exception as error:
                log.warning("bir ilan okunamadı (%s)", type(error).__name__)
                broken.add(judged[candidate.position.id].job.merged.id)
                candidates.remove(candidate)
        return apply_filters(goal, candidates, book)


def _missing(
    job: Job, position: Position, profile: Profile, now: datetime, indexes: list[int] | None
) -> dict[str, str]:
    found = {}
    for one in check(extract(job, position), profile, now, indexes):
        if one.verdict == Verdict.unknown:
            alone = final_status(job, position, profile, [one], None, indexes)
            for name in alone.missing_profile_fields:
                found[one.reason] = name
    return found


def _left_out(
    goal: Goal,
    filtered_ids: set[str],
    name: str,
    candidates: list[Candidate],
    book: CodeBook | None,
) -> dict[str, str]:
    """Positions that would be listed if jobs silent about ``name`` were let in,
    each with the section it would be in."""
    relaxed = [
        f.model_copy(update={"include_unknown": True})
        if f.active and f.field == name and f.effect == "must"
        else f
        for f in goal.filters
    ]
    if relaxed == goal.filters:
        return {}
    found = apply_filters(goal.model_copy(update={"filters": relaxed}), candidates, book)
    return {
        c.position.id: section
        for section, listed in (
            ("main", found.kept),
            ("nationwide", found.nationwide),
            ("unknown_place", found.unknown_place),
        )
        for c in listed
        if c.position.id not in filtered_ids
    }


def _passed(found: Any) -> set[str]:
    return {c.position.id for c in [*found.kept, *found.nationwide, *found.unknown_place]}


FACULTY_ROWS_NOTE = (
    "{} kadro gösterilmedi: fakülteniz sayılmıyor; denkliğiniz varsa kuruma sorun "
    "(görmek için faculty filtresi, effect=prefer)."
)


def _hidden(goal: Goal, judged: _Judged) -> bool:
    asked = {f.field for f in goal.filters if f.active}
    if goal.show_not_eligible or "status" in asked:
        return False
    refused = judged.candidate.status == Status.not_eligible
    return refused or (judged.apart and "faculty" not in asked)


def goal_for_position(
    store: Store,
    owner: OpenJob,
    job: Job,
    position: Position,
    profile: Profile,
    now: datetime,
) -> Goal | None:
    """The diploma-limited goal to judge a position with when none was named.

    Among the active goals that list it, the one with the best status; None
    when that is a goal without a limit, or no goal limits the diplomas.
    """
    goals = [g for g in store.list_goals() if g.active]
    if all(_choice(g, profile) is None for g in goals):
        return None
    found: list[tuple[tuple[int, bool], Goal]] = []
    book = store.code_book()
    for goal in goals:
        choice = _choice(goal, profile)
        indexes = None if choice is None else list(choice)
        verdict = capped(owner, evaluate(store, job, position, profile, now, indexes))
        candidate = Candidate(
            job=job,
            position=position,
            sources=owner.sources,
            status=verdict.status if verdict else None,
            ad_departments=_ad_departments(owner),
            diploma_levels=_levels(profile, indexes),
        )
        # A status filter would make the answer move as soon as a review is saved.
        filters = [f for f in goal.filters if f.field != "status"]
        narrowed = goal.model_copy(update={"filters": filters})
        if not _passed(apply_filters(narrowed, [candidate], book)):
            departments = [f for f in filters if f.field == "department"]
            wider = [f for f in filters if f.field != "department"]
            levels = {e.level for n, e in enumerate(profile.educations) if n in (choice or ())}
            if not (
                departments
                and _passed(
                    apply_filters(goal.model_copy(update={"filters": wider}), [candidate], book)
                )
                and _open_to_all(job, position, extract(job, position), levels)
            ):
                continue
        found.append(((_STATUS_RANK[candidate.status], choice is not None), goal))
    if not found:
        return None
    best = min(found, key=lambda x: x[0])[1]
    return best if _choice(best, profile) is not None else None


def _restrictive(
    goal: Goal,
    candidates: list[Candidate],
    judged: dict[str, _Judged],
    book: CodeBook | None,
) -> RestrictiveFilter | None:
    """The filter whose removal brings back the most jobs.

    What the person is looking for (occupation, department) is named only when
    dropping no other filter helps.
    """
    best: RestrictiveFilter | None = None
    best_rank = (False, 0)
    for f in goal.filters:
        if not f.active or f.effect == "prefer":
            continue
        without = goal.model_copy(update={"filters": [x for x in goal.filters if x is not f]})
        kept = apply_filters(without, candidates, book).kept
        restores = len(
            {
                judged[c.position.id].job.merged.id
                for c in kept
                if c.job.closes_at and not _hidden(without, judged[c.position.id])
            }
        )
        rank = (f.field not in ("occupation", "department"), restores)
        if restores and rank > best_rank:
            best_rank = rank
            best = RestrictiveFilter(goal_name=goal.name, filter=f, restores=restores)
    return best


def _any_programme(judged: _Judged, goal: Goal) -> bool:
    """In a department search: the row is there only because anyone may apply."""
    wanted = [
        v
        for f in goal.filters
        if f.active and f.field == "department" and f.effect == "must"
        for v in f.values
    ]
    job, position = judged.candidate.job, judged.candidate.position
    return bool(wanted) and only_any_programme(job, position, wanted)


def _sort_key(entry: _Entry, order: str, profile: Profile, waiting: bool) -> tuple[Any, ...]:
    closes = closing_moment(entry.job.view.job) or _FAR
    if profile != Profile() and order == "best":
        # Fitting first, then those with an open point; inside each by deadline.
        order = "deadline"
        rank = min(entry.rank(p) for p in entry.positions)
        hits = -max(entry.positions.values())
        partial = not any(entry.best[p][0].full for p in entry.positions)
        # A table filled with a score the person does not have is a second open point.
        other = all(entry.best[p][0].other_score for p in entry.positions)
        field_rank = min(entry.best[p][0].closeness for p in entry.positions)
        # A placement whose level nobody states goes last, whatever else it has.
        return (
            waiting,
            entry.blind,
            rank,
            field_rank,
            other,
            hits,
            closes,
            partial,
            entry.job.merged.id,
        )
    if order == "newest":
        published = entry.job.view.job.published
        return (waiting, -(published.toordinal() if published else 0), entry.job.merged.id)
    if order == "deadline":
        return (waiting, closes, entry.job.merged.id)
    rank = min(entry.rank(p) for p in entry.positions)
    partial = not any(entry.best[p][0].full for p in entry.positions)
    other = all(entry.best[p][0].other_score for p in entry.positions)
    levels = {e.level for e in profile.educations}
    above = all(_above(entry.best[p][0], levels) for p in entry.positions)
    unlisted = all(entry.best[p][0].unlisted for p in entry.positions)
    # Rows of the person's own programme come first, unless they are closed to them.
    anyone = all(_any_programme(*entry.best[p]) for p in entry.positions)
    return (
        rank == _STATUS_RANK[Status.not_eligible],
        anyone,
        rank,
        unlisted,
        above,
        other,
        partial,
        -max(entry.positions.values()),
        closes,
        entry.job.merged.id,
    )


def _cluster(entries: list[_Entry]) -> list[tuple[_Entry, str | None]]:
    """Put possible duplicates next to each other; say under which goal each goes."""
    by_id = {e.job.merged.id: e for e in entries}
    done: set[str] = set()
    ordered: list[tuple[_Entry, str | None]] = []
    for entry in entries:
        waiting = [entry]
        head = entry.head.id
        while waiting:
            current = waiting.pop(0)
            if current.job.merged.id in done:
                continue
            done.add(current.job.merged.id)
            ordered.append((current, head))
            waiting += [
                by_id[other]
                for other in current.job.merged.possible_duplicates
                # Never pulled up: a blind placement keeps its place at the end.
                if other in by_id and other not in done and not by_id[other].blind
            ]
    return ordered


def _take_turns(
    ordered: list[tuple[_Entry, str | None]], goals: Sequence[Goal]
) -> list[tuple[_Entry, str | None]]:
    """Each goal's next best job in turn, so that no goal is pushed off the first page."""
    queues = [iter([x for x in ordered if goal in x[0].goals]) for goal in goals]
    taken: dict[str, tuple[_Entry, str | None]] = {}
    while len(taken) < len(ordered):
        for queue in queues:
            if found := next((x for x in queue if x[0].job.merged.id not in taken), None):
                taken[found[0].job.merged.id] = found
    return list(taken.values())


# A note that speaks of one row must not appear beside another row's title.
_ONE_ROW = "Bu kadro "


def _notes(
    entry: _Entry,
    lead: str,
    profile: Profile,
    verdicts: dict[str, set[Status | None]],
    listed: set[str],
    notices: dict[str, Job],
    book: CodeBook | None,
) -> list[str]:
    merged = entry.job.merged
    notes: list[str] = []
    if entry.job.is_extension:
        notes.append(EXTENSION_NOTE)
    if listed & set(merged.possible_duplicates):
        notes.append("Aynı ilan olabilir")
    notes += related_notes(merged, notices)
    notes += partial_notes(merged)
    if needed := entry.best[lead][0].other_score:
        have = ", ".join(sorted({k.type for k in profile.kpss}))
        notes.append(
            f"Bu kadro için KPSS {needed} puanı gerekiyor; profilinizde yok (kayıtlı: {have})."
        )
    for position in entry.positions:
        item, chosen = entry.best[position]
        if chosen.education_indexes is not None and len(verdicts[position]) > 1:
            name = short(chosen.name, 80)
            notes.append(f"Bu sonuç “{name}” hedefindeki diploma seçimine göre.")
        candidate = item.candidate
        for goal in entry.goals:
            for f in goal.filters:
                if f.active and f.effect != "exclude":
                    found = filter_notes(f, candidate.job, candidate.position, book)
                    notes += [
                        short(note, 300)
                        for note in found
                        if position == lead or not note.startswith((_ONE_ROW, "Kadro adı "))
                    ]
    row = entry.best[lead][0].candidate.position
    if level := _table_level(row):
        anyone = f"Bu kadro herhangi bir {_TABLE_LEVELS[level][2]} mezunlara açık."
        notes = [anyone if note == _ANYONE else note for note in notes]
    if below := table_note(row, profile):
        notes.append(below)
    item, goal = entry.best[lead]
    choice = _choice(goal, profile)
    levels = {e.level for n, e in enumerate(profile.educations) if choice is None or n in choice}
    if above := _above(item, levels):
        notes.append(f"Kamu İK'ya göre {LEVEL_NAMES[above]} isteniyor")
    return list(dict.fromkeys(notes))


def search(
    store: Store,
    goals: Sequence[Goal],
    now: datetime,
    *,
    temporary_filters: Sequence[Filter] | None = None,
    only_new: bool = False,
    offset: int = 0,
    limit: int | None = None,
    section: Section = "main",
    exclude: Collection[SourceName] = (),
    sources: Sequence[SourceStatus] = (),
    add_to_saved: bool = False,
    job_id: str | None = None,
) -> SearchResult:
    """With ``job_id`` the positions of that one announcement are listed, each as
    an item of its own."""
    profile = store.get_profile()
    book = store.code_book()
    jobs = load_jobs(store, now, exclude)
    by_id = {j.merged.id: j.view.job for j in jobs}
    tracking = {t.job_id: t.state for t in store.list_tracking()}
    states = {ident: state for key, state in tracking.items() for ident in resolved(store, [key])}

    def state_of(job: OpenJob) -> TrackState | None:
        return next((states[i] for i in job.ids if i in states), None)

    listable = [
        j
        for j in jobs
        if (j.not_an_ad or not j.merged.cancelled)
        and not is_expired(j.view.job, now)
        and state_of(j) != TrackState.ignored
        and (job_id is None or job_id in j.ids)
    ]
    active = [g for g in goals if g.active] or [Goal(id="", name=AD_HOC_NAME)]
    active = [with_temporary(g, temporary_filters or (), add_to_saved) for g in active]

    # One judgement of every position for each diploma choice the goals use.
    broken: set[str] = set()
    by_choice: dict[_Choice, tuple[dict[str, _Judged], list[Candidate]]] = {}
    for goal in active:
        if (choice := _choice(goal, profile)) not in by_choice:
            found_judged, failed = _judge(store, listable, profile, now, choice)
            broken |= failed
            by_choice[choice] = (found_judged, [j.candidate for j in found_judged.values()])
    verdicts: dict[str, set[Status | None]] = {}  # of the goals a position fits

    buckets: dict[str, _Bucket] = {
        name: {} for name in ("main", "nationwide", "unknown_place", "open_to_all")
    }
    buckets["unknown_deadline"] = {}
    for name in DROPPED_SECTIONS.values():
        buckets[name] = {}
    kept_out: dict[str, set[str]] = {}  # ad -> why its positions are not listed
    hidden: set[str] = set()
    near: dict[str, str] = {}  # ad -> the one document that would bring it back
    apart_rows: dict[str, set[str]] = {}  # rows left out: the faculty is not listed
    other_levels: list[str] = []
    # goal, field, positions left out, sections other than the main one they would be in
    warnings: list[tuple[str, str, int, tuple[str, ...]]] = []

    def put(bucket: str, goal: Goal, candidate: Candidate, hits: int) -> None:
        item = by_choice[_choice(goal, profile)][0][candidate.position.id]
        verdicts.setdefault(candidate.position.id, set()).add(item.candidate.status)
        reason = _keeps_out(goal, item, profile)
        if reason is None and _hidden(goal, item) and item.candidate.status == Status.not_eligible:
            reason = "refused" if profile != Profile() else None
        if reason == "document" and (only := _only_document(goal, item, profile, now)):
            near[item.job.merged.id] = only
        if reason:
            kept_out.setdefault(item.job.merged.id, set()).add(reason)
            if reason == "refused":
                hidden.add(item.job.merged.id)
            if section == DROPPED_SECTIONS[reason]:
                buckets[section].setdefault(item.job.merged.id, _Entry(item.job)).add(
                    candidate.position.id, hits, goal, item
                )
            return
        if _hidden(goal, item):
            if item.candidate.status == Status.not_eligible:
                hidden.add(item.job.merged.id)
            else:
                rows = apart_rows.setdefault(item.job.merged.id, set())
                rows.add(candidate.position.id)
            return
        key = item.job.merged.id
        target = bucket if item.job.view.job.closes_at else "unknown_deadline"
        buckets[target].setdefault(key, _Entry(item.job)).add(
            candidate.position.id, hits, goal, item
        )

    for goal in active:
        judged, candidates = by_choice[_choice(goal, profile)]
        filtered = _filtered(goal, candidates, judged, broken, book)
        for name, found in (
            ("main", filtered.kept),
            ("nationwide", filtered.nationwide),
            ("unknown_place", filtered.unknown_place),
        ):
            for candidate in found:
                put(name, goal, candidate, filtered.prefer_hits.get(candidate.position.id, 0))
        departments = [
            f for f in goal.filters if f.active and f.field == "department" and f.effect == "must"
        ]
        if departments:
            if line := _other_level(goal, _passed(filtered), candidates, judged, book):
                other_levels.append(f"{goal.name}: {line}" if len(active) > 1 else line)
            wider = goal.model_copy(
                update={"filters": [f for f in goal.filters if f not in departments]}
            )
            indexes = goal.education_indexes
            levels = {
                e.level for n, e in enumerate(profile.educations) if indexes is None or n in indexes
            }
            named = {c.position.id for c in filtered.kept}
            for candidate in apply_filters(wider, candidates, book).kept:
                item = judged[candidate.position.id]
                if candidate.position.id not in named and _open_to_all(
                    candidate.job, candidate.position, item.conditions, levels
                ):
                    put("open_to_all", goal, candidate, 0)
        for name in filtered.unknown_counts:
            added = {
                p: section
                for p, section in _left_out(goal, _passed(filtered), name, candidates, book).items()
                if not _hidden(goal, judged[p])
                and not any(p in e.positions for e in buckets["open_to_all"].values())
            }
            if added:
                apart_from_main = {
                    where if judged[p].job.view.job.closes_at else "unknown_deadline"
                    for p, where in added.items()
                } - {"main"}
                warnings.append((goal.name, name, len(added), tuple(sorted(apart_from_main))))

    main = buckets["main"]
    for name in ("nationwide", "unknown_place", "open_to_all"):
        buckets[name] = {k: v for k, v in buckets[name].items() if k not in main}

    order = active[0].sort

    def is_waiting(entry: _Entry) -> bool:
        return all(_undecided(goal, item, profile) for item, goal in entry.best.values())

    entries = sorted(
        buckets[section].values(), key=lambda e: _sort_key(e, order, profile, is_waiting(e))
    )
    seen = resolved(store, store.seen_ids())
    if only_new:
        # The list shrinks as jobs are marked seen, so an offset would jump over unseen ones.
        entries = [e for e in entries if not e.job.ids & seen]
        offset = 0
    listed = {e.job.merged.id for e in entries}

    def apart(name: str) -> int:
        """Ads counted outside the main list; only unseen ones when asked for new."""
        found = buckets[name].values()
        return sum(1 for e in found if not (only_new and e.job.ids & seen))

    ordered = _cluster(entries)
    if len(active) > 1 and job_id is None:
        ordered = _take_turns(ordered, active)

    def position_order(entry: _Entry) -> list[str]:
        def key(p: str) -> tuple[Any, ...]:
            item, goal = entry.best[p]
            fit = _fit(item, goal, profile)
            rank = entry.rank(p)
            closed = rank == _STATUS_RANK[Status.not_eligible]
            anyone = _any_programme(item, goal)
            hits = -entry.positions[p]
            waiting = _undecided(goal, item, profile)
            return (closed, waiting, anyone, rank, item.unlisted, fit, not item.full, hits, p)

        return sorted(entry.positions, key=key)

    # One row per item: a whole announcement, or with job_id one of its positions.
    listing: list[tuple[_Entry, str | None, list[str]]] = []
    for entry, head in ordered:
        if job_id is None:
            listing.append((entry, head, position_order(entry)))
        else:
            listing += [(entry, head, [p]) for p in position_order(entry)]

    wanted = sum(any(g in e.goals for e, _ in ordered) for g in active)
    size = min(limit or max(active[0].limit, wanted), MAX_LIMIT)
    # Fitting ads first; the unchecked ones follow as a group of their own, never more
    # than a few in one answer. One sequence, so that the offsets reach every ad.
    sure = [x for x in listing if not is_waiting(x[0])]
    unsure = [x for x in listing if is_waiting(x[0])]
    page = sure[offset : offset + size]
    first = max(0, offset - len(sure))
    page += unsure[first : first + min(size - len(page), UNDECIDED_SHOWN)]
    to_read = []
    if offset == 0:
        for entry, _, positions in unsure[sum(is_waiting(x[0]) for x in page) :]:
            item, goal = entry.best[positions[0]]
            if item.unread:
                chosen = goal.id if _choice(goal, profile) is not None else None
                to_read.append((positions[0], chosen))
    groups: dict[str, SearchGroup] = {
        g.id: SearchGroup(goal_id=g.id or None, goal_name=g.name) for g in active
    }
    # What could not be used is said even when nothing matched.
    unusable = []
    probe = Job(
        id="-", source=SourceName.osym, source_key="-", institution="-", title="-", official_url="-"
    )
    for f in [f for g in active for f in g.filters if f.active]:
        if f.field in ("code", "osym_code") or f.op in ("all", "only"):
            unusable += filter_notes(f, probe, Position(id="-", title="-"), book)
    # A row another goal does show is not left out.
    left_out = {
        key: len(rows - set(buckets[section][key].positions))
        for key, rows in apart_rows.items()
        if key in buckets[section]
    }
    missing: set[str] = set()
    for entry, goal_id, positions in page:
        for p in positions:
            if verdict := entry.best[p][0].eligibility:
                missing.update(verdict.missing_profile_fields)
        groups[goal_id or ""].items.append(
            SearchItem(
                job=entry.job.merged,
                positions=[
                    PositionResult(
                        position=entry.best[p][0].candidate.position,
                        eligibility=entry.best[p][0].eligibility,
                        conditions=entry.best[p][0].conditions,
                        prefer_hits=entry.positions[p],
                        goal_id=entry.best[p][1].id
                        if _choice(entry.best[p][1], profile) is not None
                        else None,
                        codes=entry.best[p][0].fit,
                    )
                    for p in positions
                ],
                goal_names=[g.name for g in entry.goals],
                is_new=not entry.job.ids & seen,
                undecided=is_waiting(entry),
                unread=entry.best[positions[0]][0].unread,
                tracking=state_of(entry.job),
                notes=[
                    *(
                        [FACULTY_ROWS_NOTE.format(n)]
                        if (n := left_out.get(entry.job.merged.id))
                        else []
                    ),
                    *(
                        note
                        for note in _notes(
                            entry, positions[0], profile, verdicts, listed, by_id, book
                        )
                        if note not in unusable
                    ),
                ],
                common_reasons=list(entry.best[positions[0]][0].missing),
                details_from=entry.job.view.details_from,
                rows=len(entry.positions) if job_id is None else 0,
                full_rows=sum(entry.best[p][0].full for p in entry.positions),
            )
        )

    for goal in active:
        group = groups[goal.id]
        mine = [(e, rows) for e, _, rows in listing if goal in e.goals]
        group.total = len(mine)
        group.shown = sum(goal in e.goals for e, _, _ in page)
        group.status_counts = dict(
            Counter(
                status
                for e, rows in mine
                if (status := e.best[rows[0]][0].candidate.status) is not None
            )
        )

    counts: Counter[str] = Counter()
    for entry, _ in ordered:
        undecided = [
            entry.best[p][0]
            for p in entry.positions
            if entry.best[p][0].candidate.status == Status.maybe
        ]
        counts.update({name for item in undecided for name in item.missing.values()})

    restrictive = None
    if section == "main" and not only_new:
        for goal in active:
            if not any(goal in e.goals for e in main.values()):
                judged, candidates = by_choice[_choice(goal, profile)]
                restrictive = _restrictive(goal, candidates, judged, book)
                if restrictive:
                    break

    unknown: dict[str, int] = {}
    for _, name, count, _ in warnings:
        unknown[name] = max(count, unknown.get(name, 0))
    syncing = any(s.enabled and s.refreshing and s.last_success is None for s in sources)
    advice: list[str] = []
    for goal in active:
        judged, candidates = by_choice[_choice(goal, profile)]
        if line := _occupation_advice(goal, profile, candidates, judged, book):
            advice.append(f"{goal.name}: {line}" if len(active) > 1 else line)
    message = None
    if syncing:
        read = sum(s.total for s in sources)
        waiting = sum(s.unread for s in sources)
        message = (
            f"İlanlar ilk kez indiriliyor: {read} ilan okundu, {waiting} ilan bekliyor. "
            "Sonuç eksik olabilir; birkaç dakika sonra tekrar arayın."
        )
    coded = [e.best[p][0] for e, _ in ordered for p in e.positions if e.best[p][0].fit]
    end = offset + len(page)
    listed_ads = {key for name, bucket in buckets.items() for key in bucket
                  if name not in DROPPED_SECTIONS.values()}  # fmt: skip
    dropped = Counter(
        next(r for r in DROPPED_SECTIONS if r in reasons)
        for key, reasons in kept_out.items()
        if key not in listed_ads
    )
    notes = [note for g in groups.values() for i in g.items for note in i.notes]
    if any("KPSS şartı yazmıyor" in note for note in notes):
        unusable.append(
            "Listede KPSS şartı yazmayan ilanlar da var; bu, KPSS istenmediği anlamına "
            "gelmez, resmî ilandan kontrol edin."
        )
    every_goal = len(active) > 1 and offset == 0 and job_id is None
    return SearchResult(
        groups=sorted(
            (g for g in groups.values() if g.items or every_goal), key=lambda g: not g.items
        ),
        total=len(listing),
        has_more=end < len(listing),
        next_offset=end if end < len(listing) and not only_new else None,
        dropped={r: dropped[r] for r in DROPPED_SECTIONS if dropped[r]},
        near=_near(v for k, v in near.items() if k not in listed_ads),
        to_read=to_read[:UNDECIDED_SHOWN],
        unknown_place_count=apart("unknown_place"),
        nationwide_count=apart("nationwide"),
        unknown_deadline_count=apart("unknown_deadline"),
        open_to_all_departments_count=apart("open_to_all"),
        unknown_filter_counts=unknown,
        most_restrictive_filter=restrictive,
        sources=list(sources),
        first_sync_running=syncing,
        message=message,
        section=section,
        offset=offset,
        not_eligible_hidden=len(hidden - set(buckets[section]) - set(apart_rows)),
        faculty_apart=len(set(apart_rows) - set(buckets[section])),
        faculty_apart_rows=sum(left_out.values()),
        faculties=list(dict.fromkeys(e.faculty for e in profile.educations if e.faculty)),
        tracked_change_count=len(tracked_changes(store, now, acknowledge=False, jobs=jobs)),
        missing_profile_fields=sorted(missing),
        unreadable_count=len(broken),
        unlisted_rows=sum(j.unlisted for j in coded),
        missing_profile_counts=dict(sorted(counts.items(), key=lambda x: (-x[1], x[0]))),
        occupation_advice=advice,
        warnings=advice
        + list(dict.fromkeys(unusable))
        + _programme_warnings(active, next(iter(by_choice.values()))[1], book)
        + other_levels
        + _filter_warnings(warnings, len(active) > 1),
        code_rows=len(coded),
        full_code_rows=sum(j.full for j in coded),
    )


def _filter_warnings(
    found: list[tuple[str, str, int, tuple[str, ...]]], name_goal: bool
) -> list[str]:
    from .render import FIELD_LABELS, lower

    lines = []
    for goal, name, count, sections in found:
        prefix = f"{goal} – " if name_goal else ""
        if name == "text":
            why = "ilan metni okunamadığı için kelime aranamadı"
        elif name == "kpss_required":
            why = "KPSS şartı anlaşılamadığı için listeye alınmadı"
        else:
            why = f"{lower(FIELD_LABELS.get(name, name))} bilgisi yazmıyor"
        how = f"{name} filtresinde include_unknown=true"
        if sections:
            how += f"; section={', '.join(sections)}"
        lines.append(
            f"{prefix}{count} kadroda {why}; bunları da görmek isterseniz söyleyin ({how})."
        )
    return list(dict.fromkeys(lines))


# --- tracking ----------------------------------------------------------------


def tracked_changes(
    store: Store,
    now: datetime,
    *,
    acknowledge: bool = True,
    jobs: list[OpenJob] | None = None,
    exclude: Collection[SourceName] = (),
) -> list[TrackedChange]:
    """Moved deadlines and cancellations; acknowledged ones are not reported again."""
    jobs = load_jobs(store, now, exclude) if jobs is None else jobs
    index = {ident: job for job in jobs for ident in job.ids}
    changes = []
    for tracked in store.list_tracking():
        if tracked.state == TrackState.ignored:
            continue
        found = next(
            (index[i] for i in resolved(store, [tracked.job_id]) if i in index),
            None,
        )
        job = found.view.job if found else store.get_job(tracked.job_id)
        if job is None:
            continue
        cancelled = found.merged.cancelled if found else job.cancelled
        kind: Literal["cancelled", "deadline_moved"]
        if cancelled and not tracked.cancelled:
            kind = "cancelled"
        elif job.closes_at != tracked.deadline and job.closes_at is not None:
            kind = "deadline_moved"
        else:
            continue
        changes.append(
            TrackedChange(
                job_id=tracked.job_id,
                institution=job.institution,
                title=job.title,
                kind=kind,
                old_deadline=tracked.deadline,
                new_deadline=job.closes_at,
            )
        )
        if acknowledge:
            store.acknowledge_tracking(tracked.job_id, job.closes_at, cancelled)
    return changes
