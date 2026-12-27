"""Which positions a search may list for a saved profile.

This judges listing only, never a status: a position left out here is not called
"not eligible". What a person must hold (a licence, a certificate, experience, an
exam score) counts as missing unless the profile records it.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

from .conditions import sentences_of
from .models import (
    Clause,
    Condition,
    ConditionKind,
    EducationLevel,
    Job,
    Position,
    Profile,
)
from .text import fold, programme_key

# Why a position is not listed; the order is the order they are tried and counted in.
REASONS = ("document", "field", "level", "quota", "refused")


@dataclass(frozen=True)
class Need:
    kind: str  # licence, certificate, weapon, experience, language, ales
    text: str = ""  # the folded sentence or title that asks for it
    classes: frozenset[str] = frozenset()  # licence classes, any one of them
    minimum: float | None = None  # years or a score


# A paper that is asked for, not merely handed in.
_REQUIRES = re.compile(
    r"sahip|sahibi|sarti?\b|sarttir|zorunlu|gerekmektedir|gerekir|gerekli\b|aranir|aranacak"
    r"|aranmaktadir|belgele(?:mek|ndirmek|yen|ndiren|mesi|ndirmesi)|belgelendir"
    r"|olmak\b|olmasi\b|olmalari\b|olmali\b|bulunmasi\b|bulunmak\b|almis\b|almak\b"
    r"|sahipolmak|olan(?:lar)? basvur"
)
# A preference written inside a requirement softens only what it names.
_ASIDE = re.compile(r"\(\s*tercihen[^)]*\)|,\s*tercihen [^,.;]*(?=[.;]?$)")
_PREFERENCE = re.compile(r"tercih|\bvarsa\b|\(varsa\)|\bvar ise\b|avantaj|oncelik|istenmis")
_NOT_ASKED = re.compile(r"aranmaz|aranmayacak|aranmamaktadir|sart degil|zorunlu degil|muaf")
# Exam day, scoring and health: nothing an applicant has to hold beforehand.
_PROCEDURE = re.compile(
    r"nufus cuzdan|pasaport|sinava gir|sinava gel|sinav yeri|sozlu (?:yarisma )?sinav(?:in)?da"
    r"|sinav kurulu|puan[a-z]*\b[^.]{0,80}esit|%|dikkate alin|saglik sertifika|kimlik belge"
    r"|basvuru sistemi"
)
# Papers handed in with an application or on appointment ...
_HANDED_IN = re.compile(
    r"fotokopi|\bashi\b|\basli\b|onayli (?:ornek|suret)|\bornegi\b|sisteme (?:yukle|ekle)"
    r"|yuklenecek|eklenecek|teslim edil|ibraz edil|istenecek|e-devlet|otomatik|duzenlenecek"
)
# ... unless the sentence itself says that the applicant must have it.
_MUST_HAVE = re.compile(r"sahip ?ol|sahibi ol|en az")
_DEGREE = re.compile(r"mezun|bolumunden|programindan|\bdiploma\b")
_LICENCE = re.compile(r"ehliyet|surucu ?belge")
_LICENCE_CLASS = re.compile(
    r"\(?\b(a1|a2|b1|be|c1e|c1|ce|d1e|d1|de|[a-g]|m)\b\)?(?=[^.;]{0,60}sinifi)"
)
_SQUASHED_CLASS = re.compile(r"\(([a-gm]\d?e?)\)sinifi")
_WEAPON = re.compile(r"silah (?:ruhsati|tasima (?:ruhsati|izin|belgesi))")
_CERTIFICATE = re.compile(
    r"sertifika(?!\s?programi sinav)|guvenlik[a-z ]{0,40}kimlik kart"
    r"|yeterlilik belge|ustalik belge|kalfalik belge"
    r"|yetki belge|yetkinlik belge|operator(?:luk)? belge|\bsrc\b|\bmyk\b|pilot lisans"
    r"|gemi ?adami (?:cuzdan|belge)|hijyen belge|meslek(?:i)? belge"
)
_EXPERIENCE = re.compile(r"tecrube|deneyim")
_LANGUAGE = re.compile(
    r"\byds\b|yds['’]|yokdil|yabanci dil (?:bilgisi )?(?:seviye|sinav|puan)|toefl"
)
_ALES = re.compile(r"\bales\b|ales['’]")
_SCORE = re.compile(r"en az (?:\(?[a-e]\)? (?:duzey|seviye)|(\d{2,3}(?:[.,]\d+)?))")
_WORDS = {"bir": 1, "iki": 2, "uc": 3, "dort": 4, "bes": 5, "alti": 6, "yedi": 7, "sekiz": 8}
_YEARS = re.compile(rf"(\d{{1,2}}|{'|'.join(_WORDS)}|on)\)? ?(?:\([a-z]+\) )?yil")


def _years(text: str) -> float | None:
    found = _YEARS.search(text)
    if not found:
        return None
    word = found[1]
    return float(word) if word.isdigit() else float(_WORDS.get(word, 10))


def _score(text: str) -> float | None:
    found = _SCORE.search(text)
    return float(found[1].replace(",", ".")) if found and found[1] else None


@lru_cache(maxsize=16384)
def demands(sentence: str) -> tuple[Need, ...] | list[Need]:
    """What the sentence says an applicant must already hold."""
    return _demands(fold(sentence)) or []


def _demands(text: str) -> list[Need]:
    text = _ASIDE.sub("", text)
    if _PREFERENCE.search(text) or _NOT_ASKED.search(text) or _PROCEDURE.search(text):
        return []
    if _HANDED_IN.search(text) and not _MUST_HAVE.search(text):
        return []
    # "A degree, or a certificate": the person may meet the degree.
    if re.search(r"\b(?:veya|ya da)\b", text) and _DEGREE.search(text):
        return []
    found: list[Need] = []
    requires = bool(_REQUIRES.search(text))
    if _LICENCE.search(text) and requires:
        classes = {m.upper() for m in _LICENCE_CLASS.findall(text) + _SQUASHED_CLASS.findall(text)}
        found.append(Need("licence", text, frozenset(classes)))
    if _WEAPON.search(text) and requires:
        found.append(Need("weapon", text))
    if _CERTIFICATE.search(text) and requires:
        found.append(Need("certificate", text))
    if _EXPERIENCE.search(text) and requires:
        found.append(Need("experience", text, minimum=_years(text)))
    if _LANGUAGE.search(text) and requires:
        found.append(Need("language", text, minimum=_score(text)))
    if _ALES.search(text) and requires:
        found.append(Need("ales", text, minimum=_score(text)))
    return found


_FILLER = frozenset(
    {"belge", "belgesi", "sertifika", "sertifikasi", "kimlik", "karti", "lisans", "egitim"}
    | {"egitimi", "sahibi", "olmak", "kurs", "kursu", "onayli", "mesleki", "yeterlilik"}
)


def _named_in(certificate: str, text: str) -> bool:
    words = [w for w in re.findall(r"[a-z0-9+]{3,}", fold(certificate)) if w not in _FILLER]
    squashed = text.replace(" ", "")
    return any(w[:6] in squashed for w in words)


def holds(need: Need, profile: Profile) -> bool:
    if need.kind == "licence":
        have = {c.upper() for c in profile.driving_licences}
        return bool(have & need.classes) if need.classes else bool(have)
    if need.kind == "experience":
        years = sum(e.years for e in profile.experience)
        return bool(profile.experience) and years >= (need.minimum or 0)
    if need.kind == "language":
        scores = [x.score for x in profile.languages if x.score is not None]
        return bool(scores) and max(scores) >= (need.minimum or 0)
    if need.kind == "ales":
        return any(x.score >= (need.minimum or 0) for x in profile.ales)
    if need.kind == "weapon":
        return any("silah" in fold(c) and "silahsiz" not in fold(c) for c in profile.certificates)
    return any(_named_in(c, need.text) for c in profile.certificates)


# --- titles ------------------------------------------------------------------

_DRIVER = re.compile(r"\b(?:sofor|surucu)(?!\s?(?:kurs|belge|egitim))")
_TITLE_DOCUMENTS = (
    (
        re.compile(
            r"ekskavator|dozer|greyder|is makine|\bvinc\b|loder|forklift"
            r"|kepce operator|silindir operator"
        ),
        "operator is makinesi ekskavator dozer greyder vinc loder forklift kepce silindir",
    ),
    (re.compile(r"antrenor|(?:yuzme|fitness|pilates|spor) egitmen"), "antrenor egitmen"),
    (re.compile(r"(?<!is )(?<!bilgi )(?<!siber )guvenlik (?:gorevli|personel)"), "guvenlik"),
    (re.compile(r"koruma ve guvenlik"), "guvenlik"),
    (re.compile(r"is guvenlig\w* uzman|is guvenlik uzman"), "is guvenligi"),
    (re.compile(r"\bmali musavir"), "smmm mali musavir"),
    (re.compile(r"gemi adami|gemici|\bkaptan\b|carkci"), "gemi adami gemici kaptan carkci"),
)


@lru_cache(maxsize=4096)
def title_needs(title: str) -> list[Need]:
    """Work that the law does not let anyone do without a document."""
    text = fold(title)
    found = [Need("licence", text)] if _DRIVER.search(text) else []
    found += [Need("certificate", words) for pattern, words in _TITLE_DOCUMENTS
              if pattern.search(text)]  # fmt: skip
    return found[:2] if len(found) > 1 and found[0].kind == "licence" else found[:1]


_ENGINEERING = [
    "insaat",
    "makine",
    "elektrik",
    "elektronik",
    "gida",
    "ziraat",
    "cevre",
    "harita",
    "kimya",
    "endustri",
    "jeoloji",
    "orman",
    "bilgisayar",
    "yazilim",
    "metalurji",
    "maden",
    "tekstil",
    "jeofizik",
]
# A title that is itself a regulated profession, and the programmes that lead to it.
_PROFESSIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    *((rf"\b{x} muhendis", (f"{x} muhendisligi",)) for x in _ENGINEERING),
    (r"\bpsikolog\b", ("psikoloji",)),
    (r"\bhemsire\b(?! yardimci)", ("hemsirelik",)),
    (r"\bebe\b(?! yardimci)", ("ebelik",)),
    (r"\bavukat\b", ("hukuk",)),
    (r"\b(?:tabip|doktor)\b(?! ogretim)|isyeri hekimi", ("tip",)),
    (r"\bdis (?:tabibi|hekimi)\b", ("dis hekimligi",)),
    (r"\beczaci\b", ("eczacilik",)),
    (r"\bveteriner\b", ("veteriner",)),
    (r"\bdiyetisyen\b", ("beslenme ve diyetetik",)),
    (r"\bfizyoterapist\b", ("fizyoterapi",)),
    (r"\bsosyal calismaci\b", ("sosyal hizmet",)),
    (r"(?<!sistem )(?<!ic )(?<!peyzaj )\bmimar\b", ("mimarlik",)),
    (r"\bic mimar\b", ("ic mimarlik",)),
    (r"\bpeyzaj mimari?\b", ("peyzaj mimarligi",)),
    (r"\bsehir plancisi\b", ("sehir ve bolge planlama",)),
    (r"\b(?:imam|muezzin|vaiz)\b|kur.?an kursu ogreticisi", ("ilahiyat",)),
    (r"\bbiyolog\b", ("biyoloji",)),
    (r"cocuk gelisimi", ("cocuk gelisimi",)),
    (r"\bmali musavir", ("muhasebe", "isletme", "maliye", "iktisat")),
    (
        r"\binsaat (?:direktoru|sefi|muduru|teknikeri|teknisyeni|ustasi|formeni)\b",
        ("insaat muhendisligi", "insaat teknolojisi", "mimarlik"),
    ),
    # Skilled trades: a programme of the same craft keeps them.
    (
        r"\b(?:arac|oto|otomotiv) (?:tamir|bakim)|motor ustasi|\bkaportaci\b",
        ("otomotiv teknolojisi", "otomotiv muhendisligi", "makine", "motorlu araclar"),
    ),
    (r"\belektrik(?:ci\b| ustasi)", ("elektrik",)),
    (r"\b(?:kaynakci|tornaci|tesviyeci)\b|kaynak ustasi", ("makine", "metal", "kaynak")),
    (r"\btesisatci\b|tesisat ustasi", ("tesisat", "makine")),
    (r"\bmarangoz\b", ("mobilya", "agac isleri")),
    (r"\b(?:berber|kuafor)\b", ("kuaforluk", "sac bakimi")),
    (r"\bterzi\b", ("giyim uretim", "moda tasarimi")),
)


@lru_cache(maxsize=4096)
def title_programmes(title: str) -> tuple[str, ...]:
    text = fold(title)
    found = [p for pattern, programmes in _PROFESSIONS if re.search(pattern, text)
             for p in programmes]  # fmt: skip
    # "Mühendis" alone asks an engineering degree, of any field.
    if not found and re.search(r"\bmuhendis\b", text) and "fakulte" not in text:
        found = [f"{x} muhendisligi" for x in _ENGINEERING]
    return tuple(dict.fromkeys(found))


_UNSKILLED = re.compile(
    r"temizlik|beden isci|\bgarson\b|\basci(?:\b| yardimci)|bulasik|hizmetli\b|duz isci"
    r"|cay ocagi|\bcayci\b|kahvalti hazirlama|\bbekci\b|hasta ve yasli|insaat isci|duvarci"
    r"|kat hizmetleri|destek elemani"
)


def studied_for(title: str, departments: list[str]) -> bool:
    """Is the title the person's own trade: "Aşçı" after an Aşçılık programme?"""
    text = fold(title)
    return any(re.sub(r"(?:lik|luk)$", "", fold(d)) in text for d in departments if d)


