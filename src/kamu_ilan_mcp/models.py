"""Shared models for every layer.

Identifiers, so that all sources agree:

* ``Job.id`` is ``"{source}:{source_key}"``; see :func:`job_id`.
* ``Position.id`` is ``"{job.id}#{n}"`` with ``n`` starting at 1; see :func:`position_id`.
* ``Job.clauses`` use ids ``c1..cn``; the clauses of the n-th position use ``p{n}c1..``,
  so parent and position clauses never collide.
"""

import re
import unicodedata
from collections.abc import Iterator
from datetime import date
from enum import StrEnum
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

ISTANBUL = ZoneInfo("Europe/Istanbul")


class SourceName(StrEnum):
    sbb = "sbb"
    kariyer_kapisi = "kariyer_kapisi"
    kamu_ik = "kamu_ik"
    osym = "osym"  # central placement tables


class EducationLevel(StrEnum):
    """Members are declared from lowest to highest."""

    okur_yazar = "okur_yazar"
    ilkokul = "ilkokul"
    ortaokul = "ortaokul"
    lise = "lise"
    onlisans = "onlisans"
    lisans = "lisans"
    yuksek_lisans = "yuksek_lisans"
    doktora = "doktora"


class Verdict(StrEnum):
    met = "met"
    not_met = "not_met"
    unknown = "unknown"
    not_a_condition = "not_a_condition"


class Status(StrEnum):
    eligible = "eligible"
    maybe = "maybe"
    not_eligible = "not_eligible"


class TrackState(StrEnum):
    saved = "saved"
    applied = "applied"
    awaiting_exam = "awaiting_exam"
    concluded = "concluded"
    ignored = "ignored"


class JobType(StrEnum):
    surekli_isci = "surekli_isci"
    gecici_isci = "gecici_isci"
    isci = "isci"  # worker, permanence not stated
    sozlesmeli = "sozlesmeli"
    memur = "memur"
    akademik = "akademik"
    askeri = "askeri"
    diger = "diger"


class InstitutionType(StrEnum):
    belediye = "belediye"
    universite = "universite"
    vakif_universitesi = "vakif_universitesi"
    bakanlik = "bakanlik"
    kurum = "kurum"
    diger = "diger"


class ApplicationMethod(StrEnum):
    sahsen = "sahsen"
    posta = "posta"
    e_posta = "e_posta"
    e_devlet = "e_devlet"
    kurum_sitesi = "kurum_sitesi"
    kariyer_kapisi = "kariyer_kapisi"
    iskur = "iskur"
    osym = "osym"
    diger = "diger"


TextStatus = Literal["ok", "missing", "unreadable"]
Gender = Literal["female", "male"]
MilitaryStatus = Literal["completed", "exempt", "postponed", "not_completed"]
KpssRequirement = Literal[
    "gerekli", "gerekmez", "girmeyen_puani_sayilir", "belirtilmemis", "belirsiz"
]
QuotaType = Literal["engelli", "eski_hukumlu"]
Duration = Literal["daimi", "gecici"]


def job_id(source: SourceName, source_key: str) -> str:
    return f"{source.value}:{source_key}"


def position_id(job: str, number: int) -> str:
    return f"{job}#{number}"


# --- Announcements -----------------------------------------------------------


class Clause(BaseModel):
    id: str
    text: str


class PlaceSet(BaseModel):
    """Canonical Turkish province and district names."""

    provinces: set[str] = Field(default_factory=set)
    districts: set[str] = Field(default_factory=set)
    nationwide: bool = False
    unknown: bool = False


class AlesRequirement(BaseModel):
    required: bool = False
    min_score: float | None = None
    types: list[str] = Field(default_factory=list)  # sayisal, sozel, esit_agirlik


