"""The two-stage verdict: the server's hard checks, then the AI's clause answers."""

import hashlib
import json
import re
from collections import Counter
from datetime import datetime

from .conditions import (
    MAX_SENTENCE,
    UNCLEAR,
    UNIVERSAL_KINDS,
    analyse,
    bare_sentence,
    check,
    extract,
    is_heading,
    sentences_of,
)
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
    r"|doldurm|engel|yalniz|sadece|hukumlu|saglik"
)
# Wording that turns applicants away; a sentence with it is never hidden from the review.
_REFUSES = re.compile(
    r"edemez|edemeyecek|yapamaz|yapamayacak|basvuramayacak|katilamaz|katilamayacak"
    r"|reddedil|olmayacak|alinmaz|alinmayacak|atanmaz|atanmayacak"
    # "edilmez", "edilmeyecek": not the noun in "değerlendirilmesi".
    r"|(?:kabul edil|degerlendiril)(?:mez|meyecek|memek)|sayil(?:maz|mayacak|mamak)"
)
# ... except about how an application travels: that turns no kind of applicant away.
_BY_POST = re.compile(
    r"(?:sahsen, )?(?:posta|kargo|elden|e-?posta|faks)[a-z ,/]{0,80}?"
    r"yapil(?:an|acak) (?:muracaat|basvuru)lar (?:kesinlikle )?(?:dikkate )?"
    r"(?:kabul edil|alin|degerlendiril)[a-z]*"
)
_PURE_TITLE = re.compile(r"(?:sartlar|sartlari|kosullar|kosullari|nitelikler)[\W]*$")

# Announcements that list the positions one by one head each block like this.
_BLOCK_HEADING = re.compile(
    r"(?:pozisyonu|pozisyonlari|kadrosu|pozisyonunda istihdam edilebilmek) icin[\s:;]*$"
)
_LETTER_ITEM = re.compile(r"\s*(?:[-•]\s*)?[a-zçğıöşü]\s*[).]")
_NUMBER_ITEM = re.compile(r"\s*\d{1,2}\.\s")  # sub-items of a lettered item

# Sentences about what the institution will do. Each pattern names the act.
_PROCEDURE = re.compile(
    r"basari (?:listesi|siralamasi).*(?:hazirlanacak|olusturulacak|ilan edilecek)"
    r"|(?:sonuc|liste)[a-z]*\b.*(?:ilan edilecek|duyurulacak|goruntuleyebilecek|yayimlanacak)"
    r"|itiraz[a-z]*\b.*(?:incelen|degerlendiril|sonuclandiril)"
    r"|(?:asil|yedek)\b.*(?:belirlenecek|ilan edilecek)"
    r"|basvurular\b.*tarihleri arasinda.*alinacak"
    r"|sinava katilmayan.*(?:kaybetmis|sayilacak)"
    r"|aritmetik ortalamasi.*(?:belirlenecek|alinarak)"
    r"|(?:posta|kargo|elden)[a-z ]*yapilan basvurular.*(?:kabul edilmeyecek|alinmayacak)"
)
# Any of these may speak of the applicant, so the sentence is left for review.
_ASKS = re.compile(
    r"olmak\b|olmamak|olmali|olmasi|olmalari|olmayan|bulunmamak|bulunmasi|bulunmayan|sahip"
    r"|mezun|\byas(?:i|ini|indan|ina)?\b|dogum|ikamet|asker|ehliyet|surucu|sertifika|deneyim"
    r"|tecrube|saglik rapor|\bboy(?:u)?\b|kilo|en az|asgari|sart|kosul|nitelik|basvuramaz"
    r"|basvuramay|basvurabil|basvurusu|yalniz|sadece|zorunlu|gerek|hukumlu|engelli|cinsiyet"
    r"|erkek|kadin|kpss.{0,200}?\b\d\d\b"
)

# A parent clause with these words may mean something else for each position.
_PER_POSITION = re.compile(r"pozisyon|kadro|unvan|tercih|tablo|ilgili|ozel sart|bolum|program")


def text_version_of(job: Job, position: Position) -> str:
    return text_version(job.clauses + position.clauses)


def diploma_choice(profile: Profile, education_indexes: list[int] | None) -> list[int] | None:
    """The diplomas a goal applies with; choosing every one of them is no choice."""
    every = set(range(len(profile.educations)))
    if education_indexes is None or every <= set(education_indexes):
        return None
    return sorted(every & set(education_indexes))


