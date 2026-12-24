"""The two-stage verdict: the server's hard checks, then the AI's clause answers."""

import hashlib
import json
import re
from collections import Counter
from datetime import datetime

from .conditions import UNIVERSAL_KINDS, analyse, check, extract, is_heading
from .models import (
    Check,
    Clause,
    ClauseReview,
    ConditionKind,
    Eligibility,
    Job,
    Position,
    Profile,
    Review,
    ReviewClauses,
    ReviewGroup,
    ReviewResult,
    SourceName,
    Status,
    Verdict,
)
from .store import Store
from .text import fold, text_version

# The server cannot judge equivalent wording of these; a clause answer settles them.
_SETTLED_BY_REVIEW = frozenset(
    {ConditionKind.department, ConditionKind.experience, ConditionKind.language}
)

_PROCEDURAL_HEADING = re.compile(
    r"basvuru(?:lar)?(?:in)? (?:sekli|islem|yeri|usul|tarih|suresi|zaman|yontem)"
    r"|(?:istenen|istenilen|gerekli) (?:belge|evrak)|basvuru belge"
    r"|sinav(?:in)? (?:yeri|tarihi|sekli|konu|usul|islem)|(?:giris|sozlu|yazili) sinavi"
    r"|degerlendirme|sonuc|itiraz|iletisim|atama islem"
)
_CONDITION_HINT = re.compile(
    r"sart|kosul|nitelik|olmak|olmamak|olmali|olanlar|olmayan|bulunmamak|bulunmayan|sahip"
    r"|mezun|\byas|dogum|doganlar|basvuramaz|basvuramay|basvurabil|ikamet|asker|ehliyet"
    r"|surucu belge|sertifika|deneyim|tecrube|en az|asgari|zorunlu|almamak|almis"
    r"|doldurm|engel|kabul edilmey|yalniz|sadece|hukumlu|saglik"
)
_PURE_TITLE = re.compile(r"(?:sartlar|sartlari|kosullar|kosullari|nitelikler)[\W]*$")

# A parent clause with these words may mean something else for each position.
_PER_POSITION = re.compile(r"pozisyon|kadro|unvan|tercih|tablo|ilgili|ozel sart|bolum|program")


def text_version_of(job: Job, position: Position) -> str:
    return text_version(job.clauses + position.clauses)


