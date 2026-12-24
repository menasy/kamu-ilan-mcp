"""Goal search over the stored announcements, and changes to tracked ones.

Nothing here talks to a source. A merged job is one result item; expired,
cancelled and ignored jobs never appear, and whatever a filter cannot decide is
counted or listed in its own section instead of being dropped silently.
"""

import logging
import re
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any, Literal

from .conditions import check, extract
from .eligibility import clauses_to_review, final_status, load_review
from .filters import apply_filters, filter_notes
from .merge import JobView, job_view, merge_stored, resolve_id
from .models import (
    ISTANBUL,
    Candidate,
    Clause,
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
from .notices import notice_kind
from .sanitize import safe_id, safe_link, short
from .store import Store
from .text import fold

Section = Literal["main", "nationwide", "unknown_place", "open_to_all", "unknown_deadline"]

log = logging.getLogger(__name__)

MAX_LIMIT = 30
AD_HOC_NAME = "Bu arama"
_STATUS_RANK = {Status.eligible: 0, Status.maybe: 1, None: 1, Status.not_eligible: 2}
_FAR = datetime(9999, 1, 1, tzinfo=ISTANBUL)

_ANY_DEPARTMENT = re.compile(
    r"herhangi bir (?:lisans|on ?lisans|fakulte)?.{0,30}?(?:program|bolum|alan)"
)
_DEPARTMENT_WORDS = re.compile(r"\bbolum|program|anabilim|\bbrans|alanindan mezun")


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


def capped(owner: OpenJob | None, found: Eligibility | None) -> Eligibility | None:
    """An extension notice does not carry the conditions, so it is never certain."""
    if owner and owner.is_extension and found and found.status == Status.eligible:
        return found.model_copy(update={"status": Status.maybe})
    return found


def evaluate(
    store: Store, job: Job, position: Position, profile: Profile, now: datetime
) -> Eligibility | None:
    """The status with whatever review still holds; None without a profile."""
    if profile == Profile():
        return None
    checks = check(extract(job, position), profile, now)
    review = load_review(store, job, position, profile)
    return final_status(job, position, profile, checks, review)


@dataclass
class ReviewState:
    clauses: ReviewClauses
    needed: list[Clause]  # still without an answer
    eligibility: Eligibility | None
    pending: bool  # saving a review could still change the status


def review_state(
    store: Store, job: Job, position: Position, profile: Profile, now: datetime
) -> ReviewState:
    """What is left for the AI; with no profile nothing can be answered."""
    checks = check(extract(job, position), profile, now)
    clauses = clauses_to_review(job, position, checks)
    if profile == Profile():
        return ReviewState(clauses, clauses.review, None, False)
    review = load_review(store, job, position, profile)
    eligibility = final_status(job, position, profile, checks, review)
    if eligibility.status == Status.not_eligible and eligibility.decided_by == "server":
        return ReviewState(clauses, [], eligibility, False)
    answered = {a.clause_id for a in review.answers} if review else set()
    needed = [c for c in clauses.review if c.id not in answered]
    official = job.source != SourceName.kamu_ik and job.text_status == "ok"
    readable = official and bool(job.clauses or position.clauses)
    pending = bool(needed) or (review is None and readable)
    return ReviewState(clauses, needed, eligibility, pending)


def _open_to_all(
    job: Job, position: Position, conditions: list[Condition], levels: set[EducationLevel]
) -> bool:
    """Does the post clearly take any department of the person's level?"""
    if position.structured.departments:
        return False
    if any(c.kind == ConditionKind.department for c in conditions):
        return False
    education = {position.structured.education} - {None}
    education |= {
        level for c in conditions if c.kind == ConditionKind.education for level in c.value.levels
    }
    if levels and education and not education & levels:
        return False
    is_row = job.source == SourceName.kamu_ik or not position.id.startswith(f"{job.id}#")
    if is_row:
        return position.structured.education is not None
    body = fold(position.text or (job.text if len(job.positions) == 1 else ""))
    if _ANY_DEPARTMENT.search(body):
        return True
    return bool(education) and bool(body) and not _DEPARTMENT_WORDS.search(body)


# --- goals -------------------------------------------------------------------


def with_temporary(goal: Goal, temporary: Sequence[Filter]) -> Goal:
    """This search only: a filter replaces the goal's filters of the same field and
    effect; one without values drops every goal filter on its field."""
    if not temporary:
        return goal
    cleared = {f.field for f in temporary if not f.values}
    replaced = {(f.field, f.effect) for f in temporary}
    kept = [
        f for f in goal.filters if f.field not in cleared and (f.field, f.effect) not in replaced
    ]
    return goal.model_copy(update={"filters": kept + [f for f in temporary if f.values]})


@dataclass
class _Entry:
    job: OpenJob
    positions: dict[str, int] = field(default_factory=dict)  # position id -> prefer hits
    goals: list[Goal] = field(default_factory=list)

    def add(self, position: str, hits: int, goal: Goal) -> None:
        self.positions[position] = max(hits, self.positions.get(position, 0))
        if goal not in self.goals:
            self.goals.append(goal)


@dataclass
class _Judged:
    candidate: Candidate
    job: OpenJob
    eligibility: Eligibility | None
    conditions: list[Condition]
    missing: dict[str, str]  # reason -> the empty profile field it is about


_Bucket = dict[str, _Entry]


def _judge(
    store: Store, jobs: list[OpenJob], profile: Profile, now: datetime
) -> tuple[dict[str, _Judged], set[str]]:
    """One position that cannot be read is skipped, and its job id returned."""
    found = {}
    broken = set()
    for job in jobs:
        for position in job.view.positions:
            if not safe_id(position.id):
                log.warning("bir ilan okunamadı (geçersiz kimlik)")
                broken.add(job.merged.id)
                continue
            try:
                eligibility = capped(job, evaluate(store, job.view.job, position, profile, now))
                missing = _missing(job.view.job, position, profile, now) if eligibility else {}
                conditions = extract(job.view.job, position)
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
                ),
                job=job,
                eligibility=eligibility,
                conditions=conditions,
                missing=missing,
            )
    return found, broken