def profile_hash(profile: Profile, education_indexes: list[int] | None = None) -> str:
    data = profile.model_dump(mode="json")
    choice = diploma_choice(profile, education_indexes)
    if choice is not None:
        data["education_indexes"] = choice
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def _covered(clause: Clause, own: list[Check]) -> bool:
    """Did the server decide everything this clause says?"""
    found = analyse(clause.text)
    if not found.complete:
        return False
    return len(own) == len(found.conditions) and all(c.verdict != Verdict.unknown for c in own)


def _too_long(clause: Clause) -> bool:
    return any(len(s) > MAX_SENTENCE for s in sentences_of(clause.text))


def _refuses(sentences: tuple[str, ...]) -> bool:
    return any(_REFUSES.search(s) and not _BY_POST.fullmatch(s) for s in sentences)


def _states_nothing(clause: Clause) -> bool:
    if clause.text.rstrip().endswith((":", ";")):
        return False  # what follows may be read through it
    sentences = sentences_of(clause.text)
    if _too_long(clause) or _refuses(sentences):
        return False
    return bool(sentences) and all(_PROCEDURE.search(s) and not _ASKS.search(s) for s in sentences)


def _reviewed_elsewhere(job: Job, position: Position) -> set[str]:
    """Shared clauses that the position's own wording already covers or rules out.

    A sentence the position repeats is read there. When one block of a listing
    by position is repeated whole, the row is identified, so the other blocks
    speak of other positions.
    """
    mine = {bare_sentence(clause.text) for clause in position.clauses}
    repeated = {c.id for c in job.clauses if bare_sentence(c.text) in mine}
    blocks: list[list[str]] = []
    block: list[str] | None = None
    listing = False  # the block has an item that opens a numbered list
    for clause in job.clauses:
        if _BLOCK_HEADING.search(fold(clause.text)):
            block, listing = [clause.id], False
            blocks.append(block)
        elif block is not None and _LETTER_ITEM.match(clause.text):
            block.append(clause.id)
            listing = listing or clause.text.rstrip().endswith(":")
        elif block is not None and listing and _NUMBER_ITEM.match(clause.text):
            block.append(clause.id)
        else:
            block = None
    if not any(len(b) > 1 and repeated.issuperset(b[1:]) for b in blocks):
        return repeated
    headings = {c.id: _post_named(c.text) for c in job.clauses}
    own = {_post_named(c.text) for c in position.clauses if _BLOCK_HEADING.search(fold(c.text))}
    for heading, *items in blocks:
        # A block the position shares half of may be its own, reworded.
        if headings[heading] not in own and 2 * len(repeated & set(items)) < len(items):
            repeated.update([heading, *items])
    return repeated


def _post_named(heading: str) -> str:
    return re.sub(r"^[0-9ivx]+\s*[-.)]\s*", "", bare_sentence(heading))


def clauses_to_review(job: Job, position: Position, checks: list[Check]) -> ReviewClauses:
    result = ReviewClauses()
    # An open server check needs its clause answered, wherever the sentence is.
    open_ids = {c.condition.clause_id for c in checks if c.verdict == Verdict.unknown}
    elsewhere = _reviewed_elsewhere(job, position) - open_ids
    decided: dict[str | None, list[Check]] = {}
    for c in checks:
        decided.setdefault(c.condition.clause_id, []).append(c)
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
            if _covered(clause, decided.get(clause.id, [])):
                continue
            if clause.id in elsewhere or (clause.id not in open_ids and _states_nothing(clause)):
                result.procedural.append(clause)
                continue
            hidden = (
                _CONDITION_HINT.search(folded)
                or analyse(clause.text).conditions
                or _too_long(clause)
                or _refuses(sentences_of(clause.text))
            )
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


# Titles share these words, so they do not tell one position from another.
_COMMON_TITLE = frozenset(
    {"personel", "personeli", "gorevli", "gorevlisi", "isci", "iscisi", "memur", "memuru"}
    | {"sozlesmeli", "surekli", "kadro", "pozisyon", "alimi", "yardimci", "yardimcisi"}
)
_SOME_APPLICANTS = re.compile(
    r"\b(?:erkek|kadin|bayan)|olanlar|mezunlar|durumunda|(?:aday|personel)[a-z]* icin"
)


