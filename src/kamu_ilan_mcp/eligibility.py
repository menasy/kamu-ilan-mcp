"""The two-stage verdict: the server's hard checks, then the AI's clause answers."""

import hashlib
import json
import re
from collections import Counter
from datetime import datetime

from .conditions import (
    BLOCK_HEADING,
    CHECK_NAME,
    FACULTY_APART,
    INFORMATION,
    LEVEL_NAMES,
    MAX_SENTENCE,
    UNCLEAR,
    UNIVERSAL_KINDS,
    UNREADABLE,
    analyse,
    bare_sentence,
    check,
    code_of,
    department_unlisted,
    education_code,
    extract,
    is_heading,
    sentences_of,
)
from .fitting import lacks_document
from .models import (
    Check,
    Clause,
    ClauseReview,
    CodeBook,
    Condition,
    ConditionKind,
    EducationLevel,
    Eligibility,
    Job,
    Position,
    Profile,
    Review,
    ReviewClauses,
    ReviewGroup,
    ReviewResult,
    SettledClause,
    SourceName,
    Status,
    Verdict,
)
from .sanitize import short
from .store import Store
from .text import fold, text_version

# The server cannot judge equivalent wording of these; a clause answer settles them.
_PROGRAMME = re.compile(r"programlarinin birinden mezun|programindan mezun")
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
# Something the applicant must do, or the application does not count.
_REQUIRED_ACTION = re.compile(
    r"(?:teslim etmeyen|teslim edilmeyen|gondermeyen|gonderilmeyen|yuklemeyen|yuklenmeyen"
    r"|ibraz etmeyen|onaylamayan|onaylatmayan|onaylanmayan|ulastirilmayan|gorulmeyen)"
    r".{0,200}?(?:gecersiz|kabul edilme|alinmaya|degerlendirilme|dikkate alinma|iptal)"
    r"|kabul edilebilmesi icin.{0,600}?(?:teslim|gonder|yukle|ibraz|onay)"
)
_PURE_TITLE = re.compile(r"(?:sartlar|sartlari|kosullar|kosullari|nitelikler)[\W]*$")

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


def with_codes(job: Job, position: Position, book: CodeBook | None) -> Position:
    """The position with one clause per qualification code: its official text.

    Only the book of the job's own round explains its codes.
    """
    if book is not None and book.round != job.code_round:
        book = None
    ids = {f"k{code}" for code in position.codes}
    clauses = [c for c in position.clauses if c.id not in ids]
    for code in dict.fromkeys(position.codes):
        meaning = book.codes.get(code) if book else None
        if meaning is None:
            text = (
                f"{code} kodunun anlamı {job.code_round or 'bu dönemin'} kod listesinde "
                "bulunamadı; resmî kılavuzdan kontrol edin."
            )
        else:
            text = f"Nitelik kodu {code}: {meaning.text} {meaning.detail}".strip()
        clauses.append(Clause(id=f"k{code}", text=text))
    return position.model_copy(update={"clauses": clauses})


# The round's guide also sets conditions for some institutions, posts and codes that
# neither the row nor the code texts carry, and the server does not attach them.
_GUIDE_UNREAD = (
    "Bütün kodlar profilinize uyuyor; kılavuzda bu kuruma özel şart olup olmadığına bakın."
)
_GUIDE_UNREAD_AFTER_REVIEW = (
    "Kodlar profilinize ve değerlendirmeye göre uyuyor; "
    "kılavuzda bu kuruma özel şart olup olmadığına bakın."
)
# Both claim that the codes are met: a list of what is unknown besides a failure drops them.
GUIDE_NOTES = (_GUIDE_UNREAD, _GUIDE_UNREAD_AFTER_REVIEW)


def unlisted_department(checks: list[Check], review: Review | None = None) -> bool:
    """The row accepts listed programmes only, and the saved department is in no list.

    The status stays open; a search can rank such a row last and count it apart.
    ``review`` is the one that fits now (``load_review``).
    """
    answered = review.answers if review else []
    confirmed = {a.clause_id for a in answered if a.verdict == Verdict.met}
    education = {
        c.condition.clause_id
        for c in checks
        if (code := code_of(c.condition)) and education_code(code)
    }
    return department_unlisted(checks) and not education & confirmed