def _filtered(
    goal: Goal, candidates: list[Candidate], judged: dict[str, _Judged], broken: set[str]
) -> FilterResult:
    """``apply_filters``, dropping for good the positions it raises on."""
    try:
        return apply_filters(goal, candidates)
    except Exception:  # find the culprits one by one
        for candidate in list(candidates):
            try:
                apply_filters(goal, [candidate])
            except Exception as error:
                log.warning("bir ilan okunamadı (%s)", type(error).__name__)
                broken.add(judged[candidate.position.id].job.merged.id)
                candidates.remove(candidate)
        return apply_filters(goal, candidates)


def _missing(job: Job, position: Position, profile: Profile, now: datetime) -> dict[str, str]:
    found = {}
    for one in check(extract(job, position), profile, now):
        if one.verdict == Verdict.unknown:
            for name in final_status(job, position, profile, [one], None).missing_profile_fields:
                found[one.reason] = name
    return found


def _left_out(
    goal: Goal, filtered_ids: set[str], name: str, candidates: list[Candidate]
) -> set[str]:
    """Positions that would be listed if jobs silent about ``name`` were let in."""
    relaxed = [
        f.model_copy(update={"include_unknown": True})
        if f.active and f.field == name and f.effect == "must"
        else f
        for f in goal.filters
    ]
    if relaxed == goal.filters:
        return set()
    found = apply_filters(goal.model_copy(update={"filters": relaxed}), candidates)
    return _passed(found) - filtered_ids


def _passed(found: Any) -> set[str]:
    return {c.position.id for c in [*found.kept, *found.nationwide, *found.unknown_place]}


def _hidden(goal: Goal, judged: _Judged) -> bool:
    asked = any(f.active and f.field == "status" for f in goal.filters)
    return (
        judged.candidate.status == Status.not_eligible and not goal.show_not_eligible and not asked
    )