def unskilled(title: str) -> bool:
    """Work open below any degree, for rows that state no level."""
    return bool(_UNSKILLED.search(fold(title)))


# A post kept for people of a status. A title that only serves them ("Engelli Bakım
# Personeli", "(Yaşlı, Engelli)") is not one.
_RESERVED = (
    (
        "engelli",
        re.compile(
            r"engelli (?:isci|personel|memur|kadro|alim|kontenjan)|\(\s*engelli\s*\)|- ?engelli$"
        ),
    ),
    ("eski_hukumlu", re.compile(r"eski hukumlu")),
    ("yakin", re.compile(r"teror magdur|sehit[a-z ]{0,20}yakin|gazi yakin|\btmy\b|3713")),
)


_SERVING = re.compile(r"yasli[^)]{0,12}engelli|engelli[^)]{0,12}(?:yasli|bakim|vefa|hizmet)")


def reserved_out(position: Position, conditions: list[Condition], profile: Profile) -> bool:
    """Is the post kept for people of a status the profile does not state?"""
    text = fold(position.title)
    kinds = {kind for kind, pattern in _RESERVED if pattern.search(text)}
    # "(Yaşlı, Engelli)" names whom the work serves; the index's quota mark for it is a guess.
    serving = bool(_SERVING.search(text))
    if position.structured.quota_type and not serving:
        kinds.add(position.structured.quota_type)
    for condition in conditions:
        if serving and condition.source == "structured":
            continue
        if condition.kind == ConditionKind.quota_type:
            kinds.update(condition.value.options)
    stated = {
        "engelli": profile.disability is True,
        "eski_hukumlu": profile.former_convict is True,
        "yakin": any(
            re.search(r"sehit|gazi|teror", fold(f"{k} {v}")) for k, v in profile.facts.items()
        ),
    }
    return bool(kinds) and not any(stated.get(kind) for kind in kinds)