def faculty_apart(checks: list[Check]) -> bool:
    """Is the person's faculty unlisted by a row that accepts equivalents?

    Such a row is neither refused nor recommended; a search counts it apart.
    """
    return any(
        c.verdict == Verdict.unknown and FACULTY_APART in c.reason for c in checks
    ) and not any(c.verdict == Verdict.not_met for c in checks)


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
        if BLOCK_HEADING.search(fold(clause.text)):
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
    own = {_post_named(c.text) for c in position.clauses if BLOCK_HEADING.search(fold(c.text))}
    for heading, *items in blocks:
        # A block the position shares half of may be its own, reworded.
        if headings[heading] not in own and 2 * len(repeated & set(items)) < len(items):
            repeated.update([heading, *items])
    return repeated


def _post_named(heading: str) -> str:
    return re.sub(r"^[0-9ivx]+\s*[-.)]\s*", "", bare_sentence(heading))


def clauses_to_review(
    job: Job, position: Position, checks: list[Check], *, female: bool = False
) -> ReviewClauses:
    # An open server check needs its clause answered, wherever the sentence is.
    open_ids = {c.condition.clause_id for c in checks if c.verdict == Verdict.unknown}
    elsewhere = _reviewed_elsewhere(job, position) - open_ids
    decided: dict[str | None, list[Check]] = {}
    for c in checks:
        decided.setdefault(c.condition.clause_id, []).append(c)
    own = _sorted_clauses(position.clauses, set(), open_ids, decided)
    shared = _sorted_clauses(job.clauses, elsewhere, open_ids, decided)

    # A shared sentence the position repeats goes where its copy went.
    verdicts = {bare_sentence(x.clause.text): x.verdict for x in own.settled}
    hidden = {bare_sentence(c.text) for c in own.procedural}
    for clause in list(shared.elsewhere):
        sentence = bare_sentence(clause.text)
        if sentence in verdicts:
            shared.settled.append(SettledClause(clause=clause, verdict=verdicts[sentence]))
        elif sentence in hidden:
            shared.procedural.append(clause)
        else:
            continue
        shared.elsewhere.remove(clause)
    if female:  # military duty asks nothing of them: nothing of it is left to read
        for found in (shared, own):
            found.procedural += [c for c in found.review if _military_only(c.text)]
            found.review = [c for c in found.review if not _military_only(c.text)]
    return ReviewClauses(
        review=shared.review + own.review,
        procedural=shared.procedural + own.procedural,
        settled=shared.settled + own.settled,
        elsewhere=shared.elsewhere,
        required_actions=shared.required_actions + own.required_actions,
    )


_ALSO_ASKS = re.compile(
    r"mezun|diploma|yasini|yasindan|kpss|tecrube|deneyim|sertifika|ehliyet|surucu|saglik"
    r"|sabika|mahkum|ikamet|boy\b|kilo|yabanci dil"
)


def _military_only(text: str) -> bool:
    sentences = sentences_of(text)
    return bool(sentences) and all("asker" in s and not _ALSO_ASKS.search(s) for s in sentences)


def _sorted_clauses(
    clauses: list[Clause],
    elsewhere: set[str],
    open_ids: set[str | None],
    decided: dict[str | None, list[Check]],
) -> ReviewClauses:
    result = ReviewClauses()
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
        own = decided.get(clause.id, [])
        if any(c.condition.value.options == [INFORMATION] for c in own) and all(
            c.verdict == Verdict.met for c in own
        ):
            result.procedural.append(clause)  # nothing is asked of the applicant
            continue
        if any(code_of(c.condition) for c in own):
            # A code is settled by its check alone; its wording is not read as text.
            covered = all(c.verdict != Verdict.unknown for c in own)
        else:
            covered = _covered(clause, own)
        if covered:
            failed = any(c.verdict == Verdict.not_met for c in own)
            verdict = Verdict.not_met if failed else Verdict.met
            result.settled.append(SettledClause(clause=clause, verdict=verdict))
            continue
        if clause.id in elsewhere:
            result.elsewhere.append(clause)
            continue
        # An appeal that lapses does not void the application.
        action = "itiraz" not in folded and bool(_REQUIRED_ACTION.search(folded))
        if action:
            result.required_actions.append(clause)
        nothing = clause.id not in open_ids and _states_nothing(clause)
        if not nothing:
            hidden = (
                _CONDITION_HINT.search(folded)
                or analyse(clause.text).conditions
                or _too_long(clause)
                or _refuses(sentences_of(clause.text))
            )
            if not in_procedure or hidden:
                result.review.append(clause)
                continue
        if not action:
            result.procedural.append(clause)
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


