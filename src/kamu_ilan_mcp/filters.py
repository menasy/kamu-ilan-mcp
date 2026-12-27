"""Editable goal filters.

Each filter answers "match", "no_match" or "unknown" for one position. A listing
that does not state a fact is never treated as failing it silently: it is
counted in ``FilterResult.unknown_counts``.

``FilterResult.removed_by_filter`` holds, per filter id, the number of positions
that only this filter removes, i.e. what dropping it would bring back.

Filters of one group are alternatives (OR); groups and filters without a group
must all hold (AND). "all" asks for every value, "only" (codes) for a row that
asks for nothing outside the values.

A condition is stated, not mentioned, or unclear. "Not mentioned" means there is
no such requirement, and is only claimed for a Kamu İK row (the source read the
announcement) or a fully read official text without a word on the topic.
Unclear is "unknown". This is for filtering only: eligibility never relies on it.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from difflib import SequenceMatcher, get_close_matches
from functools import cached_property, lru_cache
from typing import Literal

from . import faculty
from .conditions import (
    INFORMATION,
    UNCLEAR,
    UNREADABLE,
    age_limit,
    code_of,
    education_code,
    extract,
    kpss_code,
    licence_covers,
)
from .models import (
    ISTANBUL,
    Candidate,
    CodeBook,
    Condition,
    ConditionKind,
    EducationLevel,
    Filter,
    FilterResult,
    Goal,
    Job,
    JobType,
    OptionCount,
    Position,
    SourceName,
    Status,
    upper,
)
from .sanitize import short
from .sources.osym import _job_type as osym_job_type
from .text import fold, programme_key, programmes_in, title_genders

Match = Literal["match", "no_match", "unknown"]

# Words that show a text says something about a topic, even if it was not understood.
_TOPICS = {
    name: re.compile(pattern)
    for name, pattern in {
        "kpss": r"kpss|personeli? secme sinav",
        "experience": r"tecrube|deneyim|calismis|calistigin|calistiklarin|mesleki hizmet"
        r"|hizmet (?:belgesi|dokumu|suresi|cetveli)|yil.{0,40}(?:calis|gorev yap)",
        "language": r"\byds\b|yokdil|yabanci dil|ingilizce|almanca|fransizca|arapca|rusca"
        r"|toefl|dil (?:bilgisi|puan|belgesi|sinav)",
        "ales": r"\bales\b|lisansustu egitim(?:i)? giris",
        "military": r"asker",
        "licence": r"ehliyet|surucu",
        "residence": r"ikamet|oturmak|oturan|oturuyor|yerlesik",
        "gender": r"\b(?:erkek|kadin|bayan|bay)(?:lar)?\b|cinsiyet",
        "age": r"\byas(?:i|in|ini|inda|indan|ina|lari[a-z]*|tan)?\b|dogumlu|\bdogan|dogmus"
        r"|dogum tarih",
        "quota_type": r"engelli|eski hukumlu",
    }.items()
}
# A short notice that sends the reader elsewhere does not list its conditions.
_REFERS_ELSEWHERE = re.compile(r"kilavuz|internet (?:sitesi|adresi)|www\.|https?:")
_SHORT_TEXT = 1500

# Military duty of male applicants does not say who may apply.
_MALE_WORDS = re.compile(r"\berkek(?: aday[a-z]*)?")
_GENDER_LIMIT = re.compile(r"erkek olmak|\b(?:sadece|yalniz|yalnizca|kadin|bayan)\b|cinsiyet")

_GENDER_NAMES = {
    "kadin": "female",
    "bayan": "female",
    "female": "female",
    "erkek": "male",
    "bay": "male",
    "male": "male",
}
_folded = lru_cache(maxsize=65536)(fold)


@lru_cache(maxsize=4096)
def _topics(text: str) -> frozenset[str]:
    """The topics the text has any word about."""
    units = []
    for unit in re.split(r"[.;](?=\s)|\n\s*\n", _folded(text)):
        unit = " ".join(unit.split())
        if "asker" in unit and not _GENDER_LIMIT.search(unit):
            unit = _MALE_WORDS.sub("", unit)
        units.append(unit)
    joined = " . ".join(units)
    return frozenset(name for name, pattern in _TOPICS.items() if pattern.search(joined))


@dataclass
class _View:
    job: Job
    position: Position
    sources: list[SourceName] = field(default_factory=list)
    status: Status | None = None
    book: CodeBook | None = None  # explains the codes a user asks for
    assumed: str | None = None  # the topic a result took as "not mentioned"
    note: str | None = None  # why a match differs from what the listing states
    ad_departments: Sequence[str] = ()  # listed by any row of the announcement
    # The diplomas and the levels asked for; empty when the profile has no diploma.
    levels: frozenset[str] = frozenset()

    @property
    def is_row(self) -> bool:
        """A Kamu İK row, on its own job or attached to an official one."""
        own = self.position.id.startswith(f"{self.job.id}#")
        return self.job.source == SourceName.kamu_ik or not own

    @property
    def is_whole_announcement(self) -> bool:
        """SBB's own single "position" stands for the whole announcement."""
        return self.job.source == SourceName.sbb and not self.is_row

    def silent(self, topic: str) -> bool:
        """Is it safe to say the listing asks for nothing about this topic?"""
        job, position = self.job, self.position
        if position.codes:
            # The row states its requirements as codes: each one has to be readable.
            if any(c.value.options == [UNREADABLE] for c in self.conditions):
                return False
            sentences = {c.id: c.text for c in position.clauses}
            written = [sentences.get(f"k{code}", "") for code in position.codes]
            found = any(topic in _topics(line) for line in (position.title, *written))
        elif self.is_row:
            unclear = topic == "kpss" and position.structured.kpss_requirement == "belirsiz"
            found = unclear or topic in _topics(position.title)
        elif job.text_status != "ok":
            return False
        else:
            body = (job.text, position.text)
            short = len(job.text) + len(position.text) < _SHORT_TEXT
            if short and any(_REFERS_ELSEWHERE.search(_folded(text)) for text in body):
                return False
            # One text at a time: siblings share the parent text and its cached result.
            texts = (job.title, position.title, *body)
            found = any(topic in _topics(text) for text in texts)
        if found:
            return False
        self.assumed = topic
        return True

    @cached_property
    def conditions(self) -> list[Condition]:
        # An unclear condition states nothing a filter could compare.
        found = extract(self.job, self.position)
        return [c for c in found if c.value.options != [UNCLEAR]]

    @property
    def body(self) -> str:
        """The position's own wording; a job's only position is worded by the job."""
        own = self.position.id.startswith(f"{self.job.id}#")
        single = own and self.job.source != SourceName.kamu_ik and len(self.job.positions) == 1
        return self.position.text or (self.job.text if single else "")

    @property
    def job_type(self) -> JobType | None:
        """An ÖSYM row states its own type; one institution's rows may differ."""
        if self.job.source == SourceName.osym and not self.is_row:
            label, _, stated = self.position.text.partition("\n")[0].partition(":")
            if label == "İstihdam şekli" and stated.strip():
                return osym_job_type(stated)
        return self.job.job_type

    @property
    def listed_job_type(self) -> JobType | None:
        """For the job-type filter: Kamu İK's where the official record is silent."""
        return self.job_type or self.position.borrowed_job_type

    @property
    def code_texts(self) -> list[str]:
        if not self.position.codes:
            return []
        return [c.text for c in self.position.clauses]

    @property
    def official_text(self) -> str:
        """The readable official wording behind a row from Kamu İK; "" when there is none."""
        job = self.job
        if job.source == SourceName.kamu_ik or job.text_status != "ok":
            return ""
        own = [p.text for p in job.positions if p.id.startswith(f"{job.id}#")]
        return " ".join([job.text, *own]).strip()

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