_FACULTY_POST = re.compile(r"\bogretim uye|\bogr\.? ?uye|\bdocent\b|\bprofesor\b")
_ASSISTS = re.compile(r"sekreter|gorevli|personel|memur|isci|disinda")


def faculty_post(title: str) -> bool:
    """A post the law gives only to holders of a doctorate or a specialty."""
    text = fold(title)
    return bool(_FACULTY_POST.search(text)) and not _ASSISTS.search(text)


# --- a position ----------------------------------------------------------------


@lru_cache(maxsize=4096)
def _clause_needs(texts: tuple[str, ...]) -> tuple[Need, ...]:
    found: list[Need] = []
    preference = False
    for text in texts:
        folded = fold(text)
        if len(folded) <= 100 and folded.rstrip().endswith(":"):
            preference = bool(_PREFERENCE.search(folded))
        if preference:
            continue
        for sentence in sentences_of(text):
            found += demands(sentence)
    return tuple(found)


def _structured_needs(position: Position) -> list[Need]:
    details = position.structured
    found = []
    if details.licences:
        classes = frozenset(c.upper() for c in details.licences if c != "*")
        found.append(Need("licence", classes=classes))
    if details.experience_required or details.experience_years:
        found.append(Need("experience", minimum=details.experience_years))
    if details.language_min is not None:
        found.append(Need("language", minimum=details.language_min))
    if details.ales is not None and details.ales.required:
        found.append(Need("ales", minimum=details.ales.min_score))
    return found