def _copies(job: Job, position: Position) -> dict[str, list[str]]:
    """The position's copies of each shareable parent clause."""
    mine: dict[str, list[str]] = {}
    for clause in position.clauses:
        mine.setdefault(bare_sentence(clause.text), []).append(clause.id)
    shared = _shareable(job)
    return {c.id: mine.get(bare_sentence(c.text), []) for c in job.clauses if c.id in shared}


def _shared_answers(store: Store, job: Job, position: Position, owner: str) -> list[ClauseReview]:
    """The parent's answers, also given to the position's copies of those sentences."""
    parent = _parent_answers(store, job, owner)
    copies = _copies(job, position)
    repeated = {
        ident: answer.model_copy(update={"clause_id": ident})
        for answer in parent
        for ident in copies[answer.clause_id]
    }
    return parent + list(repeated.values())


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
    parent = _shared_answers(store, job, position, owner)
    if not parent:
        return None
    return Review(position_id=position.id, profile_hash=owner, text_version=version, answers=parent)


# Facts about the person, not papers: unwritten means unknown, never "no".
_FACTS = {
    "kpss": r"\bkpss\b",
    "birth_date": r"\b(?:yas|yasi|yasinda|dogum)\b",
    "gender": r"\bcinsiyet",
    "military_status": r"\baskerlik",
    "residence_province": r"\bikamet",
}
_PAPER = re.compile(r"belge|ehliyet|sertifika|deneyim|tecrube|\bales\b|yabanci dil|silah")