def _wanted(f: Filter) -> set[str]:
    return {fold(v) for v in f.values}


def _named(view: _View, f: Filter, topic: str, have: list[str], hit: bool) -> Match:
    """A requirement the user names ("B", "Ankara"), "yok" for none or "evet" for any."""
    wanted = _wanted(f)
    if have:
        return _decide(True, hit or bool(wanted & _YES))
    if view.silent(topic):
        return _decide(True, bool(wanted & _NO))
    return "unknown"


_FACULTY = ConditionKind.faculty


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


def _institution_key(name: str) -> str:
    """ "X Belediye Başkanlığı" and "X Belediyesi" are one institution."""
    return re.sub(r"\bbelediye(?:si| baskanligi)\b", "belediye", fold(name))


def _institution(view: _View, f: Filter) -> Match:
    name = _institution_key(view.job.institution)
    return _decide(bool(name), any(_institution_key(v) in name for v in f.values))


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


# Phrases in which an occupation's word means something else.
_OTHER_SENSES = tuple(
    re.compile(pattern)
    for pattern in (
        r"\b(?:siber|bilgi(?: sistemleri)?|veri|ag|sistem|network|bilisim|yazilim|uygulama|bulut"
        r"|donanim|altyapi|gida|urun|yol|trafik|ucus|seyrusefer|sosyal|nukleer|cevre)"
        r"(?: ve [a-z]+)? guvenli[gk][a-z]*",
        r"\b(?:siber|ag|sistem|network) ve guvenlik",
        r"\bis (?:sagligi ve )?guvenli[gk][a-z]*",
        r"\bguvenlik (?:duvari|sorusturma[a-z]*|ve arsiv)",
        r"\bdevlet memur[a-z]*|\bmemurlar[a-z]* kanun[a-z]*|\bmemuriyet[a-z]*",
        r"\bsurucu (?:belgesi|belgeli)[a-z]*",
        r"\b[a-z]+ disindaki",  # "şoförlük dışındaki her türlü hizmet"
    )
)
_SYNONYMS = (("sofor", "surucu"),)