class PositionDetails(BaseModel):
    """Structured fields a source states separately from the announcement text.

    ``None`` or an empty list always means "not stated", never "no requirement".
    """

    provinces: list[str] = Field(default_factory=list)
    education: EducationLevel | None = None
    kpss_requirement: KpssRequirement | None = None
    kpss_types: list[str] = Field(default_factory=list)  # "P3", "P93"
    kpss_min: float | None = None
    age_min: int | None = None
    age_max: int | None = None
    gender: Gender | None = None
    licences: list[str] = Field(default_factory=list)  # "B"; "*" means any class
    experience_required: bool | None = None
    experience_years: float | None = None
    residence: str | None = None
    departments: list[str] = Field(default_factory=list)
    language_min: float | None = None
    ales: AlesRequirement | None = None
    military: Literal["tamam", "tecil"] | None = None
    duration: Duration | None = None
    quota_type: QuotaType | None = None


class Position(BaseModel):
    id: str
    title: str
    count: int | None = None
    places: PlaceSet = Field(default_factory=lambda: PlaceSet(unknown=True))
    text: str = ""
    clauses: list[Clause] = Field(default_factory=list)
    structured: PositionDetails = Field(default_factory=PositionDetails)
    codes: list[str] = Field(default_factory=list)  # ÖSYM qualification codes of the row
    osym_code: str | None = None  # the code of the row itself, used in preferences
    # What Kamu İK states where the official record states no job type. Only the
    # job-type filter reads it, so that no verdict rests on it.
    borrowed_job_type: JobType | None = None
    # An attached row of an announcement whose listed rows all name this one post.
    sole_post: bool = Field(default=False, exclude_if=lambda value: not value)


class Job(BaseModel):
    id: str
    source: SourceName
    source_key: str
    institution: str
    title: str
    job_type: JobType | None = None
    institution_type: InstitutionType | None = None
    application_methods: list[ApplicationMethod] = Field(default_factory=list)
    application_url: str | None = None
    published: date | None = None
    opens_at: AwareDatetime | None = None
    closes_at: AwareDatetime | None = None
    close_time_known: bool = False
    # Set on a merged view: the hour another source states for the same day.
    hour_elsewhere: AwareDatetime | None = None
    official_url: str
    official_search_title: str | None = None
    text: str = ""
    clauses: list[Clause] = Field(default_factory=list)
    positions: list[Position] = Field(default_factory=list)
    cancelled: bool = False
    text_status: TextStatus = "ok"
    fingerprint: str = ""  # copied from the JobRef that produced this job
    fetched_at: AwareDatetime | None = None  # set by the store when saved
    code_round: str | None = None  # the round whose code book explains the codes
    missing: bool = False  # set by the store: gone from two complete listings


class Conflict(BaseModel):
    field: str
    kept: str | None
    other: str | None
    source: SourceName  # where ``other`` came from


class MergedJob(BaseModel):
    id: str
    primary: Job
    sources: list[Job]
    conflicts: list[Conflict] = Field(default_factory=list)
    cancelled: bool = False
    notices: list[Job] = Field(default_factory=list)
    # Merged ids that may be this same announcement but could not be proven to be.
    possible_duplicates: list[str] = Field(default_factory=list)
    # Ids of unattached cancellations or extensions that may concern this job.
    related_notices: list[str] = Field(default_factory=list)


# --- Qualification codes -----------------------------------------------------

CodeLevel = Literal["ortaogretim", "onlisans", "lisans", "ozel"]


class QualificationCode(BaseModel):
    """What one code means in one round; codes may change between rounds."""

    code: str
    text: str  # the official wording
    level: CodeLevel
    programs: list[str] = Field(default_factory=list)  # accepted programmes of study
    detail: str = ""  # the text a "Bakınız" code points to


class CodeBook(BaseModel):
    round: str  # "KPSS-2026/2"
    codes: dict[str, QualificationCode] = Field(default_factory=dict)


# --- Profile and goals -------------------------------------------------------


def upper(text: str) -> str:
    """Upper case the Turkish way: "lisans" becomes "LİSANS"."""
    return text.replace("i", "İ").upper()