def profile_hash(profile: Profile) -> str:
    canonical = json.dumps(profile.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def _covered(clause: Clause, checks: list[Check]) -> bool:
    """Did the server decide everything this clause says?"""
    found = analyse(clause.text)
    if not found.complete:
        return False
    own = [c for c in checks if c.condition.clause_id == clause.id]
    return len(own) == len(found.conditions) and all(c.verdict != Verdict.unknown for c in own)


def clauses_to_review(job: Job, position: Position, checks: list[Check]) -> ReviewClauses:
    result = ReviewClauses()
    for clauses in (job.clauses, position.clauses):
        in_procedure = False
        for clause in clauses:
            folded = fold(clause.text)
            title = len(folded) <= 80 and bool(_PROCEDURAL_HEADING.search(folded))
            if is_heading(clause.text, folded) or (title and not folded.endswith(".")):
                in_procedure = bool(_PROCEDURAL_HEADING.search(folded))
                if len(folded) <= 60 and _PURE_TITLE.search(folded):
                    result.procedural.append(clause)
                    continue
            elif re.search(r"(?:sartlar|kosullar)", folded) and len(folded) <= 80:
                in_procedure = False
            if _covered(clause, checks):
                continue
            hidden = _CONDITION_HINT.search(folded) or analyse(clause.text).conditions
            if in_procedure and not hidden:
                result.procedural.append(clause)
            else:
                result.review.append(clause)
    return result


def expand_groups(groups: list[ReviewGroup]) -> list[ClauseReview]:
    return [
        ClauseReview(clause_id=ident, verdict=group.verdict, reason=group.reason)
        for group in groups
        for ident in group.clause_ids
    ]


def _parent_answers(store: Store, job: Job, owner: str) -> list[ClauseReview]:
    stored = store.get_review(job.id, owner, text_version(job.clauses))
    return stored.answers if stored else []


def load_review(store: Store, job: Job, position: Position, profile: Profile) -> Review | None:
    """The stored answers that still fit this profile and this wording."""
    owner = profile_hash(profile)
    version = text_version_of(job, position)
    stored = store.get_review(position.id, owner, version)
    if stored:
        return stored
    parent = _parent_answers(store, job, owner)
    if not parent:
        return None
    return Review(position_id=position.id, profile_hash=owner, text_version=version, answers=parent)


def save_review(
    store: Store,
    job: Job,
    position: Position,
    profile: Profile,
    text_version: str,
    answers: list[ClauseReview],
    *,
    now: datetime,
) -> ReviewResult:
    """Store complete answers; ``ValueError`` names what is wrong with them."""
    if text_version != text_version_of(job, position):
        raise ValueError("İlan metni değişmiş; ilanı yeniden okuyup değerlendirin.")
    checks = check(extract(job, position), profile, now)
    needed = clauses_to_review(job, position, checks)
    required = [c.id for c in needed.review]
    allowed = {c.id for c in job.clauses + position.clauses}  # real ids; the rest are invented
    given = Counter(a.clause_id for a in answers)
    owner = profile_hash(profile)
    reused = [
        a
        for a in _parent_answers(store, job, owner)
        if a.clause_id in allowed and a.clause_id not in given
    ]
    answered = set(given) | {a.clause_id for a in reused}

    problems = []
    for label, ids in (
        ("Cevapsız", [x for x in required if x not in answered]),
        ("Birden fazla cevaplanan", [x for x, n in given.items() if n > 1]),
        ("Bilinmeyen", [x for x in given if x not in allowed]),
    ):
        if ids:
            problems.append(f"{label} şart cümlesi: {', '.join(ids)}")
    if problems:
        raise ValueError(". ".join(problems) + ".")

    review = Review(
        position_id=position.id,
        profile_hash=owner,
        text_version=text_version,
        answers=reused + answers,
        saved_at=now,
    )
    store.save_review(review)
    _share_with_siblings(store, job, owner, answers, now)
    return ReviewResult(
        review=review, eligibility=final_status(job, position, profile, checks, review)
    )


def _share_with_siblings(
    store: Store, job: Job, owner: str, answers: list[ClauseReview], now: datetime
) -> None:
    shared = {c.id for c in job.clauses if not _PER_POSITION.search(fold(c.text))}
    merged = {a.clause_id: a for a in _parent_answers(store, job, owner)}
    merged.update({a.clause_id: a for a in answers if a.clause_id in shared})
    if merged:
        store.save_review(
            Review(
                position_id=job.id,
                profile_hash=owner,
                text_version=text_version(job.clauses),
                answers=list(merged.values()),
                saved_at=now,
            )
        )


def _missing_field(kind: ConditionKind, profile: Profile) -> str | None:
    """The empty profile field that keeps a check of this kind from being decided."""
    if kind in UNIVERSAL_KINDS:
        name = "general_conditions_confirmed_on"
    else:
        name = {
            ConditionKind.education: "educations",
            ConditionKind.education_excluded: "educations",
            ConditionKind.department: "educations",
            ConditionKind.kpss: "kpss",
            ConditionKind.age: "birth_date",
            ConditionKind.gender: "gender",
            ConditionKind.military: "military_status",
            ConditionKind.licence: "driving_licences",
            ConditionKind.residence: "residence_province",
            ConditionKind.ales: "ales",
            ConditionKind.experience: "experience",
            ConditionKind.language: "languages",
            ConditionKind.quota_type: "disability",
        }[kind]
    value = getattr(profile, name)
    return name if value is None or value == [] else None


def _quoted(job: Job, position: Position, clause_id: str | None, reason: str) -> str:
    for clause in job.clauses + position.clauses:
        if clause.id == clause_id:
            return f"{reason} İlandaki cümle: “{clause.text}”"
    return reason


def final_status(
    job: Job,
    position: Position,
    profile: Profile,
    checks: list[Check],
    review: Review | None,
) -> Eligibility:
    missing = sorted(
        {
            name
            for c in checks
            if c.verdict == Verdict.unknown and (name := _missing_field(c.condition.kind, profile))
        }
    )

    def result(status: Status, by: str, reasons: list[str]) -> Eligibility:
        return Eligibility.model_validate(
            {
                "status": status,
                "decided_by": by,
                "reasons": reasons,
                "missing_profile_fields": missing,
            }
        )

    rejected = [
        _quoted(job, position, c.condition.clause_id, c.reason)
        for c in checks
        if c.verdict == Verdict.not_met
    ]
    if rejected:
        return result(Status.not_eligible, "server", rejected)

    current = review is not None and (
        review.position_id == position.id
        and review.profile_hash == profile_hash(profile)
        and review.text_version == text_version_of(job, position)
    )
    answers = {a.clause_id: a for a in review.answers} if review and current else {}
    failed = [
        _quoted(job, position, a.clause_id, a.reason)
        for a in answers.values()
        if a.verdict == Verdict.not_met
    ]
    if failed:
        return result(Status.not_eligible, "ai", failed)

    open_reasons = []
    for c in checks:
        answer = answers.get(c.condition.clause_id or "")
        settled = (
            c.condition.kind in _SETTLED_BY_REVIEW
            and answer is not None
            and answer.verdict != Verdict.unknown
        )
        if c.verdict == Verdict.unknown and not settled:
            open_reasons.append(c.reason)
    open_reasons += [
        _quoted(job, position, a.clause_id, a.reason)
        for a in answers.values()
        if a.verdict == Verdict.unknown
    ]
    if job.source == SourceName.kamu_ik:
        open_reasons.append("Yalnız Kamu İK kaydı var; şartları resmî ilandan kontrol edin.")
    elif job.text_status != "ok" or not (job.clauses or position.clauses):
        open_reasons.append("Resmî ilan metni okunamadı; resmî ilandan kontrol edin.")
    if not current:
        open_reasons.append("Şart cümleleri henüz değerlendirilmedi.")
    elif any(c.id not in answers for c in clauses_to_review(job, position, checks).review):
        open_reasons.append("Bazı şart cümleleri henüz değerlendirilmedi.")
    if open_reasons:
        return result(Status.maybe, "ai" if current else "server", open_reasons)

    met = [c.reason for c in checks]
    return result(Status.eligible, "ai", [*met, "Kalan şart cümleleri sağlanıyor."])