def _without_other_senses(haystack: str, wanted: str) -> str:
    """Drop those phrases, unless the user asked for one of them."""
    for pattern in _OTHER_SENSES:
        if not pattern.search(wanted):
            haystack = pattern.sub(" ", haystack)
    return haystack


def _occupation_stem(word: str) -> str:
    for names in _SYNONYMS:
        if word in names:
            return "(?:" + "|".join(_stem(name) for name in names) + ")"
    return _stem(word)


_ENGINEERING = " muhendisligi"
# The family of a job name: what the title of a row has to say for it.
_FAMILIES = {
    "muhendis": ("muhendisi", "muhendisligi"),
    "tekniker|teknisyen|teknik|laborant": (
        "teknikeri",
        "teknisyeni",
        "teknikerligi",
        "teknisyenligi",
        "teknikleri",
    ),
}


def _same_programme(wanted: Sequence[str], names: Sequence[str]) -> bool:
    asked = {programme_key(w) for w in wanted}
    return any(programme_key(name) in asked for name in names)


def closest_programmes(wanted: str, names: Sequence[str]) -> list[str]:
    known = {programme_key(name): name for name in names}
    return [
        known[c] for c in get_close_matches(programme_key(wanted), list(known), n=3, cutoff=0.7)
    ]


def unknown_programme(wanted: str, names: Sequence[str]) -> str | None:
    """Said when no programme is called ``wanted``: the closest names there are."""
    have = fold(wanted)
    if any(have in fold(name) or programme_key(name) == programme_key(wanted) for name in names):
        return None
    close = closest_programmes(wanted, names)
    nearest = f" En yakın resmî adlar: {', '.join(close)}." if close else ""
    return (
        f"“{short(wanted, 60)}” adlı bir program açık ilanlarda ve kod listesinde yok.{nearest} "
        "Bu bir meslek adıysa mezun olunan programın adıyla yeniden arayın."
    )


def row_programmes(view: _View) -> list[str]:
    """The programmes a row names: in its department list or in its education codes."""
    listed = [*view.position.structured.departments, *view.options(ConditionKind.department)]
    return listed + _code_programmes(view)


def _code_programmes(view: _View) -> list[str]:
    if not view.position.codes:
        return []
    return [
        name
        for clause in view.position.clauses
        if education_code(clause.id.removeprefix("k"))
        for name in programmes_in(clause.text)
    ]


def _programme_of_job(view: _View, wanted: Sequence[str]) -> str | None:
    """The row's programme behind a job name such as "Tıbbi Laboratuvar Teknikeri"."""
    if len(wanted) < 2:
        return None
    title = fold(view.position.title)
    family = next((f for f, endings in _FAMILIES.items() if wanted[-1] in endings), None)
    if not family or not re.search(family, title):
        return None
    engineer = family == "muhendis"
    if not engineer and "muhendis" in title:
        return None
    asked = programme_key(" ".join(wanted[:-1]))
    for name in row_programmes(view):
        have = fold(name)
        if have.endswith(_ENGINEERING) != engineer:
            continue
        if programme_key(have.removesuffix(_ENGINEERING)) == asked:
            return name
    return None


def _occupation(view: _View, f: Filter) -> Match:
    title = fold(view.position.title)
    text = _folded(view.body)
    words = re.findall(r"[a-z]+", title)
    whole = view.is_whole_announcement
    wide = whole or all(w in _WIDE_TITLE_WORDS for w in words)
    mentioned = False
    for value in f.values:
        wanted = re.findall(r"[a-z]+", fold(value))
        named = [w for w in wanted if w not in _ROLE_WORDS] or wanted
        stems = [_occupation_stem(w) for w in named]
        if not stems:
            continue
        phrase = " ".join(wanted)
        if all(re.search(s, _without_other_senses(title, phrase)) for s in stems):
            return "match"
        if name := _programme_of_job(view, wanted):
            view.note = f"Kadro adı {view.position.title}; {name} mezunu arıyor."
            return "match"
        body = _without_other_senses(text, phrase) if wide else ""
        mentioned = mentioned or all(re.search(s, body) for s in stems)
    if wide and mentioned:
        return "match"
    if whole:
        return _decide(bool(text), False)
    return _decide(not wide, False)