def general_clauses(job: Job, position: Position) -> list[Clause]:
    """The announcement's own sentences, where they speak of this position: not of one
    row among several, nor of a row another source cut out of the announcement."""
    if len(job.positions) > 1 or not position.id.startswith(f"{job.id}#"):
        return []
    return job.clauses


_CLASSES = frozenset(
    {"M", "A", "A1", "A2", "B", "B1", "BE", "C", "C1", "CE", "C1E"}
    | {"D", "D1", "DE", "D1E", "E", "F", "G", "K"}
)
_DOCUMENT_WORDS = {
    "weapon": "silah ruhsatın",
    "certificate": "istenen sertifikan",
    "experience": "iş deneyimin",
    "language": "yabancı dil puanın",
    "ales": "ALES puanın",
}


def missing_documents(job: Job, position: Position, profile: Profile) -> frozenset[str]:
    """What the position requires and the profile does not record, in the person's words."""
    clauses = list(position.clauses) + general_clauses(job, position)
    needs = [
        *_structured_needs(position),
        *title_needs(position.title),
        *_clause_needs(tuple(c.text for c in clauses)),
    ]
    # A title's document may be named by another sentence in the profile's own words.
    unheld = [need for need in needs if not holds(need, profile)]
    classes = sorted(
        {c for need in unheld if need.kind == "licence" for c in need.classes} & _CLASSES
    )
    found = {_DOCUMENT_WORDS[need.kind] for need in unheld if need.kind != "licence"}
    if any(need.kind == "licence" for need in unheld):
        found.add(f"{' veya '.join(classes)} ehliyetin" if classes else "ehliyetin")
    return frozenset(found)