class _UserModel(BaseModel):
    """User input: unknown keys are refused and values never appear in errors."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Education(_UserModel):
    level: EducationLevel
    department: str | None = None
    graduated_on: date | None = None
    # The faculty of this diploma, never a university. Left out while empty; the store
    # keeps it apart so that older versions can still read the profile.
    faculty: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("faculty")
    @classmethod
    def _faculty(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None or _is_stored(info) or not value.strip():
            return value or None
        from .faculty import normalise  # text imports this module

        if name := normalise(value):
            return name
        raise ValueError(
            "Fakülte adı anlaşılamadı; tam adını yazın (ör. İktisadi ve İdari Bilimler Fakültesi)."
        )


class Kpss(_UserModel):
    year: int | None = None
    type: str
    score: float = Field(ge=0, le=100)

    @field_validator("type")
    @classmethod
    def _upper(cls, value: str) -> str:
        return upper(value.strip())


class AlesScore(_UserModel):
    year: int | None = None
    type: str | None = None  # sayisal, sozel, esit_agirlik
    score: float = Field(ge=0, le=100)


class Language(_UserModel):
    name: str
    exam: str | None = None
    score: float | None = None
    level: str | None = None


class Experience(_UserModel):
    field: str
    years: float = Field(ge=0)


_FORBIDDEN_FACT_KEYS = (
    "kimlikno",
    "kimliknumara",
    "tckimlik",
    "tckn",
    "tcno",
    "sifre",
    "parola",
    "password",
    "passwd",
    "nationalid",
    "identityno",
    "identitynumber",
)


_REFUSAL = "T.C. kimlik numarası ve şifre kaydedilmez."
# Digits with any spacing, dots or dashes between them.
_DIGIT_RUN = re.compile(r"\d(?:[\s.\-\u2010-\u2015\u2212]*\d)*")
_PHONE = re.compile(r"(?:00)?90[2-5]\d{9}")  # a Turkish number with its country code
# Ids of announcements and positions, which may hold long rows of digits.
_ANNOUNCEMENT_ID = re.compile(
    r"\b(?:sbb:[0-9a-f]{16}|kamu_ik:[0-9a-f]{10}|(?:osym:)?20\d\d-\d{1,2}-[0-9a-f]{10}"
    r"|(?:kariyer_kapisi:)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b",
    re.IGNORECASE,
)
# Folded text: "sifrem ..." or "parola: ...", not a mention of passwords as a subject.
_SECRET = re.compile(
    r"\b(?:sifre|parola|password|passwd)(?:m|n|niz|miz|si|msi)? ?(?:[:=]|\bis\b) ?\S"
    r"|\b(?:sifrem|parolam|sifremiz|parolamiz|my password)\b"
)


def _is_national_id(number: str) -> bool:
    if len(number) != 11:
        return False
    digits = [int(ch) for ch in number]
    tenth = (sum(digits[0:9:2]) * 7 - sum(digits[1:8:2])) % 10
    return digits[0] != 0 and digits[9] == tenth and digits[10] == sum(digits[:10]) % 10


def _holds_national_id(text: str) -> bool:
    for run in _DIGIT_RUN.findall(_ANNOUNCEMENT_ID.sub(" ", text)):
        groups = re.findall(r"\d+", run)
        digits = "".join(groups)
        if _PHONE.fullmatch(digits):
            continue
        # The ID may sit next to another number: try every span of whole groups.
        for start in range(len(groups)):
            joined = ""
            for group in groups[start : start + 12]:
                joined += group
                if len(joined) > 12:
                    break
                if _is_national_id(joined):
                    return True
                # One digit too many, where the twelve clearly belong together.
                if (
                    len(joined) == 12
                    and joined in (group, digits)
                    and (_is_national_id(joined[:11]) or _is_national_id(joined[1:]))
                ):
                    return True
    return False


def refuse_national_id(value: str) -> None:
    """Raise ValueError if the text holds a Turkish national ID or a password.

    The value is never echoed.
    """
    from .text import fold  # text imports this module

    plain = unicodedata.normalize("NFKC", value)
    plain = "".join(ch for ch in plain if unicodedata.category(ch) != "Cf")  # zero width
    if _holds_national_id(plain) or _SECRET.search(fold(plain)):
        raise ValueError(_REFUSAL)


# --- what user data may hold -------------------------------------------------

# Validation context for data that is already saved: it must always load.
STORED = {"stored": True}
MAX_ITEMS = 200
MAX_TEXT = 2000
MAX_NAME = 200  # goal and fact names
MAX_FILTERS = 50


def _is_stored(info: ValidationInfo) -> bool:
    return bool(info.context and info.context.get("stored"))


def _texts(value: object) -> Iterator[str]:
    """Every string in dumped data; refuses oversized lists, dicts and strings."""
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            raise ValueError(f"Bir metin en fazla {MAX_TEXT} karakter olabilir.")
        yield value
    elif isinstance(value, (dict, list, set, tuple)):
        if len(value) > MAX_ITEMS:
            raise ValueError(f"Bir listede en fazla {MAX_ITEMS} öğe olabilir.")
        items = [*value, *value.values()] if isinstance(value, dict) else value
        for item in items:
            yield from _texts(item)


def _check_input(model: BaseModel) -> None:
    for text in _texts(model.model_dump(warnings=False)):
        refuse_national_id(text)


class Profile(_UserModel):
    educations: list[Education] = Field(default_factory=list)
    kpss: list[Kpss] = Field(default_factory=list)
    # The user said they have no score; an empty list alone means "not told". Left out
    # while false, so stored profiles and their review hashes do not change.
    kpss_none: bool = Field(default=False, exclude_if=lambda value: not value)
    birth_date: date | None = None
    residence_province: str | None = None
    residence_district: str | None = None
    residence_since: date | None = None
    gender: Gender | None = None
    military_status: MilitaryStatus | None = None
    driving_licences: list[str] = Field(default_factory=list)
    languages: list[Language] = Field(default_factory=list)
    ales: list[AlesScore] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    certificates: list[str] = Field(default_factory=list)
    disability: bool | None = None
    former_convict: bool | None = None
    general_conditions_confirmed_on: date | None = None
    facts: dict[str, str] = Field(default_factory=dict)  # reusable answers
    codes: list[str] = Field(default_factory=list)  # qualification codes the user meets
    codes_not_met: list[str] = Field(default_factory=list)

    @field_validator("driving_licences")
    @classmethod
    def _upper_licences(cls, value: list[str]) -> list[str]:
        return [upper(item.strip()) for item in value]

    @field_validator("codes", "codes_not_met")
    @classmethod
    def _bare_codes(cls, value: list[str]) -> list[str]:
        return [code for item in value if (code := item.strip())]

    @model_validator(mode="after")
    def _safe(self, info: ValidationInfo) -> "Profile":
        if self.kpss:
            self.kpss_none = False
        if _is_stored(info):
            return self
        from .text import fold  # text imports this module

        _check_input(self)
        for key in self.facts:
            if len(key) > MAX_NAME:
                raise ValueError(f"Bilgi adı en fazla {MAX_NAME} karakter olabilir.")
            squashed = "".join(ch for ch in fold(key) if ch.isalnum())
            if any(word in squashed for word in _FORBIDDEN_FACT_KEYS):
                raise ValueError(_REFUSAL)
        return self


def _new_id() -> str:
    # The letter in the middle keeps any digit run too short to look like a national ID.
    digits = uuid4().hex[:12]
    return f"{digits[:6]}g{digits[6:]}"


FilterOp = Literal["in", "contains", "gte", "lte", "is"]
# "all": every value; "only": nothing outside the values. The tools offer them once
# the filters understand them.
SetOp = Literal["all", "only"]
Effect = Literal["must", "prefer", "exclude"]
SortOrder = Literal["best", "deadline", "newest"]


class Filter(BaseModel):
    id: str = Field(default_factory=_new_id)
    field: str  # a name from filters.FIELDS; unknown names are kept, not rejected
    op: FilterOp | SetOp = "in"
    values: list[str]
    effect: Effect = "must"
    active: bool = True
    include_unknown: bool = False
    group: str | None = None  # filters of one group are joined with OR


class Goal(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    id: str = Field(default_factory=_new_id)
    name: str
    active: bool = True
    education_indexes: list[int] | None = None  # positions in Profile.educations
    filters: list[Filter] = Field(default_factory=list)
    sort: SortOrder = "best"
    limit: int = Field(default=5, ge=1)
    show_not_eligible: bool = False

    @model_validator(mode="after")
    def _safe(self, info: ValidationInfo) -> "Goal":
        if _is_stored(info):
            return self
        _check_input(self)
        if len(self.name) > MAX_NAME:
            raise ValueError(f"Hedef adı en fazla {MAX_NAME} karakter olabilir.")
        if len(self.filters) > MAX_FILTERS:
            raise ValueError(f"Bir hedefte en fazla {MAX_FILTERS} filtre olabilir.")
        return self


# --- Conditions, review and status ------------------------------------------


class ConditionKind(StrEnum):
    education = "education"
    education_excluded = "education_excluded"
    department = "department"
    kpss = "kpss"
    age = "age"
    gender = "gender"
    military = "military"
    faculty = "faculty"
    licence = "licence"
    residence = "residence"
    ales = "ales"
    experience = "experience"
    language = "language"
    quota_type = "quota_type"
    citizenship = "citizenship"
    public_rights = "public_rights"
    conviction = "conviction"
    pension = "pension"
    contract_termination = "contract_termination"
    qualification = "qualification"  # one ÖSYM qualification code


class ConditionValue(BaseModel):
    """Only the fields that matter for the condition's kind are filled."""

    levels: list[EducationLevel] = Field(default_factory=list)
    mode: Literal["at_least", "exactly", "graduate"] | None = None
    options: list[str] = Field(default_factory=list)  # KPSS types, licences, provinces, ...
    minimum: float | None = None
    maximum: float | None = None
    exam_years: list[int] = Field(default_factory=list)
    reference_date: date | None = None
    born_on_or_after: date | None = None
    boundary_inclusive: bool = False  # birthday on the reference date is still accepted
    not_mandatory: bool = False  # "girmeyen puani sayilir"
    # A structured KPSS entry that does not clearly require a score.
    not_stated: bool = Field(default=False, exclude_if=lambda value: not value)
    # A faculty limit: equivalents are accepted, or departments are accepted beside it.
    or_equivalent: bool = Field(default=False, exclude_if=lambda value: not value)
    other_ways: bool = Field(default=False, exclude_if=lambda value: not value)
    # Taken from the announcement for a listing row attached to it: never refuses.
    borrowed: bool = Field(default=False, exclude_if=lambda value: not value)