def _shareable(job: Job) -> set[str]:
    """Parent clauses that speak to every position alike."""
    stems = {
        word[:-1] if word.endswith("k") else word
        for position in job.positions
        for word in re.findall(r"[a-z]+", fold(position.title))
        if len(word) >= 4 and word not in _COMMON_TITLE
    }
    found = set()
    for clause in job.clauses:
        folded = fold(clause.text)
        if _PER_POSITION.search(folded) or _SOME_APPLICANTS.search(folded):
            continue
        words = re.findall(r"[a-z]+", folded)
        if not any(word.startswith(stem) for word in set(words) for stem in stems):
            found.add(clause.id)
    return found


def _parent_answers(store: Store, job: Job, owner: str) -> list[ClauseReview]:
    """Answers other positions may rely on: only "met", only about everyone."""
    stored = store.get_review(job.id, owner, text_version(job.clauses))
    if not stored:
        return []
    shared = _shareable(job)
    return [a for a in stored.answers if a.verdict == Verdict.met and a.clause_id in shared]


def load_review(
    store: Store,
    job: Job,
    position: Position,
    profile: Profile,
    education_indexes: list[int] | None = None,
) -> Review | None:
    """The stored answers that still fit this profile, diploma choice and wording."""
    owner = profile_hash(profile, education_indexes)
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
    education_indexes: list[int] | None = None,
) -> ReviewResult:
    """Store complete answers; ``ValueError`` names what is wrong with them."""
    if text_version != text_version_of(job, position):
        raise ValueError("İlan metni değişmiş; ilanı yeniden okuyup değerlendirin.")
    checks = check(extract(job, position), profile, now, education_indexes)
    needed = clauses_to_review(job, position, checks)
    required = [c.id for c in needed.review]
    allowed = {c.id for c in job.clauses + position.clauses}  # real ids; the rest are invented
    given = Counter(a.clause_id for a in answers)
    owner = profile_hash(profile, education_indexes)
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
    eligibility = final_status(job, position, profile, checks, review, education_indexes)
    return ReviewResult(review=review, eligibility=eligibility)


def _share_with_siblings(
    store: Store, job: Job, owner: str, answers: list[ClauseReview], now: datetime
) -> None:
    shared = _shareable(job)
    merged = {a.clause_id: a for a in _parent_answers(store, job, owner)}
    for answer in answers:
        if answer.clause_id in shared and answer.verdict == Verdict.met:
            merged[answer.clause_id] = answer
        else:
            merged.pop(answer.clause_id, None)  # a later doubt withdraws it
    version = text_version(job.clauses)
    if merged or store.get_review(job.id, owner, version):
        store.save_review(
            Review(
                position_id=job.id,
                profile_hash=owner,
                text_version=version,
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


def _quoted(texts: dict[str, str], clause_id: str | None, reason: str) -> str:
    text = texts.get(clause_id or "")
    return reason if text is None else f"{reason} İlandaki cümle: “{text}”"


def final_status(
    job: Job,
    position: Position,
    profile: Profile,
    checks: list[Check],
    review: Review | None,
    education_indexes: list[int] | None = None,
) -> Eligibility:
    texts = {c.id: c.text for c in job.clauses + position.clauses}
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
        _quoted(texts, c.condition.clause_id, c.reason)
        for c in checks
        if c.verdict == Verdict.not_met
    ]
    if rejected:
        return result(Status.not_eligible, "server", rejected)

    current = review is not None and (
        review.position_id == position.id
        and review.profile_hash == profile_hash(profile, education_indexes)
        and review.text_version == text_version_of(job, position)
    )
    answers = {a.clause_id: a for a in review.answers} if review and current else {}
    failed = [
        _quoted(texts, a.clause_id, a.reason)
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
            quote = c.condition.value.options == [UNCLEAR]
            open_reasons.append(
                _quoted(texts, c.condition.clause_id, c.reason) if quote else c.reason
            )
    open_reasons += [
        _quoted(texts, a.clause_id, a.reason)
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
    if not met and not answers:
        empty = "Doğrulanmış hiçbir şart yok; resmî ilandan kontrol edin."
        return result(Status.maybe, "server", [empty])
    return result(Status.eligible, "ai", [*met, "Kalan şart cümleleri sağlanıyor."])