def lacks_document(text: str, profile: Profile) -> bool:
    """Does the sentence require a document the profile does not record?"""
    return any(not holds(need, profile) for need in _clause_needs((text,)))


_ACADEMIC_STAFF = re.compile(
    r"\bogretim (?:elemani|uyesi|gorevlisi)|\barastirma gorevlisi|\b(?:ars|ogr)\. ?gor"
)
# A sentence that frees everyone from ALES; one about doctorate holders frees only them.
_ALES_WAIVED = re.compile(r"\bales\b[^.]{0,60}?\b(?:aranmaz|aranmayacak|istenmez|istenmeyecek)\b")
_SOME_ONLY = re.compile(r"doktora|doktor\b|uzmanlik|yeterlik|meslek yuksekokul")
_ENLISTED = re.compile(r"\bsozlesmeli er\b|\berbas\b")


def title_asks_ales(job: Job, position: Position, profile: Profile) -> bool:
    """An academic staff post needs an ALES score unless it plainly says it does not,
    or the person holds a doctorate."""
    if profile.ales or any(e.level == EducationLevel.doktora for e in profile.educations):
        return False
    if not _ACADEMIC_STAFF.search(fold(position.title)):
        return False
    clauses = list(position.clauses) + general_clauses(job, position)
    return not any(
        _ALES_WAIVED.search(text) and not _SOME_ONLY.search(text)
        for text in (fold(c.text) for c in clauses)
    )