class Condition(BaseModel):
    kind: ConditionKind
    value: ConditionValue = Field(default_factory=ConditionValue)
    clause_id: str | None = None
    source: Literal["text", "structured"] = "text"


class Check(BaseModel):
    condition: Condition
    verdict: Verdict
    reason: str


def _require_reason(verdict: Verdict, reason: str) -> None:
    if verdict in (Verdict.not_met, Verdict.unknown) and not reason.strip():
        raise ValueError("'not_met' ve 'unknown' cevapları için gerekçe zorunlu.")


class ClauseReview(BaseModel):
    clause_id: str
    verdict: Verdict
    reason: str = ""

    @model_validator(mode="after")
    def _reason(self) -> "ClauseReview":
        _require_reason(self.verdict, self.reason)
        return self


class ReviewGroup(BaseModel):
    verdict: Verdict
    clause_ids: list[str]
    reason: str = ""

    @model_validator(mode="after")
    def _reason(self) -> "ReviewGroup":
        _require_reason(self.verdict, self.reason)
        return self


class Review(BaseModel):
    """Stored AI answers. ``position_id`` may also be a job id for parent clauses."""

    position_id: str
    profile_hash: str
    text_version: str
    answers: list[ClauseReview]
    saved_at: AwareDatetime | None = None