def _department(view: _View, f: Filter) -> Match:
    stated = [fold(x) for x in view.position.structured.departments]
    stated += view.options(ConditionKind.department)
    wanted = [fold(v) for v in f.values]
    if view.position.codes and not stated:
        return _code_department(view, wanted)
    listed = [*view.position.structured.departments, *view.options(ConditionKind.department)]
    if any(w in s for w in wanted for s in stated) or _same_programme(wanted, listed):
        return "match"
    # When another row of the ad lists it, the official text speaks of that row.
    elsewhere = any(w in fold(s) for w in wanted for s in view.ad_departments)
    if stated and view.is_row and view.official_text and not elsewhere:
        # Kamu İK lists often differ from the announcement, so they rule nothing out.
        official = fold(view.official_text)
        if not any(w in official for w in wanted):
            return "unknown"
        view.note = "Bu bölüm resmî ilanda geçiyor; Kamu İK listesinde yok."
        return "match"
    if stated:
        return "no_match"
    text = fold(view.body)
    return _decide(any(w in text for w in wanted), True)


def _code_department(view: _View, wanted: list[str]) -> Match:
    """The programmes a row accepts are written in the texts of its education codes."""
    texts = {c.id: c.text for c in view.position.clauses}
    codes = [code for code in view.position.codes if education_code(code)]
    written = [fold(texts.get(f"k{code}", "")) for code in codes]
    level = view.position.structured.education
    apart = bool(view.levels and level and level.value not in view.levels)
    named = any(w in text for w in wanted for text in written)
    if named or _same_programme(wanted, row_programmes(view)):
        # A lise "alan" that shares a word with a degree is not that degree.
        return "no_match" if apart and level == EducationLevel.lise else "match"
    if any("herhangi bir" in text for text in written):
        if apart:
            return "no_match"
        view.note = "Bu kadro herhangi bir programdan mezunlara açık."
        return "match"
    return _decide(bool(codes) and all(t.startswith("nitelik kodu") for t in written), False)


def _education(view: _View, f: Filter) -> Match:
    stated = view.position.structured.education
    levels = [stated] if stated else []
    levels = levels or [x for c in view.of(ConditionKind.education) for x in c.value.levels]
    return _one_of([x.value for x in levels], f.values)


def _job_type(view: _View, f: Filter) -> Match:
    have = view.listed_job_type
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
    if view.position.codes and view.job.source == SourceName.osym:
        return True  # central placement is by KPSS score
    if stated in ("gerekli", "gerekmez", "girmeyen_puani_sayilir"):
        return stated == "gerekli"
    found = view.of(ConditionKind.kpss)
    return not any(c.value.not_mandatory for c in found) if found else None


def _kpss_type(view: _View, f: Filter) -> Match:
    if _kpss_requirement(view) is False:
        return "no_match"
    have = view.position.structured.kpss_types or view.options(ConditionKind.kpss)
    if not have and view.job.source == SourceName.osym:
        found = view.of(ConditionKind.qualification)
        have = [x for c in found if c.value.options[0] == "kpss" for x in c.value.options[1:]]
    wanted = [kpss_code(v) for v in f.values]
    return _one_of([kpss_code(x) for x in have], wanted)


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
    required = _kpss_requirement(view)
    if required is None and view.silent("kpss"):
        required = False
    return _yes_no(required, f)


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
    hit = any(fold(v) in h for v in f.values for h in have)
    return _named(view, f, "residence", have, hit)


def _age_limits(view: _View) -> tuple[float | None, float | None]:
    details = view.position.structured
    minimum = age_limit(details.age_min)
    maximum = age_limit(details.age_max)
    for c in view.of(ConditionKind.age):
        minimum = c.value.minimum if minimum is None else minimum
        maximum = c.value.maximum if maximum is None else maximum
    return minimum, maximum


def _age(view: _View, f: Filter) -> Match:
    """ "is 30": open to a 30 year old. "gte"/"lte": compares the upper age limit."""
    minimum, maximum = _age_limits(view)
    unlimited = maximum is None and view.silent("age")
    if f.op in ("gte", "lte"):
        return _compare(float("inf") if unlimited else maximum, f, _number)
    ages = [v for v in map(_number, f.values) if v is not None]
    results = []
    for age in ages:
        if (minimum is not None and age < minimum) or (maximum is not None and age > maximum):
            results.append("no_match")
        elif unlimited:
            return "match"
        elif maximum is None or age == maximum:
            results.append("unknown")
        else:
            return "match"
    return "unknown" if not results or "unknown" in results else "no_match"


def _gender(view: _View, f: Filter) -> Match:
    """ "kadın" means open to women: only a post for men alone fails it."""
    stated = view.position.structured.gender
    have: list[str] = [stated] if stated else view.options(ConditionKind.gender)
    have = have or title_genders(view.position.title)
    wanted = {_GENDER_NAMES[v] for v in _wanted(f) if v in _GENDER_NAMES}
    if not wanted:
        return "unknown"
    if have:
        return _decide(True, bool(wanted & set(have)))
    if not view.silent("gender"):
        return "unknown"
    # Excluding "men only" posts must not drop the ones open to everyone.
    return "no_match" if f.effect == "exclude" else "match"