def _as_unknown(
    answer: ClauseReview, text: str, own: list[Check], profile: Profile
) -> ClauseReview:
    """A "not_met" that rests only on a fact the person has not written is "unknown"."""
    if answer.verdict != Verdict.not_met or lacks_document(text, profile):
        return answer
    empty = {
        name
        for name in _FACTS
        if getattr(profile, name) in (None, []) and not (name == "kpss" and profile.kpss_none)
    }
    said = fold(answer.reason)
    of_server = {
        name
        for c in own
        if c.verdict == Verdict.unknown and (name := _missing_field(c.condition, profile))
    }
    named = any(re.search(_FACTS[name], said) for name in empty)
    # A sentence the server read whole asks nothing but that fact.
    whole = bool(of_server & empty) and analyse(text).complete
    if _PAPER.search(said) or not (named or whole):
        return answer
    return answer.model_copy(update={"verdict": Verdict.unknown})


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
    female = profile.gender == "female"
    needed = clauses_to_review(job, position, checks, female=female)
    required = [c.id for c in needed.review]
    allowed = {c.id for c in job.clauses + position.clauses}  # real ids; the rest are invented
    given = Counter(a.clause_id for a in answers)
    owner = profile_hash(profile, education_indexes)
    reused = [
        a
        for a in _shared_answers(store, job, position, owner)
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

    texts = {c.id: c.text for c in job.clauses + position.clauses}
    answers = [
        _as_unknown(
            a,
            texts[a.clause_id],
            [c for c in checks if c.condition.clause_id == a.clause_id],
            profile,
        )
        for a in answers
    ]
    review = Review(
        position_id=position.id,
        profile_hash=owner,
        text_version=text_version,
        answers=reused + answers,
        saved_at=now,
    )
    store.save_review(review)
    _share_with_siblings(store, job, position, owner, answers, now)
    eligibility = final_status(job, position, profile, checks, review, education_indexes)
    return ReviewResult(review=review, eligibility=eligibility)


def _share_with_siblings(
    store: Store,
    job: Job,
    position: Position,
    owner: str,
    answers: list[ClauseReview],
    now: datetime,
) -> None:
    # An answer on a copy speaks for the parent clause it copies.
    speaks_for: dict[str, list[str]] = {ident: [ident] for ident in _shareable(job)}
    for parent, copies in _copies(job, position).items():
        for copy in copies:
            speaks_for.setdefault(copy, []).append(parent)
    merged = {a.clause_id: a for a in _parent_answers(store, job, owner)}
    doubted: set[str] = set()
    for answer in answers:
        for ident in speaks_for.get(answer.clause_id, []):
            if answer.verdict == Verdict.met:
                merged[ident] = answer.model_copy(update={"clause_id": ident})
            else:
                doubted.add(ident)  # a later doubt withdraws it
    for ident in doubted:
        merged.pop(ident, None)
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


def _missing_field(condition: Condition, profile: Profile) -> str | None:
    """The empty profile field that keeps a check of this condition from being decided."""
    kind = condition.kind
    if kind == ConditionKind.qualification:
        # A certificate or a health report has no profile field.
        name = {"education": "educations", "kpss": "kpss"}.get(condition.value.options[0])
        if name is None:
            return None
    elif kind in UNIVERSAL_KINDS:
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
            ConditionKind.faculty: "faculty",
            ConditionKind.licence: "driving_licences",
            ConditionKind.residence: "residence_province",
            ConditionKind.ales: "ales",
            ConditionKind.experience: "experience",
            ConditionKind.language: "languages",
            ConditionKind.quota_type: "disability",
        }[kind]
    if name == "faculty":  # held by the diplomas, and asked only of a degree
        lower = list(EducationLevel)[: list(EducationLevel).index(EducationLevel.lisans)]
        degrees = [e for e in profile.educations if e.level not in lower]
        said = degrees and all(e.faculty for e in degrees)
        return None if said else name
    value = getattr(profile, name)
    return name if value is None or value == [] else None


_ARMED = re.compile(r"\bsilahli\b(?! kuvvet)")


def _unarmed_card(job: Job, position: Position, profile: Profile) -> str | None:
    """An armed post, and the only security card on record is the unarmed one."""
    cards = [f for c in profile.certificates if "guvenlik" in (f := fold(c))]
    if not any("silahsiz" in c for c in cards) or any(_ARMED.search(c) for c in cards):
        return None
    codes = {f"k{code}" for code in position.codes}
    written = [fold(c.text) for c in position.clauses if c.id in codes]
    said = [fold(position.title), *(t for t in written if "guvenlik" in t)]
    if not any(_ARMED.search(t) and "silahsiz" not in t for t in said):
        return None
    return (
        "Bu kadro silahlı güvenlik görevi; kayıtlı belgeniz “silahsız”, uygunluğunu kontrol edin."
    )


def _quoted(texts: dict[str, str], clause_id: str | None, reason: str) -> str:
    text = texts.get(clause_id or "")
    return reason if text is None else f"{reason} İlandaki cümle: “{text}”"


_FACULTY = re.compile(r"\bogretim uye|\bogr\.? ?uye|\bdocent|\bprofesor|\bprof\.")
# A title that also names other posts, or people who assist one, is not only a faculty post.
_NOT_FACULTY = re.compile(r"gorevli|disinda|personel|memur|isci|sekreter")


def _faculty_post(position: Position, profile: Profile, indexes: list[int] | None) -> str | None:
    """A faculty post needs a doctorate or a specialty by law, whatever the ad says."""
    title = fold(position.title)
    if not _FACULTY.search(title) or _NOT_FACULTY.search(title):
        return None
    order = list(EducationLevel)
    own = [e.level for n, e in enumerate(profile.educations) if indexes is None or n in indexes]
    if (
        not own
        or (top := max(own, key=order.index)) not in order[: order.index(EducationLevel.lisans)]
    ):
        return None
    return (
        "Öğretim üyeliği kadrosu doktora veya uzmanlık ister; kayıtlı en yüksek öğreniminiz "
        f"{LEVEL_NAMES[top]}."
    )