class Eligibility(BaseModel):
    status: Status
    decided_by: Literal["server", "ai"]
    reasons: list[str] = Field(default_factory=list)
    missing_profile_fields: list[str] = Field(default_factory=list)


class SettledClause(BaseModel):
    """A sentence the server decided in full, so that no answer is needed."""

    clause: Clause
    verdict: Verdict  # "met" or "not_met"


class ReviewClauses(BaseModel):
    """``review`` must be answered; the other lists are for showing only."""

    review: list[Clause] = Field(default_factory=list)
    procedural: list[Clause] = Field(default_factory=list)  # what the institution does
    settled: list[SettledClause] = Field(default_factory=list)
    # Read at the position's own copy, or about other positions only.
    elsewhere: list[Clause] = Field(default_factory=list)
    # The application is void without this action; may also be in ``review``.
    required_actions: list[Clause] = Field(default_factory=list)


class ReviewResult(BaseModel):
    review: Review
    eligibility: Eligibility | None = None


# --- Filtering, search and tracking -----------------------------------------


class Candidate(BaseModel):
    job: Job
    position: Position
    sources: list[SourceName] = Field(default_factory=list)
    status: Status | None = None
    # The department lists of every row of the announcement, this one's included.
    ad_departments: list[str] = Field(default_factory=list)
    diploma_levels: list[str] = Field(default_factory=list)  # of the diplomas judged with