def _licence(view: _View, f: Filter) -> Match:
    have = view.position.structured.licences or view.options(ConditionKind.licence)
    wanted = {upper(v.strip()) for v in f.values}
    hit = any(licence_covers(w, upper(x)) for w in wanted for x in have) or (
        "*" in have and not _wanted(f) & _NO
    )
    return _named(view, f, "licence", have, hit)


def _experience(view: _View, f: Filter) -> Match:
    details = view.position.structured
    years = details.experience_years
    if years is None:
        found = [c.value.minimum for c in view.of(ConditionKind.experience)]
        years = next((y for y in found if y is not None), None)
    required = True if years else details.experience_required
    stated = required is not None or bool(view.of(ConditionKind.experience))
    if years is None and (required is False or (not stated and view.silent("experience"))):
        years, required = 0, False
    if _wanted(f) & (_YES | _NO):
        return _yes_no(False if years == 0 else required, f)
    return _compare(years, f, _number)


def _language(view: _View, f: Filter) -> Match:
    score = view.position.structured.language_min
    found = view.of(ConditionKind.language)
    if score is None:
        score = next((c.value.minimum for c in found if c.value.minimum is not None), None)
    required = True if found or score is not None else None
    if required is None and view.silent("language"):
        score, required = 0, False
    if _wanted(f) & (_YES | _NO):
        return _yes_no(required, f)
    return _compare(score, f, _number)


def _ales(view: _View, f: Filter) -> Match:
    stated = view.position.structured.ales
    found = view.of(ConditionKind.ales)
    required = stated.required if stated else (True if found else None)
    score = stated.min_score if stated else next((c.value.minimum for c in found), None)
    if required is None and view.silent("ales"):
        score, required = 0, False
    if _wanted(f) & (_YES | _NO):
        return _yes_no(required, f)
    return _compare(score, f, _number)


def _military(view: _View, f: Filter) -> Match:
    stated = view.position.structured.military or view.of(ConditionKind.military)
    required = True if stated else (False if view.silent("military") else None)
    return _yes_no(required, f)


def _faculty(view: _View, f: Filter) -> Match:
    """The faculty an ad limits its degree to. A row with no limit names none."""
    wanted = {faculty.key(name) for v in f.values if (name := faculty.normalise(v))}
    if not wanted:
        return "unknown"
    stated = [c.value.options for c in extract(view.job, view.position) if c.kind == _FACULTY]
    named = [{faculty.key(x) for x in options} for options in stated if options != [UNCLEAR]]
    if named:  # a row's own title narrows the list of the whole ad
        return _decide(True, bool(wanted & set.intersection(*named)))
    read = view.job.text_status == "ok" or view.position.codes or view.is_row
    return "no_match" if read and not stated else "unknown"


def _durations(view: _View) -> list[str]:
    stated = view.position.structured.duration
    if stated:
        return [stated]
    by_type = {JobType.surekli_isci: "daimi", JobType.gecici_isci: "gecici"}
    job_type = view.job_type
    return [by_type[job_type]] if job_type in by_type else []


def _duration(view: _View, f: Filter) -> Match:
    return _one_of(_durations(view), ["daimi" if fold(v) == "surekli" else v for v in f.values])


def _quota_type(view: _View, f: Filter) -> Match:
    stated = view.position.structured.quota_type
    have: list[str] = [stated] if stated else view.options(ConditionKind.quota_type)
    hit = bool({fold(x) for x in have} & _wanted(f))
    return _named(view, f, "quota_type", have, hit)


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
    # The announcement's own words speak for a position only when it is the one position:
    # a sentence about another row must not bring this one. Leaving out stays wide.
    own = f.effect == "exclude" or (
        len(job.positions) <= 1 and position.id.startswith(f"{job.id}#")
    )
    general = (job.title, job.text) if own else ()
    parts = (position.title, position.text, *general, *view.code_texts)
    haystack = fold(" ".join(parts))
    if any(fold(v) in haystack for v in f.values):
        return "match"
    read = job.text_status == "ok" and bool(job.text or position.text or view.code_texts)
    return _decide(read, False)


# --- Qualification codes -----------------------------------------------------

_CODE = re.compile(r"(?<!\d)\d{4}(?!\d)")
_ROW_CODE = re.compile(r"(?<!\d)\d{9}(?!\d)")
_WRITTEN_CODES = re.compile(
    r"nitelik kod(?:u|lari|unu|larini|larindan)?\s*[:\-]?\s*"
    r"(?P<codes>\d{4}(?:(?:\s*[,/]\s*|\s+ve\s+|\s+veya\s+|\s+)\d{4}(?!\d)){0,40})"
)