def enlisted_rank(title: str) -> bool:
    """A private's or corporal's post, filled from those below a degree."""
    return _ENLISTED.search(fold(title)) is not None


def asked_levels(position: Position, conditions: list[Condition]) -> set[EducationLevel]:
    """The diploma levels a position is for; empty when it states none."""
    stated = {position.structured.education} if position.structured.education else set()
    stated |= {
        level for c in conditions if c.kind == ConditionKind.education for level in c.value.levels
    }
    return stated


_TITLE_LEVEL = {
    "ilkogretim": EducationLevel.ortaokul,
    "ortaogretim": EducationLevel.lise,
    "onlisans": EducationLevel.onlisans,
    "on lisans": EducationLevel.onlisans,
}


# "En az dört yıllık fakülte veya yüksekokul mezunu": a degree, stated in the title alone.
_FOUR_YEAR = re.compile(
    r"en az (?:dort|4) (?:yil|yillik)(?: sureli)? (?:\w+ )?(?:fakulte|yuksekokul)"
)


def _title_levels(title: str) -> set[EducationLevel]:
    """A level written into the title itself: "DESTEK PERSONELİ (ORTAÖĞRETİM)"."""
    text = fold(title)
    found = {level for word, level in _TITLE_LEVEL.items() if word in text}
    if found and re.search(r"(?<!on )(?<!on)\blisans\b", text):
        found.add(EducationLevel.lisans)
    return found


_LEVEL_FIELD = re.compile(
    r"mezuniyet ?: ?(ilkogretim|ortaogretim|lise|on ?lisans)\b(?![^.;:]{0,60}?\b(?:veya|lisans))"
)


def level_field(texts: Iterable[str]) -> set[EducationLevel]:
    """A level an ad states in its own field: "Mezuniyet: Ortaöğretim"."""
    found = [m[1] for t in texts for m in _LEVEL_FIELD.finditer(fold(t))]
    return {_TITLE_LEVEL.get(w.replace(" ", ""), EducationLevel.lise) for w in found}


def other_level(
    position: Position,
    conditions: list[Condition],
    diplomas: list[str],
    *,
    has_text: bool,
    written: set[EducationLevel] | None = None,
) -> bool:
    """Is the position for a level the person's diplomas do not reach down to, or above them?

    A master's or doctorate holder also holds the lisans, so lisans ads stay theirs.
    """
    order = [level.value for level in EducationLevel]
    if not diplomas:
        return False
    highest = max(map(order.index, diplomas))
    if faculty_post(position.title):
        return highest < order.index(EducationLevel.doktora.value)
    degree = order.index(EducationLevel.lisans.value)
    stated = _FOUR_YEAR.search(fold(position.title))
    if stated and highest < degree and not asked_levels(position, conditions):
        return True
    highest = min(highest, degree)
    asked = (
        asked_levels(position, conditions) or _title_levels(position.title) or (written or set())
    )
    if asked:
        return max(order.index(level.value) for level in asked) < highest
    named = any(c.kind == ConditionKind.department for c in conditions)
    if has_text or named or position.structured.departments:
        return False
    return unskilled(position.title) and highest > order.index(EducationLevel.lise.value)


def names_department(position: Position, departments: list[str]) -> bool | None:
    """Whether the row's departments (or its profession) take one of the person's.

    None when neither names a department, or the person has recorded none.
    """
    listed = list(position.structured.departments) or list(title_programmes(position.title))
    if not listed or not departments:
        return None
    return any(
        fold(own) in fold(other) or programme_key(own) == programme_key(other)
        for own in departments
        for other in listed
    )