class FilterResult(BaseModel):
    kept: list[Candidate] = Field(default_factory=list)
    nationwide: list[Candidate] = Field(default_factory=list)
    unknown_place: list[Candidate] = Field(default_factory=list)
    unknown_counts: dict[str, int] = Field(default_factory=dict)  # by filter field
    removed_by_filter: dict[str, int] = Field(default_factory=dict)  # by filter id
    prefer_hits: dict[str, int] = Field(default_factory=dict)  # by position id


class OptionCount(BaseModel):
    value: str
    count: int


class SourceHealth(BaseModel):
    """What the store remembers about one source."""

    name: SourceName
    ok: bool
    error: str | None = None
    last_attempt: AwareDatetime | None = None
    last_success: AwareDatetime | None = None
    unread: int = 0


class SourceStatus(BaseModel):
    """What is reported to the user about one source."""

    name: SourceName
    enabled: bool = True
    ok: bool | None = None  # None: not tried yet
    error: str | None = None
    last_attempt: AwareDatetime | None = None
    last_success: AwareDatetime | None = None
    unread: int = 0
    total: int = 0
    refreshing: bool = False
    note: str | None = None  # Turkish: a normal state worth telling, not an error


class SourceSyncResult(BaseModel):
    name: SourceName
    ok: bool
    error: str | None = None
    listed: int = 0
    fetched: int = 0
    failed: int = 0
    missing: int = 0


class SyncReport(BaseModel):
    lease_acquired: bool = True
    results: list[SourceSyncResult] = Field(default_factory=list)


class TrackedJob(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    job_id: str
    state: TrackState
    note: str = ""
    updated_at: AwareDatetime
    deadline: AwareDatetime | None = None  # snapshot taken when saved
    cancelled: bool = False  # snapshot taken when saved

    @field_validator("note")
    @classmethod
    def _bounded(cls, value: str, info: ValidationInfo) -> str:
        if not _is_stored(info) and len(value) > MAX_TEXT:
            raise ValueError(f"Not en fazla {MAX_TEXT} karakter olabilir.")
        return value


class TrackedChange(BaseModel):
    job_id: str
    institution: str
    title: str
    kind: Literal["deadline_moved", "cancelled"]
    old_deadline: AwareDatetime | None = None
    new_deadline: AwareDatetime | None = None


class CodeFit(BaseModel):
    """The qualification codes of one row against the profile."""

    codes: list[str] = Field(default_factory=list)
    met: list[str] = Field(default_factory=list)
    open: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)  # another education code is met
    info: list[str] = Field(default_factory=list)  # says something, asks nothing
    unlisted: list[str] = Field(default_factory=list)  # open: the department is not listed
    reasons: dict[str, str] = Field(default_factory=dict)  # why a code is open
    meanings: dict[str, str] = Field(default_factory=dict)
    known: bool = True  # False: there is no profile to compare with

    @property
    def full(self) -> bool:
        return self.known and bool(self.codes) and not (self.open or self.failed)