def _codes_in(values: list[str]) -> list[str]:
    """ "6506", "6506,7257" and "kod 6506" all name codes."""
    return list(dict.fromkeys(code for value in values for code in _CODE.findall(value)))[
        :_MAX_VALUES
    ]


_ANY_END = r"(?: \w+){0,3}? (?:program|bolum)\w*(?: birinden)? mezun"
# What an ad writes when it takes every programme of a level.
_ANY_PROGRAMME = {
    "ortaogretim": (
        EducationLevel.lise,
        re.compile(r"herhangi bir (?:alan|bolum)\w*(?: ve dallarindan)? mezun"),
    ),
    "onlisans": (
        EducationLevel.onlisans,
        re.compile(r"herhangi bir on ?lisans" + _ANY_END),
    ),
    "lisans": (EducationLevel.lisans, re.compile(r"herhangi bir lisans" + _ANY_END)),
}
_NAMED_PROGRAMME = re.compile(
    r"(?:programindan|programlarindan|programlarinin|programi|bolumunden|bolumlerinden"
    r"|bolumlerinin|bolumu|alanindan|alanlarindan)\b[^.;:]{0,200}?\bmezun"
)


def _equivalent(view: _View, code: str) -> str | None:
    """The requirement a listing without codes states that means exactly this code."""
    meaning = view.book.codes.get(code) if view.book else None
    if meaning is None:
        return None
    text = " ".join(fold(meaning.text).split())
    if found := re.fullmatch(r"cinsiyeti (erkek|kadin) olmak\.?", text):
        wanted = "male" if found[1] == "erkek" else "female"
        gender = view.position.structured.gender
        said = [str(gender)] if gender else view.options(ConditionKind.gender)
        said = said or [str(x) for x in title_genders(view.position.title)]
        return meaning.text if said == [wanted] else None
    if found := re.fullmatch(r"([a-z0-9]{1,3}) sinifi surucu belgesi sahibi olmak\.?", text):
        have = view.position.structured.licences or view.options(ConditionKind.licence)
        return meaning.text if [upper(x) for x in have] == [upper(found[1])] else None
    if "herhangi bir" in text and meaning.level in _ANY_PROGRAMME:
        level, sentence = _ANY_PROGRAMME[meaning.level]
        stated = view.position.structured.education
        if stated and stated != level:
            return None
        return meaning.text if _says_any_programme(view, sentence) else None
    return None


def _says_any_programme(view: _View, sentence: re.Pattern[str]) -> bool:
    """Only the ad's own words: an empty department list does not mean any department."""
    if view.of(ConditionKind.department) or view.position.structured.departments:
        return False
    # A row without its own wording is read from the announcement, as a whole.
    said = fold(view.position.text or view.job.text)
    rest, found = sentence.subn(" ", said)
    return bool(found) and not _NAMED_PROGRAMME.search(rest)


def _code(view: _View, f: Filter) -> Match:
    """ "in": any code; "all": every code; "only": the row asks for nothing else."""
    wanted = _codes_in(f.values)
    if not wanted:
        return "unknown"
    have = set(view.position.codes)
    if have:
        if f.op == "only":
            education = {c for c in have if education_code(c)}
            special = have - education
            if special - set(wanted):  # a code that asks for nothing is not missing
                special -= {
                    code
                    for c in view.conditions
                    if c.value.options == [INFORMATION] and (code := code_of(c))
                }
            return _decide(
                True, special <= set(wanted) and bool(not education or education & set(wanted))
            )
        if f.op == "all":
            return _decide(True, set(wanted) <= have)
        return _decide(True, bool(set(wanted) & have))
    # A listing without a code table may name codes or state what a code means.
    if f.op == "only":
        return "unknown"
    job, position = view.job, view.position
    text = _folded("\n".join((job.title, position.title, job.text, position.text)))
    written = {c for m in _WRITTEN_CODES.finditer(text) for c in _CODE.findall(m["codes"])}
    met = written & set(wanted)
    for code in wanted:
        if code not in met and (means := _equivalent(view, code)):
            met.add(code)
            view.note = f"{code} kodu ilanda yazmıyor; aynı anlamdaki şart yazıyor: {means}"
    hit = len(met) == len(wanted) if f.op == "all" else bool(met)
    return "match" if hit else "unknown"


def _osym_code(view: _View, f: Filter) -> Match:
    wanted = {code for value in f.values for code in _ROW_CODE.findall(value)}
    if not wanted:
        return "unknown"
    return _decide(True, view.position.osym_code in wanted)


FIELDS: dict[str, Callable[[_View, Filter], Match]] = {
    "province": _province,
    "district": _district,
    "institution": _institution,
    "institution_type": _institution_type,
    "occupation": _occupation,
    "department": _department,
    "faculty": _faculty,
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
    "code": _code,
    "osym_code": _osym_code,
}


# Filter values are input: far beyond any real goal they are cut, not matched in full.
_MAX_VALUES, _MAX_VALUE = 200, 200