def _restrictive(
    goal: Goal, candidates: list[Candidate], judged: dict[str, _Judged]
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
        kept = apply_filters(without, candidates).kept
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


def _sort_key(entry: _Entry, judged: dict[str, _Judged], order: str) -> tuple[Any, ...]:
    closes = closing_moment(entry.job.view.job) or _FAR
    if order == "newest":
        published = entry.job.view.job.published
        return (-(published.toordinal() if published else 0), entry.job.merged.id)
    if order == "deadline":
        return (closes, entry.job.merged.id)
    rank = min(_STATUS_RANK[judged[p].candidate.status] for p in entry.positions)
    return (rank, -max(entry.positions.values()), closes, entry.job.merged.id)


def _cluster(entries: list[_Entry]) -> list[tuple[_Entry, str | None]]:
    """Put possible duplicates next to each other; say under which goal each goes."""
    by_id = {e.job.merged.id: e for e in entries}
    done: set[str] = set()
    ordered: list[tuple[_Entry, str | None]] = []
    for entry in entries:
        waiting = [entry]
        head = entry.goals[0].id
        while waiting:
            current = waiting.pop(0)
            if current.job.merged.id in done:
                continue
            done.add(current.job.merged.id)
            ordered.append((current, head))
            waiting += [
                by_id[other]
                for other in current.job.merged.possible_duplicates
                if other in by_id and other not in done
            ]
    return ordered


def _notes(
    entry: _Entry,
    judged: dict[str, _Judged],
    listed: set[str],
    notices: dict[str, Job],
) -> list[str]:
    merged = entry.job.merged
    notes: list[str] = []
    if entry.job.is_extension:
        notes.append(EXTENSION_NOTE)
    if listed & set(merged.possible_duplicates):
        notes.append("Aynı ilan olabilir")
    for ident in merged.related_notices[:3]:
        if notice := notices.get(ident):
            notes.append(
                f"Uyarı: bu ilanla ilgili olabilecek bir duyuru var: “{short(notice.title, 80)}” "
                f"{safe_link(notice.official_url)}"
            )
    notes += partial_notes(merged)
    for position in entry.positions:
        candidate = judged[position].candidate
        for goal in entry.goals:
            for f in goal.filters:
                if f.active and f.effect != "exclude":
                    found = filter_notes(f, candidate.job, candidate.position)
                    notes += [short(note, 300) for note in found]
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
) -> SearchResult:
    profile = store.get_profile()
    jobs = load_jobs(store, now, exclude)
    by_id = {j.merged.id: j.view.job for j in jobs}
    tracking = {t.job_id: t.state for t in store.list_tracking()}
    states = {ident: state for key, state in tracking.items() for ident in resolved(store, [key])}

    def state_of(job: OpenJob) -> TrackState | None:
        return next((states[i] for i in job.ids if i in states), None)

    listable = [
        j
        for j in jobs
        if (not j.is_notice or j.is_extension)
        and not j.merged.cancelled
        and not is_expired(j.view.job, now)
        and state_of(j) != TrackState.ignored
    ]
    judged, broken = _judge(store, listable, profile, now)
    candidates = [j.candidate for j in judged.values()]

    active = [g for g in goals if g.active] or [Goal(id="", name=AD_HOC_NAME)]
    active = [with_temporary(g, temporary_filters or ()) for g in active]

    buckets: dict[str, _Bucket] = {
        name: {} for name in ("main", "nationwide", "unknown_place", "open_to_all")
    }
    buckets["unknown_deadline"] = {}
    hidden: set[str] = set()
    warnings: list[tuple[str, str, int]] = []  # goal, field, positions left out

    def put(bucket: str, goal: Goal, candidate: Candidate, hits: int) -> None:
        item = judged[candidate.position.id]
        if _hidden(goal, item):
            hidden.add(item.job.merged.id)
            return
        key = item.job.merged.id
        target = bucket if item.job.view.job.closes_at else "unknown_deadline"
        buckets[target].setdefault(key, _Entry(item.job)).add(candidate.position.id, hits, goal)

    for goal in active:
        filtered = _filtered(goal, candidates, judged, broken)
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
            wider = goal.model_copy(
                update={"filters": [f for f in goal.filters if f not in departments]}
            )
            indexes = goal.education_indexes
            levels = {
                e.level for n, e in enumerate(profile.educations) if indexes is None or n in indexes
            }
            named = {c.position.id for c in filtered.kept}
            for candidate in apply_filters(wider, candidates).kept:
                item = judged[candidate.position.id]
                if candidate.position.id not in named and _open_to_all(
                    candidate.job, candidate.position, item.conditions, levels
                ):
                    put("open_to_all", goal, candidate, 0)
        for name in filtered.unknown_counts:
            added = {
                p
                for p in _left_out(goal, _passed(filtered), name, candidates)
                if not _hidden(goal, judged[p])
                and not any(p in e.positions for e in buckets["open_to_all"].values())
            }
            if added:
                warnings.append((goal.name, name, len(added)))

    main = buckets["main"]
    for name in ("nationwide", "unknown_place", "open_to_all"):
        buckets[name] = {k: v for k, v in buckets[name].items() if k not in main}

    order = active[0].sort
    entries = sorted(buckets[section].values(), key=lambda e: _sort_key(e, judged, order))
    seen = resolved(store, store.seen_ids())
    if only_new:
        # The list shrinks as jobs are marked seen, so an offset would jump over unseen ones.
        entries = [e for e in entries if not e.job.ids & seen]
        offset = 0
    listed = {e.job.merged.id for e in entries}
    ordered = _cluster(entries)

    size = min(limit or active[0].limit, MAX_LIMIT)
    page = ordered[offset : offset + size]
    groups: dict[str, SearchGroup] = {
        g.id: SearchGroup(goal_id=g.id or None, goal_name=g.name) for g in active
    }
    missing: set[str] = set()
    for entry, goal_id in page:
        positions = sorted(
            entry.positions,
            key=lambda p: (_STATUS_RANK[judged[p].candidate.status], -entry.positions[p], p),
        )
        for p in positions:
            if verdict := judged[p].eligibility:
                missing.update(verdict.missing_profile_fields)
        groups[goal_id or ""].items.append(
            SearchItem(
                job=entry.job.merged,
                positions=[
                    PositionResult(
                        position=judged[p].candidate.position,
                        eligibility=judged[p].eligibility,
                        conditions=judged[p].conditions,
                        prefer_hits=entry.positions[p],
                    )
                    for p in positions
                ],
                goal_names=[g.name for g in entry.goals],
                is_new=not entry.job.ids & seen,
                tracking=state_of(entry.job),
                notes=_notes(entry, judged, listed, by_id),
                common_reasons=list(judged[positions[0]].missing),
                details_from=entry.job.view.details_from,
            )
        )

    counts: Counter[str] = Counter()
    for entry, _ in ordered:
        undecided = [p for p in entry.positions if judged[p].candidate.status == Status.maybe]
        counts.update({name for p in undecided for name in judged[p].missing.values()})

    restrictive = None
    if section == "main" and not only_new:
        for goal in active:
            if not any(goal in e.goals for e in main.values()):
                restrictive = _restrictive(goal, candidates, judged)
                if restrictive:
                    break

    unknown: dict[str, int] = {}
    for _, name, count in warnings:
        unknown[name] = max(count, unknown.get(name, 0))
    syncing = any(s.enabled and s.refreshing and s.last_success is None for s in sources)
    message = None
    if syncing:
        read = sum(s.total for s in sources)
        waiting = sum(s.unread for s in sources)
        message = (
            f"İlanlar ilk kez indiriliyor: {read} ilan okundu, {waiting} ilan bekliyor. "
            "Sonuç eksik olabilir; birkaç dakika sonra tekrar arayın."
        )
    end = offset + len(page)
    return SearchResult(
        groups=[g for g in groups.values() if g.items],
        total=len(ordered),
        has_more=end < len(ordered),
        next_offset=end if end < len(ordered) and not only_new else None,
        unknown_place_count=len(buckets["unknown_place"]),
        nationwide_count=len(buckets["nationwide"]),
        unknown_deadline_count=len(buckets["unknown_deadline"]),
        open_to_all_departments_count=len(buckets["open_to_all"]),
        unknown_filter_counts=unknown,
        most_restrictive_filter=restrictive,
        sources=list(sources),
        first_sync_running=syncing,
        message=message,
        section=section,
        offset=offset,
        not_eligible_hidden=len(hidden - set(buckets[section])),
        tracked_change_count=len(tracked_changes(store, now, acknowledge=False, jobs=jobs)),
        missing_profile_fields=sorted(missing),
        unreadable_count=len(broken),
        missing_profile_counts=dict(sorted(counts.items(), key=lambda x: (-x[1], x[0]))),
        warnings=_filter_warnings(warnings, len(active) > 1),
    )


def _filter_warnings(found: list[tuple[str, str, int]], name_goal: bool) -> list[str]:
    from .render import FIELD_LABELS

    lines = []
    for goal, name, count in found:
        label = FIELD_LABELS.get(name, name).lower()
        prefix = f"{goal} – " if name_goal else ""
        lines.append(
            f"{prefix}{count} kadroda {label} bilgisi yazmıyor; "
            "bunları da görmek isterseniz söyleyin."
        )
    return lines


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