class PositionResult(BaseModel):
    position: Position
    eligibility: Eligibility | None = None  # None without a profile
    conditions: list[Condition] = Field(default_factory=list)
    prefer_hits: int = 0
    goal_id: str | None = None  # the goal whose diploma choice this was judged with
    codes: CodeFit | None = None


class SearchItem(BaseModel):
    job: MergedJob
    positions: list[PositionResult]
    goal_names: list[str] = Field(default_factory=list)
    is_new: bool = False
    tracking: TrackState | None = None
    notes: list[str] = Field(default_factory=list)  # Turkish, user-visible
    # Position ids whose content (all or part) is not the official announcement's.
    details_from: dict[str, SourceName] = Field(default_factory=dict)
    # Reasons that only say a profile field is empty; reported once for the whole list.
    common_reasons: list[str] = Field(default_factory=list)
    rows: int = 0  # positions of the announcement that fit the search, all of them
    # Something is still unread or unstated: to be checked before it counts as fitting.
    undecided: bool = False
    unread: bool = False  # its sentences are still to be read
    full_rows: int = 0  # of those, rows whose codes the profile meets completely


class SearchGroup(BaseModel):
    goal_id: str | None = None
    goal_name: str
    items: list[SearchItem] = Field(default_factory=list)
    total: int = 0  # everything the goal lists in this section
    shown: int = 0  # of those, on this page, under whichever heading
    status_counts: dict[Status, int] = Field(default_factory=dict)  # over the total


class RestrictiveFilter(BaseModel):
    goal_name: str
    filter: Filter
    restores: int


ListView = Literal["table", "cards", "lines"]  # how a list is shown; the first is the default


class SearchResult(BaseModel):
    groups: list[SearchGroup] = Field(default_factory=list)
    total: int = 0
    has_more: bool = False
    next_offset: int | None = None
    unknown_place_count: int = 0
    nationwide_count: int = 0
    unknown_deadline_count: int = 0
    open_to_all_departments_count: int = 0
    unknown_filter_counts: dict[str, int] = Field(default_factory=dict)
    most_restrictive_filter: RestrictiveFilter | None = None
    sources: list[SourceStatus] = Field(default_factory=list)
    first_sync_running: bool = False
    message: str | None = None  # Turkish, user-visible
    section: str = "main"
    offset: int = 0
    not_eligible_hidden: int = 0
    # Ads not listed because they do not fit the profile, by the reason (fitting.REASONS).
    dropped: dict[str, int] = Field(default_factory=dict)
    # A document the profile lacks -> ads that fit in every other way. Two at most.
    near: dict[str, int] = Field(default_factory=dict)
    # Undecided positions past the first page whose sentences can still be read: id, goal.
    to_read: list[tuple[str, str | None]] = Field(default_factory=list)
    faculty_apart: int = 0  # ads left out: the faculty is not listed, equivalents accepted
    faculties: list[str] = Field(default_factory=list)  # the saved ones
    faculty_apart_rows: int = 0  # rows left out of the ads that are listed
    tracked_change_count: int = 0
    missing_profile_fields: list[str] = Field(default_factory=list)
    # Profile field -> undecided jobs of this section that ask for it.
    missing_profile_counts: dict[str, int] = Field(default_factory=dict)
    unreadable_count: int = 0  # announcements skipped because reading them failed
    warnings: list[str] = Field(default_factory=list)  # Turkish, user-visible
    # For an occupation no open row has; also among the warnings.
    occupation_advice: list[str] = Field(default_factory=list)
    code_rows: int = 0  # positions with codes in the whole section
    full_code_rows: int = 0
    unlisted_rows: int = 0  # department in no list of the row's codes