def _other_rows(
    position: Position, texts: dict[str, str], answers: dict[str, ClauseReview]
) -> set[str]:
    """Programme sentences of the other rows of a table, once the row's own is met.

    The official text carries every row's requirement. A Kamu İK row names its
    departments, so its sentence can be told from the others'.
    """
    listed = [fold(d) for d in position.structured.departments]
    if not position.id.startswith(f"{SourceName.kamu_ik.value}:") or not listed:
        return set()
    programmes = {i: fold(t) for i, t in texts.items() if _PROGRAMME.search(fold(t))}
    named = {i for i, t in programmes.items() if any(d in t for d in listed)}
    if not any(i in answers and answers[i].verdict == Verdict.met for i in named):
        return set()
    return {
        i
        for i in programmes.keys() - named
        if i in answers and answers[i].verdict == Verdict.not_a_condition
    }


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
            if c.verdict == Verdict.unknown and (name := _missing_field(c.condition, profile))
        }
    )

    if profile.kpss_none:  # they have told us: there is nothing to add
        missing = [name for name in missing if name != "kpss"]
    warning = _unarmed_card(job, position, profile)
    names = [c.reason for c in checks if c.verdict == Verdict.met and CHECK_NAME in c.reason]

    def result(status: Status, by: str, reasons: list[str]) -> Eligibility:
        if status != Status.not_eligible:
            said = [r for r in names if r not in reasons]
            reasons = [*([warning] if warning else []), *said, *reasons]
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
    if short_of := _faculty_post(position, profile, education_indexes):
        rejected.insert(0, short_of)
    if rejected:
        return result(Status.not_eligible, "server", rejected)

    current = review is not None and (
        review.position_id == position.id
        and review.profile_hash == profile_hash(profile, education_indexes)
        and review.text_version == text_version_of(job, position)
    )
    answers = {a.clause_id: a for a in review.answers} if review and current else {}
    # No answer decides a code whose meaning is not known.
    unreadable = {
        c.condition.clause_id for c in checks if c.condition.value.options == [UNREADABLE]
    }
    # One education code of a row is enough: a "no" counts only when all are "no".
    education = {
        c.condition.clause_id: c
        for c in checks
        if (code := code_of(c.condition)) and education_code(code)
    }
    refused = {i for i, c in education.items() if c.verdict == Verdict.not_met}
    refused |= {i for i in education if i in answers and answers[i].verdict == Verdict.not_met}
    ignored = set(unreadable) | (set(education) if len(refused) < len(education) else set())
    # A faculty the ad does not list, where equivalents are accepted: never "not eligible".
    apart = {c.condition.clause_id or "" for c in checks if FACULTY_APART in c.reason}
    ignored |= apart
    proven = any(
        i in answers
        and answers[i].verdict == Verdict.met
        and i not in unreadable
        and c.condition.value.options[:1] != [UNREADABLE]
        and str(code_of(c.condition)) not in profile.codes_not_met
        and not _missing_field(c.condition, profile)
        for i, c in education.items()
    )
    failed = [
        _quoted(texts, a.clause_id, a.reason)
        for a in answers.values()
        if a.verdict == Verdict.not_met and a.clause_id not in ignored
    ]
    if failed:
        return result(Status.not_eligible, "ai", failed)

    # An identical sentence answered "met" elsewhere speaks for its copies too.
    met_texts = {
        bare_sentence(texts[i]): a
        for i, a in answers.items()
        if a.verdict == Verdict.met and i in texts
    }
    copies = {i: met_texts[s] for i, t in texts.items() if (s := bare_sentence(t)) in met_texts}
    settling = copies | answers
    doubted = {
        bare_sentence(texts[i])
        for i, a in answers.items()
        if a.verdict != Verdict.met and i in texts
    }

    other_rows = _other_rows(position, texts, answers)
    first: list[str] = []  # one of each kind of open requirement, so that a short list names all
    again: list[str] = []
    named: set[str] = set()
    for c in checks:
        ident = c.condition.clause_id or ""
        answer = settling.get(ident)
        # A review reads the sentence; it cannot supply what the profile does not record.
        supplied = not _missing_field(c.condition, profile)
        dismissed = False  # read, but not confirmed as met
        if c.condition.kind in _SETTLED_BY_REVIEW:
            settled = answer is not None and answer.verdict != Verdict.unknown
        else:
            # Only "met": calling a requirement "no condition" must not wave it through.
            sentence = bare_sentence(texts.get(ident, ""))
            confirmed = answer is not None and answer.verdict == Verdict.met
            settled = confirmed and supplied and sentence not in doubted
            read = answer is not None and answer.verdict != Verdict.unknown
            dismissed = read and supplied and not settled
        if ident in unreadable or FACULTY_APART in c.reason:
            settled = False
        elif (ident in education and proven) or (
            c.condition.kind == ConditionKind.education and ident in other_rows
        ):
            settled = True
        # An "unknown" answer says why in its own words; the server adds nothing.
        own = answers.get(ident)
        answered = c.condition.value.options == [UNCLEAR] and supplied and own is not None
        if answered and own is not None and own.verdict == Verdict.unknown:
            continue
        if c.verdict == Verdict.unknown and not settled:
            reason = c.reason
            if dismissed:
                reason = (
                    f"{ident} cümlesi (“{short(texts.get(ident, ''), 40)}”) değerlendirmede "
                    f"doğrulanmadı; resmî ilandan kontrol edin. {reason}"
                )
            # A code's number says nothing; show what the guide says it means.
            if dismissed or code_of(c.condition) or c.condition.value.options == [UNCLEAR]:
                reason = _quoted(texts, ident, reason)
            (again if c.reason in named else first).append(reason)
            named.add(c.reason)
    open_reasons = first + again
    open_reasons += [
        _quoted(texts, a.clause_id, a.reason)
        for a in answers.values()
        if a.verdict == Verdict.unknown
    ]
    if job.source == SourceName.kamu_ik:
        open_reasons.append("Yalnız Kamu İK kaydı var; şartları resmî ilandan kontrol edin.")
    elif job.text_status != "ok" or not (job.clauses or position.clauses):
        open_reasons.append("Resmî ilan metni okunamadı; resmî ilandan kontrol edin.")
    placement = job.source == SourceName.osym
    # Sorting the sentences is slow, and a search judges every row: only when it can matter.
    # An open table row has its open sentence unread; that needs no sorting.
    open_row = (
        placement
        and not current
        and any(c.verdict == Verdict.unknown and c.condition.clause_id in texts for c in checks)
    )
    unread: list[Clause] = []
    if open_row:
        open_reasons.append("Şart cümleleri henüz değerlendirilmedi.")
    elif current or placement:
        female = profile.gender == "female"
        needed = clauses_to_review(job, position, checks, female=female).review
        unread = [c for c in needed if c.id not in answers]
    if not current and not open_row:
        # A table row the server has judged in full has no sentence left to read.
        if unread or not placement:
            open_reasons.append("Şart cümleleri henüz değerlendirilmedi.")
    elif current and unread:
        open_reasons.append("Bazı şart cümleleri henüz değerlendirilmedi.")
    if placement and not open_reasons:
        # A code the server could not prove was closed by the assistant's answer.
        by_review = any(c.verdict == Verdict.unknown for c in checks)
        open_reasons = [_GUIDE_UNREAD_AFTER_REVIEW if by_review else _GUIDE_UNREAD]
    # An empty review has read nothing and is not named as the judge.
    judge = "ai" if answers else "server"
    if open_reasons:
        return result(Status.maybe, judge, open_reasons)

    met = [c.reason for c in checks if c.verdict == Verdict.met]
    if not met and not answers:
        empty = "Doğrulanmış hiçbir şart yok; resmî ilandan kontrol edin."
        return result(Status.maybe, "server", [empty])
    remaining = ["Kalan şart cümleleri sağlanıyor."] if answers else []
    return result(Status.eligible, judge, [*met, *remaining])