# "all" means something where a listing can hold several values at once.
_ALL_FIELDS = frozenset({"code", "text", "department", "licence", "application_method"})


def _evaluate(f: Filter, view: _View) -> Match:
    # One value may list many codes: "4001, 4003, ...".
    longest = 2000 if f.field in ("code", "osym_code") else _MAX_VALUE
    if len(f.values) > _MAX_VALUES or any(len(v) > longest for v in f.values):
        f = f.model_copy(update={"values": [v[:longest] for v in f.values[:_MAX_VALUES]]})
    evaluator = FIELDS.get(f.field)
    if evaluator is None:
        return "unknown"
    if f.op == "only" and f.field != "code":
        return "unknown"
    if f.op != "all" or f.field == "code":
        return evaluator(view, f)
    if f.field not in _ALL_FIELDS or not f.values:
        return "unknown"
    results = {evaluator(view, f.model_copy(update={"op": "in", "values": [v]})) for v in f.values}
    if "no_match" in results:
        return "no_match"
    return "unknown" if "unknown" in results else "match"


def match_filter(f: Filter, job: Job, position: Position, book: CodeBook | None = None) -> Match:
    """ "status" is always unknown here; apply_filters reads it from the candidate."""
    return _evaluate(f, _View(job, position, book=book))


_TOPIC_NAMES = {
    "kpss": "KPSS şartı",
    "experience": "deneyim şartı",
    "language": "yabancı dil şartı",
    "ales": "ALES şartı",
    "military": "askerlik şartı",
    "licence": "ehliyet şartı",
    "residence": "ikamet şartı",
    "gender": "cinsiyet şartı",
    "age": "yaş sınırı",
    "quota_type": "engelli veya eski hükümlü kontenjanı",
}


def _input_notes(f: Filter, book: CodeBook | None) -> list[str]:
    """What the user typed that could not be used as it stands."""
    if f.op == "only" and f.field != "code":
        return ["“Yalnız bunlar” koşulu sadece nitelik kodlarında uygulanıyor."]
    if f.op == "all" and f.field not in _ALL_FIELDS:
        return ["“Hepsi” koşulu bu alanda uygulanamıyor."]
    if f.field not in ("code", "osym_code"):
        return []
    pattern, digits = (_CODE, 4) if f.field == "code" else (_ROW_CODE, 9)
    notes = [
        f"“{value[:40]}” kod olarak okunamadı; kod {digits} haneli sayıdır."
        for value in f.values[:_MAX_VALUES]
        if not pattern.search(value)
    ]
    if f.field == "code" and book is not None:
        notes += [
            f"{code} kodu {book.round} kod listesinde yok."
            for code in _codes_in(f.values)
            if code not in book.codes
        ]
    return notes


def filter_notes(
    f: Filter, job: Job, position: Position, book: CodeBook | None = None
) -> list[str]:
    """What a match took for granted, and input that could not be used."""
    view = _View(job, position, book=book)
    if _evaluate(f, view) != "match":
        return _input_notes(f, book)
    if view.note is not None:
        return [*_input_notes(f, book), view.note]
    if view.assumed is None:
        return _input_notes(f, book)
    name = _TOPIC_NAMES[view.assumed]
    if view.assumed == "age" and _age_limits(view)[0] is not None:
        name = "üst yaş sınırı"
    if view.is_row:
        return [f"Kamu İK kaydında {name} yazmıyor; resmî ilandan kontrol edin."]
    return [f"İlanda {name} yazmıyor."]


def apply_filters(
    goal: Goal, candidates: list[Candidate], book: CodeBook | None = None
) -> FilterResult:
    """Filters of a group are alternatives; an unsupported field removes nothing."""
    result = FilterResult()
    unknown: Counter[str] = Counter()
    removed: Counter[str] = Counter()
    # Each unit has to hold: a filter on its own, or any one filter of a group.
    units: dict[str, list[Filter]] = {}
    preferred = []
    for n, f in enumerate(goal.filters):
        if not f.active:
            continue
        if f.effect == "prefer":
            preferred.append(f)
        else:
            units.setdefault(f"group:{f.group}" if f.group else f"own:{n}", []).append(f)
    asked = {
        v
        for f in goal.filters
        if f.active and f.field == "education" and f.effect == "must"
        for v in f.values
    }
    for candidate in candidates:
        own = candidate.diploma_levels
        view = _View(
            candidate.job,
            candidate.position,
            candidate.sources,
            candidate.status,
            book=book,
            ad_departments=candidate.ad_departments,
            levels=frozenset([*own, *asked]) if own else frozenset(),
        )
        failed: list[list[Filter]] = []
        unclear: list[str] = []
        apart = False
        hits = 0
        for f in preferred:
            if f.field not in FIELDS:
                unclear.append(f.field)
            else:
                hits += _evaluate(f, view) == "match"
        for unit in units.values():
            passed = False
            open_filters = []
            for f in unit:
                if f.field not in FIELDS:
                    open_filters.append(f)
                    continue
                outcome = _evaluate(f, view)
                if outcome == "unknown":
                    open_filters.append(f)
                if f.effect == "exclude":
                    passed = passed or outcome != "match"
                else:
                    passed = passed or outcome == "match"
                    passed = passed or (outcome == "unknown" and f.include_unknown)
            unsupported = any(f.field not in FIELDS for f in unit)
            # A part that was decided needs no warning about the other parts.
            if not passed or len(unit) == 1 or unsupported:
                unclear.extend(f.field for f in open_filters)
            if passed or unsupported:
                continue
            if open_filters and all(
                f.field == "province" and f.effect == "must" for f in open_filters
            ):
                apart = True
            else:
                failed.append(unit)

        others = {f.field for unit in failed for f in unit}
        unknown.update(name for name in set(unclear) if not others - {name})
        if failed:
            if len(failed) == 1 and not apart:
                removed.update(f.id for f in failed[0])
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
    "department": lambda v: [*v.position.structured.departments, *_code_programmes(v)],
    "education": lambda v: (
        [v.position.structured.education.value]
        if v.position.structured.education
        else [x.value for c in v.of(ConditionKind.education) for x in c.value.levels]
    ),
    "job_type": lambda v: [v.listed_job_type.value] if v.listed_job_type else [],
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
    "code": lambda v: v.position.codes,
}

_CLOSE_ENOUGH = 0.6


def only_any_programme(job: Job, position: Position, wanted: Sequence[str]) -> bool:
    """A row open to any programme that names none of ``wanted``."""
    if not position.codes:
        return False
    view = _View(job, position)
    open_to_all = any(
        education_code(c.id.removeprefix("k")) and "herhangi bir" in fold(c.text)
        for c in position.clauses
    )
    asked = [fold(w) for w in wanted]
    names = row_programmes(view)
    named = any(w in fold(n) for w in asked for n in names) or _same_programme(asked, names)
    return open_to_all and not named


def takes_any_programme(job: Job, position: Position, levels: set[EducationLevel]) -> bool:
    """Do the ad's own words take every programme of one of ``levels``?"""
    view = _View(job, position)
    return any(
        _says_any_programme(view, sentence)
        for level, sentence in _ANY_PROGRAMME.values()
        if level in levels
    )


def known_programmes(positions: Sequence[Position], book: CodeBook | None) -> list[str]:
    """Every programme name of the rows' department lists and of the code list."""
    names = [d for p in positions for d in p.structured.departments]
    if book:
        names += [n for code in book.codes.values() for n in programmes_in(code.text)]
    return list(dict.fromkeys(names))


def official_name(department: str, level: str, book: CodeBook) -> str | None:
    """The one name the code list writes for this programme, when it differs."""
    names = [n for c in book.codes.values() if c.level == level for n in programmes_in(c.text)]
    if any(fold(n) == fold(department) for n in names):
        return None
    key = programme_key(department)
    same = {
        fold(n).replace("laboratuar", "laboratuvar"): n for n in names if programme_key(n) == key
    }
    return next(iter(same.values())) if len(same) == 1 else None


def lists_values(field: str) -> bool:
    """Do open jobs have values of this field to pick from?"""
    return field in _OPTIONS


def filter_options(
    field: str, query: str | None, jobs: list[Job], book: CodeBook | None = None
) -> list[OptionCount]:
    """Values that open jobs really have, with job counts; the closest to ``query`` first.

    Numbers, dates, free text and yes/no fields have no list of values. With a code
    book, ``query`` also searches the meaning of a code ("ehliyet").
    """
    read = _OPTIONS.get(field)
    if read is None:
        return []
    counts: Counter[str] = Counter()
    for job in jobs:
        if job.cancelled or job.missing:
            continue
        counts.update({value for p in job.positions for value in read(_View(job, p)) if value})

    key = _institution_key if field == "institution" else fold
    wanted = key((query or "")[:_MAX_VALUE])
    if field == "code":
        wanted = wanted.replace("ehliyet", "surucu belgesi")  # the guide's words
    scored = []
    for value, count in counts.items():
        score = 1.0
        if wanted:
            have = key(value)
            meaning = book.codes.get(value) if book and field == "code" else None
            if meaning:
                have = key(f"{value} {meaning.text} {meaning.detail}")
            if wanted not in have:
                # A code is a number: a similar number is another requirement.
                score = 0 if field == "code" else SequenceMatcher(None, wanted, have).ratio()
        if score >= _CLOSE_ENOUGH:
            scored.append((-score, -count, fold(value), value, count))
    return [OptionCount(value=value, count=count) for *_, value, count in sorted(scored)]
