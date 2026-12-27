"""Hard conditions: read only sentences that are understood completely, then check them.

A sentence is read by patterns that must match all of it, so negations,
alternatives and preferences that were not foreseen stay for AI review.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache

from . import faculty
from .models import (
    ISTANBUL,
    Check,
    Clause,
    Condition,
    ConditionKind,
    ConditionValue,
    Education,
    EducationLevel,
    Job,
    Position,
    PositionDetails,
    Profile,
    SourceName,
    Verdict,
    upper,
)
from .places import parse_places, provinces
from .text import fold, programme_key, programmes_in, title_genders

K = ConditionKind


Builder = Callable[[re.Match[str]], "list[Condition] | None"]

UNIVERSAL_KINDS = frozenset(
    {K.citizenship, K.public_rights, K.conviction, K.pension, K.contract_termination}
)


# A requirement of this kind is worded, but the server could not read it.
UNCLEAR = "unclear"

# A longer "sentence" is not one; its patterns are not run and the AI reads it.
MAX_SENTENCE = 2000
# An age limit outside these says nothing about who may apply.
_AGES = range(14, 81)


@dataclass(frozen=True)
class Analysis:
    """``complete``: the conditions account for every word of the text."""

    conditions: list[Condition]
    complete: bool


def _condition(kind: ConditionKind, **value: object) -> Condition:
    return Condition(kind=kind, value=ConditionValue.model_validate(value))


# --- Sentences ---------------------------------------------------------------

_MARKER = re.compile(
    r"\s*(?:[•·●▪■◦❖➢►✓✔*\uf0b7\uf0a7\uf0d8\-–—]"
    r"|\(?(?:\d{1,3}|[a-zçğıöşü]|[IVX]{1,4})\s?[.)\-–](?!\d))\s*"
)
_SENTENCE_BREAK = re.compile(r"(?<=[.;!?])\s+(?=[A-ZÇĞİÖŞÜ(])")
_ALTERNATIVE_VERBS = re.compile(r"m[ae]k[,;]? (?:veya|ya da|yahut)\b")
_CONJUNCTION = re.compile(r"(?<=m[ae]k)(?:, ve | ve |, )")
_MUST_BE = re.compile(
    r" (?:olmalari|olmasi|olmak)? ?(?:gerekmektedir|gerekir|gereklidir|sarttir|zorunludur)$"
)


def _strip_marker(text: str) -> str:
    start = 0
    while marker := _MARKER.match(text, start):
        start = marker.end()
    return text[start:]


def _trim(sentence: str) -> str:
    """Drop closing punctuation and a trailing "ve"."""
    sentence = sentence.rstrip(" .,;:")
    if sentence.endswith((" ve", ",ve", ";ve", ".ve")):
        sentence = sentence[:-2].rstrip(" .,;:")
    return sentence


@lru_cache(maxsize=8192)
def sentences_of(text: str) -> tuple[str, ...]:
    """Folded sentences without their list marker and closing punctuation."""
    found = []
    for raw in _SENTENCE_BREAK.split(_strip_marker(text)):
        sentence = fold(raw).replace("’", "'").replace("‘", "'")
        sentence = _trim(sentence)
        sentence = _MUST_BE.sub(" olmak", sentence)
        if sentence:
            found.append(sentence)
    return tuple(found)


# --- Patterns ----------------------------------------------------------------

_LEVELS = {
    "ilkokul": EducationLevel.ilkokul,
    "ortaokul": EducationLevel.ortaokul,
    "lise": EducationLevel.lise,
    "ortaogretim": EducationLevel.lise,
    "on lisans": EducationLevel.onlisans,
    "onlisans": EducationLevel.onlisans,
    "on-lisans": EducationLevel.onlisans,
    "lisans": EducationLevel.lisans,
    "yuksek lisans": EducationLevel.yuksek_lisans,
    "doktora": EducationLevel.doktora,
}
_LEVEL = "|".join(sorted(_LEVELS, key=len, reverse=True))

_EDUCATION = re.compile(
    rf"(?P<mode>en az |asgari |yalniz |yalnizca |sadece )?(?P<level>{_LEVEL})"
    r"(?: \((?:lise ve dengi(?: okul)?|ortaogretim)\))?"
    r"(?: (?:ve|veya) dengi(?: okul(?:u|lar)?)?)?(?: duzeyinde)?"
    r"(?: (?:kurum(?:u|undan|lar(?:i|in)?(?:dan)?)|okul(?:u|undan|lari(?:ndan)?)?"
    r"|programindan))?"
    r"(?: herhangi bir (?:alanindan|bolumunden))?"
    r" (?:mezunu(?: (?:olmak|olmasi))?|mezun (?:olmak|olmasi))"
)
_EDUCATION_EXCLUDED = re.compile(
    rf"(?:herhangi bir )?(?P<levels>(?:{_LEVEL})(?: (?:ve/veya|veya|ve|ya da) (?:{_LEVEL}))*)"
    r" mezuniyeti (?:bulunmamak|olmamak)"
)
_DEPARTMENT = re.compile(
    r"(?:(?:universitelerin|yuksekogretim kurumlarinin) )?(?P<level>on lisans|lisans)"
    r"(?: duzeyinde(?: egitim veren)?)? (?P<names>[a-z ,]+?) "
    r"(?:bolumunden|programindan|bolumlerinden birinden|bolumlerinin birinden"
    r"|programlarinin birinden) mezun olmak"
)

# --- Faculty limits -----------------------------------------------------------

_FACULTY_NAME = "(?:" + "|".join(map(re.escape, faculty.WRITTEN)) + ")"
_FACULTY_LIST = rf"{_FACULTY_NAME}(?:(?:, ?| ve | veya | ya da |-){_FACULTY_NAME})*"
_NAMED = rf"(?<![a-z])(?P<list>{_FACULTY_LIST}) fakulte"
_GRADUATED = r"(?:mezun (?:olmak|olmasi|olmalari)|(?:birini |birisini )?bitirmis (?:olmak|olmasi))"
_PREAMBLE = (
    r"(?:(?:universitelerin|yuksekogretim kurumlarinin) )?(?:en az (?:dort|4) yillik )?"
    r"(?:yuksekogretim veren |(?:lisans )?(?:duzeyinde )?egitimi? veren[;,]? )?"
)
# These faculties, and perhaps their equivalents. The degree it also asks for is left
# unread: the sentence stays for the education check and the review.
_FACULTIES = re.compile(
    _PREAMBLE + rf"(?P<list>{_FACULTY_LIST}) fakulte(?:leri|si)(?:nden|nin lisans programlarindan)"
    r"(?: (?:veya|ya da) (?:bunlara|buna) denkligi .{0,200}?)? "
    + _GRADUATED
    + r"(?:, \d+(?:\.\d+)*)?"  # the number of the next item of a run-on list
)
# A named faculty with departments: beside them ("ile"), or needed with them ("-nin").
_WITH_DEPARTMENTS = re.compile(
    rf"{_PREAMBLE}(?P<list>{_FACULTY_LIST}) fakulteleri ile [a-z ,-]+? bolumlerinden .*"
    + _GRADUATED
)
_OF_DEPARTMENTS = re.compile(
    r"(?:(?!fakulte).)*?" + _NAMED + r"lerinin (?:asagida isimlerine yer verilen |belirtilen )?"
    r"bolumlerinden mezun (?:olmak|adaylar arasindan secilecektir)"
)
_PLACES_FOR = re.compile(r"(?:(?!fakulte).)*?" + _NAMED + r"leri mezunlari arasindan secilecektir")
# In a title two faculties are also joined by "/".
_TITLE_LIST = rf"{_FACULTY_NAME}(?:(?:, ?| ve | veya | ya da |-| ?/ ?){_FACULTY_NAME})*"
_TITLE_FACULTIES = re.compile(
    rf"\((?:(?P<list>{_TITLE_LIST}) fakulte(?:si|leri)(?: mezunlari)?(?: - \d+ kontenjan)?"
    # Without the word "fakulte", only a list that names a faculty by its initials.
    rf"|(?P<bare>(?=[^()]*(?<![a-z])(?:iibf|sbf)(?![a-z])){_TITLE_LIST}))\)"
)
# Does a sentence limit the faculty? Too wide only means "unknown".
_FACULTY_DEMAND = re.compile(
    _NAMED + r"(?:si|leri)(?:nden|nin lisans programlarin|(?: lisans)? mezun| ile "
    r"|nin [a-z ,]{0,80}?bolum|den )"
)
_NOT_A_LIMIT = re.compile(r"sinav konu|yazili|sozlu|oturum|puan|kpss")
_EQUIVALENT = re.compile(r"(?:bunlara|buna|bunlarin) denkligi")


def _faculties(listed: str) -> list[str]:
    return [faculty.name_of(x) for x in re.findall(_FACULTY_NAME, listed)]


def _faculty_part(sentence: str) -> Condition | None:
    """A faculty limit inside a sentence that asks for more than the faculty."""
    for pattern, other_ways in (
        (_FACULTIES, False),
        (_WITH_DEPARTMENTS, True),
        (_OF_DEPARTMENTS, False),
        (_PLACES_FOR, False),
    ):
        if found := pattern.fullmatch(sentence):
            value = {"options": _faculties(found["list"]), "other_ways": other_ways}
            return _condition(K.faculty, **value)
    return None


def title_faculties(title: str) -> list[str]:
    """The faculties a row's title limits it to, e.g. "… (Hukuk Fakültesi - 15 Kontenjan)"."""
    found = _TITLE_FACULTIES.search(" ".join(fold(title).split()))
    return _faculties(found["list"] or found["bare"]) if found else []


# Announcements that list the positions one by one head each block like this.
BLOCK_HEADING = re.compile(
    r"(?:pozisyonu|pozisyonlari|kadrosu|pozisyonunda istihdam edilebilmek) icin[\s:;]*$"
)
# A faculty requirement in words the list of names may not cover.
_ANY_FACULTY = re.compile(r"fakulte(?:si|leri)(?:nden|nin)\b.*(?:mezun|bitirmis)")

_WORD_NUMBERS = {
    "on sekiz": 18,
    "yirmi bes": 25,
    "otuz bes": 35,
    "otuz": 30,
    "kirk bes": 45,
    "kirk": 40,
    "elli": 50,
}
_AGE_WORDS = "|".join(sorted(_WORD_NUMBERS, key=len, reverse=True))


def _age_number(name: str) -> str:
    return rf"(?P<{name}>\d{{2}}|{_AGE_WORDS})(?: \((?:[a-z ]+|\d{{2}})\))?"


_APPLICATION = (
    r"(?:(?:son )?basvuru (?:tarihi|gunu|suresinin son gunu)(?: itibari(?:yla|yle))?[,]? )?"
)
_AGE_MAX = _age_number("max") + r" yasini (?:doldurmamis|bitirmemis|tamamlamamis)"
_AGE_MIN = _age_number("min") + r" yasini (?:doldurmus|bitirmis|tamamlamis)"
_AGE = re.compile(rf"{_APPLICATION}(?:{_AGE_MIN}(?: olmak)?(?:,| ve)? )?{_AGE_MAX}(?: olmak)?")
_AGE_LOWER = re.compile(rf"{_APPLICATION}{_AGE_MIN}(?: olmak)?")
_AGE_NEW_YEAR = re.compile(
    r"(?:(?:merkezi )?sinavin yapil(?:acagi|digi) yilin|(?P<year>\d{4}) yili(?:nin)?) "
    r"ocak ayinin (?:birinci|ilk|1) gunu(?:nde)?(?: itibari(?:yla|yle))? "
    rf"{_AGE_MAX}(?: olmak)?"
)
_BORN = re.compile(
    r"(?P<day>\d{1,2})[./](?P<month>\d{1,2})[./](?P<year>\d{4})(?: (?:tarihi|tarihinde))?"
    r"(?: (?:ve|veya)(?: bu tarihten)?)? (?:daha )?sonra(?:ki tarihlerde)? "
    r"(?:dogmus olmak|doganlar|dogmus olanlar)"
)

_KPSS_TYPE = r"(?:kpss ?)?(?:\((?:kpss ?)?)?p[ -]?\d{1,3}\)?"
_KPSS_TYPES = rf"{_KPSS_TYPE}(?:(?:, ?| veya | ya da ){_KPSS_TYPE})*"
_KPSS_NAME = r"(?:kpss|kamu personeli? secme sinav[a-z]*(?:['’][a-z]+)?(?: \(kpss\))?)"
_KPSS_PREFIX = re.compile(
    r"^(?:olcme, secme ve yerlestirme merkezi(?: baskanligi)?(?: \(osym\))? (?:tarafindan )?"
    r"|osym (?:tarafindan )?)"
)
_KPSS = re.compile(
    r"(?:(?P<years>\d{4}(?: (?:veya|ya da) \d{4})*)(?: yili(?:nda)?)?"
    r"(?: yapil(?:an|mis olan),?)? )?"
    rf"{_KPSS_NAME}(?: kpss)?(?: \(?b\)? grubu)?(?: icin| sinavindan| sinavinda| sinavinin)? "
    rf"(?P<types>{_KPSS_TYPES})(?: puan(?:i)?)?(?: turu(?:nden|nde))?"
    r"(?: (?:en az|asgari) (?P<min>\d{2}(?:,\d+)?)(?: \([a-z ]+\))?"
    r"(?: ve (?:uzeri|daha yukari|ustu))?(?: puan)?)?"
    r"(?P<verb> (?:almis olmak|almak|olmak|almis olmalari))?"
)
# Only a score given to them or their application being taken lets them in. A bare
# "sayılacaktır" also ends refusals ("geçersiz sayılacaktır"), and "kabul
# edilmeyecek" refuses them: the verb must be positive and follow one of the two.
_KPSS_NOT_MANDATORY = re.compile(
    r"kpss (?:puani )?(?:olmayan|sinavina girme(?:mis|yen))[a-z]*.{0,200}?"
    r"(?:\b\d{2}(?: \([a-z ]+\))?(?: puan)?(?: (?:olarak|almis))?"
    r"|\bbasvurulari(?: da| dahi)?)"
    r" (?:kabul edil(?:ecek|ir|erek|mekte)|sayil(?:acak|ir|makta)"
    r"|degerlendiril(?:ecek|ir|erek|mekte)|dikkate alin(?:acak|ir|arak|makta))"
)

_CITIZENSHIP = re.compile(
    r"(?:turk(?:iye cumhuriyeti)?|t\. ?c\.?) vatandasi olmak(?: veya mavi kart sahibi olmak)?"
)
_PUBLIC_RIGHTS = re.compile(r"kamu haklarindan mahrum (?:olmamak|bulunmamak)")
_CONVICTION = re.compile(
    r"(?:(?:26[./]0?9[./]2004 tarihli(?: ve)? )?(?:5237 sayili )?turk ceza kanunu"
    r"|affa ugramis|kasten islenen).*(?:mahkum|hukumlu) (?:olmamak|bulunmamak)"
)
_ANY_VERB = re.compile(r"\b(?:olmak|olmamak|bulunmamak)\b|\bsahip\b")
_PENSION = re.compile(
    r"(?:(?:herhangi bir )?(?:sosyal guvenlik kurum[a-z]* )?(?:\([a-z ,]+\) )?(?:dan )?)?"
    r"(?:emeklilik|yaslilik|emekli)(?:(?:,| ve| veya)? (?:emeklilik|yaslilik|malulluk|emekli))*"
    r" ayligi (?:almamak|almiyor olmak)(?: \(dul ve yetim ayligi haric\))?"
)
_TERMINATION = re.compile(
    r"(?:gorev yapmakta iken, )?hizmet sozlesmesi esaslarina aykiri hareket etmesi nedeniyle "
    r"kurumlarinca sozlesmesinin feshedilmesi veya sozlesme donemi icinde sozlesmeyi tek "
    r"tarafli feshetmesi halinde.*(?:bir yillik bekleme suresini tamamlamis olmak"
    r"|bir yil gecmedikce.*istihdam edilemez)"
)

_GENDER = re.compile(
    r"(?:cinsiyeti )?(?P<gender>erkek|kadin|bayan)(?: aday(?:lar)?)? olmak"
    r"|(?P<bare>erkek|kadin|bayan) aday(?:lar)?"
)

_MALE_PREFIX = r"(?:erkek adaylar(?:in)?(?: icin)?[,:;]? )?"
_MILITARY_BARE = re.compile(
    rf"{_MALE_PREFIX}{_APPLICATION}askerlik(?:le)? (?:hizmetini )?(?:ilisigi|ilgisi) "
    r"(?:bulunmamak|olmamak)(?: \((?P<list>[^)]*)\))?"
)
_MILITARY_LIST = re.compile(
    rf"{_MALE_PREFIX}(?:askerlik (?:gorevini|hizmetini)|askerligini|muvazzaf askerlik hizmetini) "
    r"(?P<list>[a-z ,]+?) olmak"
)
# The civil service wording: done, deferred or not yet of age are all accepted.
_MILITARY_STATUTE = re.compile(
    rf"{_MALE_PREFIX}askerlik durumu (?:itibari(?:yla|yle))?[;,]? ?askerlikle ilgisi bulunmamak"
    r" veya askerlik cagina gelmemis bulunmak(?:,)? ya da askerlik cagina gelmis ise "
    r"muvazzaf askerlik hizmetini yapmis (?:yahut|veya) ertelenmis "
    r"(?:veya|yahut) yedek sinifa gecirilmis olmak"
)
_MILITARY_WORDS = {
    "yapmis": "completed",
    "tamamlamis": "completed",
    "muaf": "exempt",
    "tecilli": "postponed",
    "tecil": "postponed",
    "ertelenmis": "postponed",
    "ertelettirmis": "postponed",
}
_MILITARY_FILLER = frozenset({"olmak", "veya", "ya", "da", "yahut"})
UNCLEAR_POSTPONEMENT = "unclear_postponed"

_LICENCE_CLASS = r"(?:a1|a2|a|b1|be|b|c1e|c1|ce|c|d1e|d1|de|d|e|f|g|m)"
_BRACKETED_CLASS = re.compile(r"\(([a-g]\d?e?)\)(?= (?:sinifi|veya))")
_LICENCE_LIST = (
    rf"{_LICENCE_CLASS}(?: sinifi)?"
    rf"(?:(?:(?:, ?{_LICENCE_CLASS}(?: sinifi)?)*)(?: veya | ya da ){_LICENCE_CLASS}(?: sinifi)?)*"
)
_LICENCE = re.compile(
    rf"(?:en az )?(?P<list>{_LICENCE_LIST}) (?:surucu belgesi(?:ne)?|ehliyet(?:i|e|ine)?)"
    r"(?: sahibi)?(?: (?:sahip )?olmak)?"
)
_LICENCE_SHORT = re.compile(rf"(?P<list>{_LICENCE_CLASS} veya {_LICENCE_CLASS}) sinifi")


def _province_names() -> dict[str, str]:
    return {fold(name): name for name in provinces()}


_PROVINCE = "|".join(sorted(_province_names(), key=len, reverse=True))
_RESIDENCE = re.compile(
    rf"{_APPLICATION}(?P<list>(?:{_PROVINCE})(?:(?:, ?| veya | ya da )(?:{_PROVINCE}))*)"
    r"(?:'(?:da|de|ta|te)| (?:ili(?:nde)?|il sinirlari (?:icerisinde|icinde|dahilinde)"
    r"|illerinde|illerinden birinde)) ikamet (?:etmek|ediyor olmak)"
)

_ALES = re.compile(
    r"(?:akademik personel ve lisansustu egitimi? giris sinav[a-z]* )?\(?ales\)?"
    r"(?:'?(?:ten|den))?(?: (?P<type>sayisal|sozel|esit agirlik) puan turunden)?"
    r" en az (?P<min>\d{2}(?:,\d+)?)(?: \([a-z ]+\))?(?: puan)? (?:almis olmak|almak|olmak)"
)
_LANGUAGE = re.compile(
    r"(?P<exam>yds|yokdil|yok dil|yabanci dil bilgisi seviye tespit sinavi(?: \(yds\))?)"
    r"(?:'?(?:den|dan|ten))? en az (?P<min>\d{2})(?: \([a-z ]+\))?(?: puan)?"
    r" (?:almis olmak|almak|olmak)"
)
_EXPERIENCE = re.compile(
    r"(?:(?P<field>[a-z ]+?) alaninda )?en az (?P<years>\d{1,2})(?: \([a-z]+\))? yil(?:lik)?"
    r" (?:(?:mesleki|is|fiili) )?(?:tecrube|deneyim)(?:ye|e|i)? sahip olmak"
)
_DISABLED = re.compile(r"(?P<percent>en az (?:% ?|yuzde )\d+ (?:oraninda )?)?engelli olmak")
_FORMER_CONVICT = re.compile(r"eski hukumlu olmak")


def _education(m: re.Match[str]) -> list[Condition]:
    mode = (m["mode"] or "").strip()
    kind = {"en az": "at_least", "asgari": "at_least", "": "graduate"}.get(mode, "exactly")
    return [_condition(K.education, levels=[_LEVELS[m["level"]]], mode=kind)]


def _education_excluded(m: re.Match[str]) -> list[Condition]:
    levels = [_LEVELS[x] for x in re.findall(rf"\b(?:{_LEVEL})\b", m["levels"])]
    return [_condition(K.education_excluded, levels=levels)]


def _department(m: re.Match[str]) -> list[Condition] | None:
    names = [n.strip() for n in re.split(r", | veya | ya da ", m["names"]) if n.strip()]
    if not names or any(re.search(r"\b(?:herhangi|ilgili|bolum|program)", n) for n in names):
        return None
    return [
        _condition(K.education, levels=[_LEVELS[m["level"]]], mode="graduate"),
        _condition(K.department, options=names),
    ]


def _number(text: str) -> int:
    return _WORD_NUMBERS.get(text) or int(text)


def age_limit(value: float | None) -> float | None:
    return value if value is not None and int(value) in _AGES else None


def _age(m: re.Match[str]) -> list[Condition] | None:
    found = m.groupdict()
    minimum = age_limit(_number(found["min"])) if found.get("min") else None
    maximum = age_limit(_number(found["max"])) if found.get("max") else None
    if minimum is None and maximum is None:
        return None
    return [_condition(K.age, minimum=minimum, maximum=maximum)]


def _age_new_year(m: re.Match[str]) -> list[Condition] | None:
    if age_limit(_number(m["max"])) is None:
        return None
    reference = date(int(m["year"]), 1, 1) if m["year"] else None
    return [
        _condition(
            K.age, maximum=_number(m["max"]), reference_date=reference, boundary_inclusive=True
        )
    ]


def _born(m: re.Match[str]) -> list[Condition] | None:
    try:
        born = date(int(m["year"]), int(m["month"]), int(m["day"]))
    except ValueError:
        return None
    return [_condition(K.age, born_on_or_after=born)]


def _score(text: str | None) -> float | None:
    return float(text.replace(",", ".")) if text else None


def _kpss(m: re.Match[str]) -> list[Condition] | None:
    if not (m["min"] or m["verb"]):
        return None
    types = [f"P{n}" for n in re.findall(r"p[ -]?(\d{1,3})", m["types"])]
    years = [int(y) for y in re.findall(r"\d{4}", m["years"] or "")]
    return [_condition(K.kpss, options=types, minimum=_score(m["min"]), exam_years=years)]


def kpss_code(written: str) -> str:
    """ "KPSS P93", "P-93" and "kpssp93" all name P93."""
    found = re.search(r"p[ -]?(\d{1,3})(?!\d)", fold(written))
    return f"P{found[1]}" if found else upper(written.strip())


def _universal(kind: ConditionKind) -> Builder:
    return lambda _: [_condition(kind)]


def _conviction(m: re.Match[str]) -> list[Condition] | None:
    body = m.string[: m.string.rfind(" ")]
    return None if _ANY_VERB.search(body) else [_condition(K.conviction)]


def _gender(m: re.Match[str]) -> list[Condition]:
    word = m["gender"] or m["bare"]
    return [_condition(K.gender, options=["male" if word == "erkek" else "female"])]


def _military_options(text: str) -> list[str] | None:
    options: list[str] = []
    for word in re.findall(r"[a-z]+", text):
        if word in _MILITARY_WORDS:
            options.append(_MILITARY_WORDS[word])
        elif word not in _MILITARY_FILLER:
            return None
    return sorted(set(options)) or None


def _military(m: re.Match[str]) -> list[Condition] | None:
    listed = m["list"]
    if listed is None:
        options: list[str] | None = ["completed", "exempt", UNCLEAR_POSTPONEMENT]
    else:
        options = _military_options(listed)
    return None if options is None else [_condition(K.military, options=options)]


def _military_statute(_: re.Match[str]) -> list[Condition]:
    return [_condition(K.military, options=["completed", "exempt", UNCLEAR_POSTPONEMENT])]


def _licence(m: re.Match[str]) -> list[Condition]:
    classes = re.findall(rf"\b{_LICENCE_CLASS}\b", m["list"])
    return [_condition(K.licence, options=[upper(c) for c in classes])]


def _residence(m: re.Match[str]) -> list[Condition]:
    names = _province_names()
    found = re.findall(rf"\b(?:{_PROVINCE})\b", m["list"])
    return [_condition(K.residence, options=[names[x] for x in found])]


def _ales(m: re.Match[str]) -> list[Condition]:
    types = [m["type"].replace(" ", "_")] if m["type"] else []
    return [_condition(K.ales, options=types, minimum=_score(m["min"]))]


def _language(m: re.Match[str]) -> list[Condition]:
    exam = "YÖKDİL" if "dil" in m["exam"] and "yok" in m["exam"] else "YDS"
    return [_condition(K.language, options=[exam], minimum=_score(m["min"]))]


def _experience(m: re.Match[str]) -> list[Condition]:
    field = [m["field"].strip()] if m["field"] else []
    return [_condition(K.experience, options=field, minimum=float(m["years"]))]


def _disabled(_: re.Match[str]) -> list[Condition]:
    return [_condition(K.quota_type, options=["engelli"])]


_PATTERNS: tuple[tuple[re.Pattern[str], Builder], ...] = (
    (_EDUCATION, _education),
    (_EDUCATION_EXCLUDED, _education_excluded),
    (_DEPARTMENT, _department),
    (_AGE, _age),
    (_AGE_LOWER, _age),
    (_AGE_NEW_YEAR, _age_new_year),
    (_BORN, _born),
    (_KPSS, _kpss),
    (_CITIZENSHIP, _universal(K.citizenship)),
    (_PUBLIC_RIGHTS, _universal(K.public_rights)),
    (_CONVICTION, _conviction),
    (_PENSION, _universal(K.pension)),
    (_TERMINATION, _universal(K.contract_termination)),
    (_GENDER, _gender),
    (_MILITARY_BARE, _military),
    (_MILITARY_LIST, _military),
    (_MILITARY_STATUTE, _military_statute),
    (_LICENCE, _licence),
    (_LICENCE_SHORT, _licence),
    (_RESIDENCE, _residence),
    (_ALES, _ales),
    (_LANGUAGE, _language),
    (_EXPERIENCE, _experience),
    (_DISABLED, _disabled),
    (_FORMER_CONVICT, lambda _: [_condition(K.quota_type, options=["eski_hukumlu"])]),
)


def _match(sentence: str) -> list[Condition] | None:
    sentence = _BRACKETED_CLASS.sub(r"\1", sentence)
    for pattern, build in _PATTERNS:
        if found := pattern.fullmatch(sentence):
            return build(found)
    return None


# The floor is a condition; the ranking that follows is not decided here.
_KPSS_RANKED = re.compile(
    r"(?P<head>.+? puan) almak kaydiyla, (?:muracaat|basvur)[a-z ]*en yuksek puandan "
    r"baslan(?:arak|mak).*(?:girmek|olmak)"
)
# Sentences that restrict the field of study: the level is certain, the rest is not read.
_PROGRAMME = re.compile(
    r"(?!.*\b(?:yuksek lisans|doktora|lise|ortaogretim|ortaokul|ilkogretim|ilkokul)\b)"
    r"(?!.*\b(?:olup|olmayan|olmamak|sahip)\b)"
    r"(?:(?!\blisans\b).)*?\b(?P<level>on lisans|onlisans|lisans)\b(?:(?!\blisans\b).)*"
    r"\b(?:program|bolum)[a-z]*(?:(?!\blisans\b).)* mezun olmak"
)
_VOCATIONAL = re.compile(
    r"(?!.*\b(?:ya da|olup|olmayan|lisans|ortaokul|ilkogretim|ilkokul)\b)"
    r"ortaogretim kurumlarinin .*\b(?:alan|dal|bolum)[a-z]*.* mezun olmak"
)


def _partial(sentence: str) -> list[Condition]:
    """What is certain in a sentence that says more than can be read."""
    if ranked := _KPSS_RANKED.fullmatch(sentence):
        head = _KPSS_PREFIX.sub("", ranked["head"])
        found = _KPSS.fullmatch(f"{head} almak")
        return (_kpss(found) or []) if found else []
    if programme := _PROGRAMME.fullmatch(sentence):
        return [_condition(K.education, levels=[_LEVELS[programme["level"]]], mode="graduate")]
    if _VOCATIONAL.fullmatch(sentence):
        return [_condition(K.education, levels=[EducationLevel.lise], mode="graduate")]
    return []


@lru_cache(maxsize=8192)
def _analyse_sentence(sentence: str) -> Analysis:
    if len(sentence) > MAX_SENTENCE:
        return Analysis([], False)
    if (whole := _match(sentence)) is not None:
        percent = _DISABLED.fullmatch(sentence)
        return Analysis(whole, not (percent and percent["percent"]))
    if _KPSS_NOT_MANDATORY.search(sentence):
        return Analysis([_condition(K.kpss, not_mandatory=True)], False)
    if found := _faculty_part(sentence):
        return Analysis([found], False)
    if partial := _partial(sentence):
        return Analysis(partial, False)
    if _ALTERNATIVE_VERBS.search(sentence):
        return Analysis([], False)
    parts = _CONJUNCTION.split(sentence)
    if len(parts) < 2:
        return Analysis([], False)
    conditions: list[Condition] = []
    unread: list[str] = []
    for part in parts:
        matched = _match(_trim(part))
        if matched is None:
            unread.append(part)
        else:
            conditions.extend(matched)
    # A part that was not read may widen or limit a part that was.
    rest = " ".join(unread)
    if _EXCEPTION.search(rest):
        conditions = [c for c in conditions if c.kind in UNIVERSAL_KINDS]
    conditions = [
        c for c in conditions if c.kind in UNIVERSAL_KINDS or not _MENTIONS[c.kind].search(rest)
    ]
    return Analysis(conditions, not unread)


_ENDS_OPEN = re.compile(r"\b(?:veya|ya da|yahut|ve/veya)[\s,;:]*$")
_EXCEPTION = re.compile(
    r"\b(?:aranmaz|aranmayacak|aranmamaktadir|aranmaksizin|haric|muaf|muaftir|istisna[a-z]*"
    r"|basvurabilir|basvurabilecek[a-z]*|sayilir)\b|^\(?ancak\b"
)


@lru_cache(maxsize=8192)
def analyse(text: str) -> Analysis:
    """Read one clause on its own, without the rest of the announcement."""
    if _ENDS_OPEN.search(fold(text)) or text.rstrip().endswith(":"):
        return Analysis([], False)
    conditions: list[Condition] = []
    complete = True
    exception = False
    for sentence in sentences_of(text):
        found = _analyse_sentence(sentence)
        conditions.extend(found.conditions)
        if not found.complete:
            complete = False
            if not found.conditions and _EXCEPTION.search(sentence):
                exception = True
    if exception:
        conditions = [c for c in conditions if c.kind in UNIVERSAL_KINDS]
        complete = False
    return Analysis(conditions, complete and bool(conditions))


# --- The announcement around a clause ----------------------------------------

_SUB_ITEM = re.compile(
    r"^\s*(?:\(?[a-zçğıöşü]\s?[.)\-](?!\d)|[•·●▪■◦❖➢►✓✔*\uf0b7\uf0a7\uf0d8\-–—])"
)
_NUMBERED = re.compile(r"^\s*(?:\(?\d{1,3}|[IVX]{1,4})\s?[.)\-–](?!\d)")
_HEADING_WORDS = re.compile(
    r"(?:sartlar[a-z]*|kosullar[a-z]*|nitelikler[a-z]*|hususlar|sebebi|bilgiler|belgeler)[\W]*$"
)
_ONE_OF = re.compile(r"\b(?:birine|birinden|birini|herhangi biri)\b")
# A lead-in for some applicants only; one that just names the position is not.
_CONDITIONAL_LEAD = re.compile(
    r"\b(?:erkek|kadin|bayan|olanlar[a-z]*|mezunlar[a-z]*|durumunda)\b"
    r"|^(?!.*\b(?:pozisyon|kadro|unvan|basvur|aranacak|aranan|istihdam)).*\bicin\b"
)
_GENERAL = re.compile(r"\bgenel (?:basvuru )?(?:sart|kosul|nitelik)")
_SPECIAL = re.compile(
    r"\b(?:ozel (?:sart|kosul|nitelik)|aranan nitelik|pozisyon[a-z]* icin|kadro[a-z]* icin"
    r"|unvan[a-z]* icin|tablo)"
)


def is_heading(text: str, folded: str) -> bool:
    if len(folded) > 100:
        return False
    if re.search(r"(?:olmak|olmamak|bulunmamak)[\s.,;:]*$", folded):
        return False
    letters = [ch for ch in text if ch.isalpha()]
    capitals = bool(letters) and all(ch.isupper() for ch in letters) and len(folded.split()) > 1
    return capitals or folded.endswith(":") or bool(_HEADING_WORDS.search(folded))


@dataclass(frozen=True)
class _Read:
    clause: Clause
    analysis: Analysis
    general: bool
    strict: bool
    preferred: bool  # a preference, which requires nothing
    special: bool  # under a heading for some positions only


def _marker_style(text: str) -> str:
    if _SUB_ITEM.match(text):
        return "sub"
    return "number" if _NUMBERED.match(text) else "none"


# A list under one of these names who may NOT apply.
_REFUSAL_LEAD = re.compile(
    r"basvur[a-z]* (?:yapamaz|yapamayacak|yapilamaz|edemez|edemeyecek"
    r"|kabul edilme(?:z|yecek)|alinmayacak|alinmaz)"
    r"|basvuramaz|basvuramayacak|yapamayacak olanlar|alinmayacaklar"
)
_PREFERENCE_HEADING = re.compile(r"tercih (?:sebe|neden)|oncelik")
# "Aşağıdaki ... olanlara öncelik verilecektir." introduces a list without a colon.
_PREFERENCE_LEAD = re.compile(r"asagi.{0,200}?oncelik (?:verilecek|taninacak|verilir)")
_GROUP_HEADING = re.compile(r"(?P<group>erkek|kadin|bayan)(?: aday[a-z]*)?(?: icin)?[\s:;]*")
_ALTERNATIVE_START = re.compile(r"(?:veya|ya da|yahut|veyahut)\b")


@lru_cache(maxsize=4096)
def _read_cached(pairs: tuple[tuple[str, str], ...], strict: bool) -> tuple[_Read, ...]:
    """Read each clause in its place: under preferences and alternatives nothing counts."""
    found: list[_Read] = []
    general = False
    special = False
    preference = False
    lead: str | None = None  # marker style of a lead-in whose items are conditional
    open_end = False
    refused = False
    group: str | None = None  # the items below a "men"/"women" heading
    alternative = [bool(_ALTERNATIVE_START.match(bare_sentence(t))) for _, t in pairs] + [False]
    for index, (clause_id, text) in enumerate(pairs):
        clause = Clause(id=clause_id, text=text)
        folded = fold(clause.text)
        style = _marker_style(clause.text)
        heading = is_heading(clause.text, folded)
        if lead is not None and (heading or style == lead != "none"):
            lead = None
        named = _GROUP_HEADING.fullmatch(bare_sentence(clause.text))
        if heading or folded.endswith(":"):
            requirements = bool(re.search(r"sart|kosul|aranan", folded))
            if _PREFERENCE_HEADING.search(folded):
                preference = True
            elif requirements:
                preference = False
            if _REFUSAL_LEAD.search(folded):
                refused = True
            elif requirements or style != "sub":
                refused = False
            if heading and style != "sub":
                group = None
        elif _PREFERENCE_LEAD.search(folded):
            preference = True
        elif folded.startswith("asagi") and _REFUSAL_LEAD.search(folded):
            refused = True
        if named and style != "sub":
            group = named["group"]
        if heading or len(folded) < 100:
            if _SPECIAL.search(folded):
                general, special = False, True
            elif _GENERAL.search(folded):
                general, special = True, False
            elif heading and style != "sub":
                general = False
        elif _SPECIAL.search(folded):
            general, special = False, True
        analysis = analyse(clause.text)
        ignored = preference or lead is not None or open_end or "tercih" in folded
        ignored = ignored or refused or named is not None or "oncelik" in folded
        ignored = ignored or alternative[index] or alternative[index + 1]
        if ignored:
            analysis = Analysis([], False)
        elif group is not None:
            # Military duty is the men's anyway; anything else may bind that group only.
            kept = [c for c in analysis.conditions if group == "erkek" and c.kind == K.military]
            analysis = Analysis(kept, analysis.complete and len(kept) == len(analysis.conditions))
        found.append(
            _Read(clause, analysis, general, strict, preference or "tercih seb" in folded, special)
        )
        introduces = _ONE_OF.search(folded) or _CONDITIONAL_LEAD.search(folded)
        if lead is None and folded.endswith((":", ";")) and introduces:
            lead = style
        open_end = bool(_ENDS_OPEN.search(folded))
    return tuple(found)


_MENTIONS: dict[ConditionKind, re.Pattern[str]] = {
    kind: re.compile(pattern)
    for kind, pattern in {
        K.education: r"mezun|ogrenim",
        K.education_excluded: r"mezun",
        K.department: r"mezun",
        K.kpss: r"kpss|kamu personel",
        K.age: r"\byas(?:i|in|ini|inda|indan)?\b|dogumlu|\bdogan|dogmus",
        K.gender: r"\b(?:erkek|kadin|bayan|cinsiyet)",
        K.military: r"asker",
        K.faculty: _FACULTY_DEMAND.pattern,
        K.licence: r"ehliyet|surucu",
        K.residence: r"ikamet",
        K.ales: r"\bales\b",
        K.experience: r"tecrube|deneyim",
        K.language: r"\byds\b|yokdil|yabanci dil",
        K.quota_type: r"engelli|hukumlu",
    }.items()
}


def _mentioned_elsewhere(kind: ConditionKind, reads: tuple[_Read, ...], shared: bool) -> bool:
    """Is there unread wording that might limit or cancel a condition of this kind?

    An exception anywhere counts. Any other mention counts against a condition
    from wording ``shared`` by several positions, or within the position's own.
    """
    pattern = _MENTIONS[kind]
    for read in reads:
        if read.analysis.complete:
            continue
        for sentence in sentences_of(read.clause.text):
            if not pattern.search(sentence):
                continue
            if _analyse_sentence(sentence).complete and not (read.strict and not read.general):
                continue
            if (shared and read.strict) or _EXCEPTION.search(sentence):
                return True
    return False


# Kinds an AI answer may never settle: wording of one that was not read stays unknown.
_DECIDED_BY_SERVER = (K.education, K.kpss, K.age, K.gender, K.military, K.faculty)
# Kinds that may be read from whole-announcement text when every row shares them.
_SHARED_BY_ROWS = frozenset({K.education, K.kpss, K.age, K.military, K.faculty})

_NOT_A_DEGREE = re.compile(
    r"mezuniyet (?:belge|tarih|bilgi|durum)[a-z]*|mezun belgesi"
    r"|(?:yabanci|yurt ?disi(?:ndaki)?) [a-z ]{0,40}?mezunlar[a-z]*"
)
_LEVEL_WORD = re.compile(
    r"\b(?:on lisans|onlisans|(?<!yuksek )lisans(?!ustu)|lise|ortaogretim|ilkokul|ilkogretim"
    r"|ortaokul)\b"
)
_LEVEL_WORDS = {
    "on lisans": EducationLevel.onlisans,
    "onlisans": EducationLevel.onlisans,
    "lisans": EducationLevel.lisans,
    "lise": EducationLevel.lise,
    "ortaogretim": EducationLevel.lise,
    "ilkokul": EducationLevel.ilkokul,
    "ilkogretim": EducationLevel.ortaokul,
    "ortaokul": EducationLevel.ortaokul,
}
_KPSS_WORD = re.compile(r"kpss|kamu personeli? secme")
_KPSS_DEMAND = re.compile(
    r"\bp[ -]?\d{1,3}\b|kpssp[ -]?\d|\b(?:en az|asgari|taban)\b"
    r"|(?:olmayan|girmeyen|girmemis)[a-z]*\b.{0,80}?"
    r"(?:(?:kabul edil|sayil|degerlendiril|alin)m[ae]|basvurama"
    r"|gecersiz|yapilmamis|red(?:d| )edil|basarisiz|elen(?:ecek|ir|mis)|degerlendirme disi|iptal)"
    r"|puan[a-z]* (?:almis|almak|alan|olmak|sahip)|sinav[a-z]* (?:girmis|katilmis) ol"
    r"|ve (?:daha yukari|uzeri) puan"
)
_AGE_DEMAND = re.compile(
    r"yas(?:ini|ina)? (?:doldur|bitir|tamamla|gun al)|dogmus ol|sonra(?:ki tarihlerde)? dog"
    r"|\bdogumlu|\byas (?:sart|sinir)|\d\d yasindan|yasindan (?:gun|buyuk|kucuk)"
)
_GENDER_WORD = re.compile(r"\b(?:erkek|kadin|bayan)\b|\bcinsiyet[a-z]*")
_BOTH_GENDERS = re.compile(
    r"\b(?:kadin|bayan) (?:ve|veya|/) ?erkek\b|\berkek (?:ve|veya|/) ?(?:kadin|bayan)\b"
    r"|kadin/erkek|erkek/kadin"
)
_BODY_MEASURE = re.compile(r"\b(?:boy|boyu|boyunda|kilo|kilosu)\b")
_MILITARY_DEMAND = re.compile(r"olmak|olmamak|bulunmama|olmamasi|yapmis|muaf|tecil")


def _demands(kind: ConditionKind, sentence: str) -> bool:
    """Does the sentence word a requirement of this kind? Too wide only means "unknown"."""
    folded = fold(sentence)
    if kind == K.education:
        rest = _NOT_A_DEGREE.sub(" ", folded)
        if "belge" in rest and not re.search(r"mezun(?:u)? (?:ol(?:mak|masi|anlar)\b)", rest):
            return False  # a list of documents to hand in
        return bool(
            re.search(
                r"\bmezun|\bbitirmis ol|diploma(?:si(?:na)?)? sahi[pb]"
                r"|(?:ogrenim|egitim)(?:ini)? (?:tamamlamis|bitirmis) ol",
                rest,
            )
        )
    if kind == K.kpss:
        if re.search(r"hak (?:kazandirmaz|saglamaz)|hak teskil etmez", folded):
            return False
        return bool(_KPSS_WORD.search(folded) and _KPSS_DEMAND.search(folded))
    if kind == K.age:
        return bool(_AGE_DEMAND.search(folded))
    if kind == K.faculty:
        limit = _FACULTY_DEMAND.search(folded) and not _NOT_A_LIMIT.search(folded)
        return bool(limit and re.search(r"mezun|bitirmis|arasindan", folded))
    military = "asker" in folded
    if kind == K.military:
        return military and bool(_MILITARY_DEMAND.search(folded))
    # A clause about the military duty of men, or their height, does not restrict who applies.
    if military or _BODY_MEASURE.search(folded):
        return False
    return bool(_GENDER_WORD.search(_BOTH_GENDERS.sub(" ", folded)))


def _sentence_kinds(sentence: str) -> set[ConditionKind]:
    return {
        c.kind for c in _analyse_sentence(_strip_marker(fold(sentence)).rstrip(" .,;:")).conditions
    }


def _key(value: ConditionValue) -> str:
    return value.model_dump_json()


def _shared_by_every_row(condition: Condition, reads: tuple[_Read, ...]) -> bool:
    """Is this the only thing the announcement says about its kind, for every position?"""
    kind, value = condition.kind, condition.value
    whole = " ".join(fold(read.clause.text) for read in reads)
    if re.search(
        r"\bozel (?:sart|kosul|nitelik)|(?:pozisyon|kadro|unvan)[a-z]* icin aranan", whole
    ):
        return False
    wanted = _key(value)
    for read in reads:
        if read.preferred or not any(_demands(kind, x) for x in sentences_of(read.clause.text)):
            continue
        found = {_key(c.value) for c in read.analysis.conditions if c.kind == kind}
        if found != {wanted}:
            return False
    if kind == K.education:
        rest = _NOT_A_DEGREE.sub(" ", whole)
        named = {_LEVEL_WORDS[m[0]] for m in _LEVEL_WORD.finditer(rest)}
        return named <= set(value.levels)
    if kind == K.kpss:
        types = {
            f"P{n}"
            for n in re.findall(r"\bp[ -]?(\d{1,3})\b|kpssp[ -]?(\d{1,3})", whole)
            for n in n
            if n
        }
        return types <= set(value.options)
    if kind == K.age:
        ages = {float(n) for n in re.findall(r"\b(\d\d) (?:\([a-z ]+\) )?yas", whole)}
        return ages <= {value.minimum, value.maximum}
    return True


_PLACED_BY_KPSS = re.compile(r"(?:dogrudan )kpss puan(?:i)? (?:siralamasina|sirasina) gore")
_REFERRING = re.compile(r"belirtilen|belirlenen|aranan|istenen|gerekli olan|karsisinda")
_CONCRETE = {
    K.education: _LEVEL_WORD,
    K.kpss: re.compile(r"\bp[ -]?\d|kpssp[ -]?\d|(?:en az|asgari) \d\d"),
}


def _only_refers(kind: ConditionKind, sentence: str) -> bool:
    """Does it point at a requirement stated elsewhere without naming a value?"""
    folded = fold(sentence)
    return (
        kind in _CONCRETE
        and "tablo" not in folded
        and bool(_REFERRING.search(folded))
        and not _CONCRETE[kind].search(folded)
    )


def bare_sentence(text: str) -> str:
    return _strip_marker(fold(text)).rstrip(" .,;:")


def _other_rows(shared: tuple[_Read, ...], own: tuple[_Read, ...]) -> set[str]:
    """Shared clauses that need not hold this row open.

    Some positions carry their full wording themselves. A shared clause repeated
    there is judged there; and when the shared text lists the positions one by
    one (it repeats this row's special conditions), its special sections speak
    of the other rows.
    """
    mine = {bare_sentence(read.clause.text) for read in own}
    repeated = {read.clause.id for read in shared if bare_sentence(read.clause.text) in mine}
    listing = any(
        read.clause.id in repeated
        and read.special
        and any(_demands(kind, read.clause.text) for kind in _DECIDED_BY_SERVER)
        for read in shared
    )
    if listing:
        repeated |= {read.clause.id for read in shared if read.special}
    return repeated


def _unread(
    shared: tuple[_Read, ...], own: tuple[_Read, ...], found: list[Condition]
) -> list[Condition]:
    """An "unclear" condition for each clause whose requirement was not turned into one."""
    decided = {(c.kind, c.clause_id) for c in found}
    known = {c.kind for c in found}
    skipped = _other_rows(shared, own)
    unclear = []
    for read in shared + own:
        if read.preferred or read.clause.id in skipped:
            continue
        sentences = sentences_of(read.clause.text)
        for kind in _DECIDED_BY_SERVER:
            demanding = [x for x in sentences if _demands(kind, x)]
            if kind in known:
                demanding = [x for x in demanding if not _only_refers(kind, x)]
            if not demanding:
                continue
            here = (kind, read.clause.id) in decided
            if here and all(kind in _sentence_kinds(x) for x in demanding):
                continue
            # A compound or partly read clause yields its condition from a part.
            if here and len(demanding) == 1 and len(sentences) == 1:
                continue
            value = ConditionValue(options=[UNCLEAR])
            unclear.append(Condition(kind=kind, value=value, clause_id=read.clause.id))
    # Placement by exam score needs a score, even when no sentence asks for one.
    if K.kpss not in known and all(c.kind != K.kpss for c in unclear):
        for read in shared + own:
            if _PLACED_BY_KPSS.search(fold(read.clause.text)):
                value = ConditionValue(options=[UNCLEAR])
                unclear.append(Condition(kind=K.kpss, value=value, clause_id=read.clause.id))
                break
    return unclear


def _bounds(condition: Condition) -> list[tuple[str, str]]:
    """What must agree when a kind is stated twice."""
    value = condition.value
    if condition.kind == K.age:
        parts = {
            "min": value.minimum,
            "max": None
            if value.maximum is None
            else (value.maximum, value.reference_date, value.boundary_inclusive),
            "born": value.born_on_or_after,
        }
        return [(f"age:{name}", str(part)) for name, part in parts.items() if part is not None]
    return [(condition.kind.value, value.model_dump_json())]


def _exam_year(reads: tuple[_Read, ...]) -> int | None:
    pattern = re.compile(
        r"\b(\d{4}) yilinda yapil(?:acak|an) (?:[a-z]+ ){0,4}?(?:giris|sozlu|yazili|yarisma) sinav"
    )
    years = {int(y) for read in reads for y in pattern.findall(fold(read.clause.text))}
    return years.pop() if len(years) == 1 else None


def _from_text(
    reads: tuple[_Read, ...], closes_at: datetime | None, promote: bool
) -> list[Condition]:
    year = _exam_year(reads)
    deadline = None if closes_at is None else closes_at.astimezone(ISTANBUL).date()
    found: list[Condition] = []
    promoted: set[tuple[ConditionKind, str]] = set()
    every_row = lru_cache(maxsize=None)(
        lambda kind, value: _shared_by_every_row(
            _condition(kind, **ConditionValue.model_validate_json(value).model_dump()), reads
        )
    )
    mentioned = lru_cache(maxsize=None)(
        lambda kind, shared: _mentioned_elsewhere(kind, reads, shared)
    )
    for read in reads:
        for condition in read.analysis.conditions:
            if read.strict and not read.general and condition.kind not in UNIVERSAL_KINDS:
                if not promote or condition.kind not in _SHARED_BY_ROWS:
                    continue
                if not every_row(condition.kind, _key(condition.value)):
                    continue
                promoted.add((condition.kind, read.clause.id))
            value = condition.value
            if condition.kind == K.age and value.born_on_or_after is None:
                reference = value.reference_date
                if value.boundary_inclusive and reference is None:
                    if year is None:
                        continue
                    reference = date(year, 1, 1)
                value = value.model_copy(update={"reference_date": reference or deadline})
            found.append(condition.model_copy(update={"value": value, "clause_id": read.clause.id}))

    stated: dict[str, set[str]] = {}
    for condition in found:
        for key, part in _bounds(condition):
            stated.setdefault(key, set()).add(part)
    merged = {K.education_excluded, *UNIVERSAL_KINDS}
    conflicting = {
        condition.kind
        for condition in found
        if condition.kind not in merged
        and any(len(stated[key]) > 1 for key, _ in _bounds(condition))
    }
    strict_ids = {read.clause.id for read in reads if read.strict}
    doubtful = {
        (c.kind, c.clause_id)
        for c in found
        if c.kind not in UNIVERSAL_KINDS
        and mentioned(c.kind, c.clause_id in strict_ids and (c.kind, c.clause_id) not in promoted)
    }
    if any(c.value.not_mandatory for c in found if c.kind == K.kpss):
        found = [c for c in found if c.kind != K.kpss or c.value.not_mandatory]
        conflicting.discard(K.kpss)
        doubtful = {key for key in doubtful if key[0] != K.kpss}
    return [c for c in found if c.kind not in conflicting and (c.kind, c.clause_id) not in doubtful]


def _from_structured(details: PositionDetails, deadline: date | None) -> list[Condition]:
    found: list[Condition] = []

    def add(kind: ConditionKind, **value: object) -> None:
        found.append(_condition(kind, **value).model_copy(update={"source": "structured"}))

    if details.education is not None:
        add(K.education, levels=[details.education], mode="graduate")
    requirement = details.kpss_requirement
    if requirement == "girmeyen_puani_sayilir":
        add(K.kpss, not_mandatory=True)
    elif requirement != "gerekmez" and (
        requirement == "gerekli" or details.kpss_types or details.kpss_min is not None
    ):
        add(
            K.kpss,
            options=[kpss_code(t) for t in details.kpss_types],
            minimum=details.kpss_min,
            not_stated=requirement != "gerekli",
        )
    minimum, maximum = age_limit(details.age_min), age_limit(details.age_max)
    if minimum is not None or maximum is not None:
        add(K.age, minimum=minimum, maximum=maximum, reference_date=deadline)
    if details.gender:
        add(K.gender, options=[details.gender])
    if details.licences:
        add(K.licence, options=[upper(x) for x in details.licences])
    if details.experience_required or details.experience_years:
        add(K.experience, minimum=details.experience_years)
    if details.residence:
        places = sorted(parse_places(details.residence).provinces)
        if places:
            add(K.residence, options=places)
    if details.departments:
        add(K.department, options=[fold(x) for x in details.departments])
    if details.language_min is not None:
        add(K.language, minimum=details.language_min)
    if details.ales is not None and details.ales.required:
        add(K.ales, options=details.ales.types, minimum=details.ales.min_score)
    if details.military:
        add(K.military)  # the source codes' meaning is unconfirmed
    if details.quota_type:
        add(K.quota_type, options=[details.quota_type])
    return found


@dataclass(frozen=True)
class _Source:
    """Everything the conditions of a position depend on, so that it can be a cache key."""

    shared: tuple[tuple[str, str], ...]
    shared_strict: bool
    own: tuple[tuple[str, str], ...]
    own_strict: bool
    closes_at: datetime | None
    structured: str | None  # PositionDetails as JSON, when the source's fields count
    promote: bool  # the shared text is the position's own announcement
    official: bool  # the shared text is a readable official announcement


@lru_cache(maxsize=4096)
def _conditions(source: _Source) -> tuple[Condition, ...]:
    shared = _read_cached(source.shared, source.shared_strict)
    own = _read_cached(source.own, source.own_strict)
    reads = shared + own
    found = _from_text(reads, source.closes_at, source.promote)
    # Another post's block ("Avukat için: Hukuk fakültesinden …") limits no faculty here.
    skipped = _other_rows(shared, own)
    found = [c for c in found if c.kind != K.faculty or c.clause_id not in skipped]
    if source.structured is not None:
        details = PositionDetails.model_validate_json(source.structured)
        closes = source.closes_at
        deadline = None if closes is None else closes.astimezone(ISTANBUL).date()
        written = {c.kind for c in found}
        if source.official:
            announced = " ".join(fold(read.clause.text) for read in shared)
            written |= {kind for kind, words in _MENTIONS.items() if words.search(announced)}
        found += [c for c in _from_structured(details, deadline) if c.kind not in written]
    text_found = [c for c in found if c.source == "text"]
    return tuple(found + _unread(shared, own, text_found))


# --- ÖSYM qualification codes ------------------------------------------------

# A row of the placement tables lists codes; each code is one clause "k<code>"
# with the official text (eligibility.with_codes). Education codes (2xxx, 3xxx,
# 4xxx) on one row are alternatives, every other code is required.
_CODE_ID = re.compile(r"k(\d{4})")
_CODE_PREFIX = re.compile(r"^nitelik kodu \d{4}: ")
_CODE_LEVELS = {
    "2": EducationLevel.lise,
    "3": EducationLevel.onlisans,
    "4": EducationLevel.lisans,
}
# Full matches only: a meaning is used when the official sentence says exactly that.
_CODE_GENDER = re.compile(r"cinsiyeti (erkek|kadin) olmak\.?")
_CODE_LICENCE = re.compile(rf"({_LICENCE_CLASS}) sinifi surucu belgesi sahibi olmak\.?")
_CODE_ANY_PROGRAM = re.compile(
    r"herhangi bir (?:on ?)?lisans programindan mezun olmak\.?"
    r"|ortaogretim kurumlarinin herhangi bir alanindan mezun olmak\.?"
)
_CODE_PROGRAMS = re.compile(
    r"(?P<list>.+?) (?:(?:(?:on ?)?lisans )?program(?:i(?:ndan)?"
    r"|lar(?:inin|indan)(?: herhangi)?(?: birinden)?)|bolumunden) mezun olmak\.?"
)
# A code that describes the post and asks nothing of the applicant.
_CODE_INFORMATION = re.compile(r"bu kadro/pozisyonda vardiya sistemi uygulanmaktadir\.?")
# A code that asks only for this card, and the whole certificates that name it.
_CODE_GUARD_CARD = re.compile(r"ozel guvenlik gorevlisi kimlik karti sahibi olmak\.?")
_GUARD_CARD = re.compile(
    r"(?:silahli |silahsiz )?ozel guvenlik (?:gorevlisi )?kimlik karti"
    r"(?: \((?:silahli|silahsiz)\))?"
)
INFORMATION = "information"
_NOT_LISTED = "bu kodun bölüm listesinde yok."
CHECK_NAME = "Diplomanızdaki program adının"
# The KPSS score ÖSYM places each table with.
_TABLE_TYPES = {
    EducationLevel.lise: "P94",
    EducationLevel.onlisans: "P93",
    EducationLevel.lisans: "P3",
}
UNREADABLE = "unreadable"  # a code whose meaning is not known: only the user can close it


def code_of(condition: Condition) -> str | None:
    """The qualification code a condition stands for."""
    found = _CODE_ID.fullmatch(condition.clause_id or "")
    return found[1] if found and condition.source == "structured" else None


def education_code(code: str) -> bool:
    return code[:1] in _CODE_LEVELS


def _code_condition(code: str, text: str | None, placement: bool = False) -> Condition:
    def made(kind: ConditionKind, *options: str) -> Condition:
        value = ConditionValue(options=list(options))
        return Condition(kind=kind, value=value, clause_id=f"k{code}", source="structured")

    folded = " ".join(fold(text or "").split())
    meaning = _CODE_PREFIX.sub("", folded)
    # No text, no entry in the code book, or a pointer whose target was not read.
    if meaning == folded or re.fullmatch(r"bakiniz:[^.]*", meaning):
        return made(K.qualification, UNREADABLE)
    if education_code(code):
        level = _CODE_LEVELS[code[0]].value
        if _CODE_ANY_PROGRAM.fullmatch(meaning):
            return made(K.qualification, "education", level, "any")
        listed = _CODE_PROGRAMS.fullmatch(meaning)
        names = re.split(r", ?| veya | veyahut | ya da ", listed["list"]) if listed else []
        if not placement:
            return made(K.qualification, "education", level, *names)
        # A placement table is compared by programme, and names it as written.
        written = {fold(n): n for n in programmes_in(text or "")}
        return made(K.qualification, "placement", level, *[written.get(n, n) for n in names])
    if found := _CODE_GENDER.fullmatch(meaning):
        return made(K.gender, "male" if found[1] == "erkek" else "female")
    if found := _CODE_LICENCE.fullmatch(meaning):
        return made(K.licence, upper(found[1]))
    if _CODE_INFORMATION.fullmatch(meaning):
        return made(K.qualification, INFORMATION)
    if _CODE_GUARD_CARD.fullmatch(meaning):
        return made(K.qualification, "guard_card")
    return made(K.qualification, "military" if "asker" in meaning else "other")


def _code_conditions(job: Job, position: Position) -> list[Condition]:
    texts = {c.id: c.text for c in position.clauses}
    codes = list(dict.fromkeys(position.codes))
    placement = job.source == SourceName.osym
    found = [_code_condition(code, texts.get(f"k{code}"), placement) for code in codes]
    if job.source != SourceName.osym:
        return found

    def extra(kind: ConditionKind, *options: str) -> None:
        value = ConditionValue(options=list(options))
        found.append(Condition(kind=kind, value=value, source="structured"))

    level = position.structured.education
    table = _TABLE_TYPES.get(level) if level else None
    extra(K.qualification, "kpss", *([table] if table else []))
    if not any(education_code(code) for code in codes):
        extra(K.qualification, "no_education_code")
    extra(K.public_rights)  # the general conditions of the guide
    return found


def _announced_faculty(job: Job) -> tuple[list[str], str] | None:
    """The one faculty list that limits the whole announcement, and its clause.

    None unless every sentence that asks for a faculty was read in full and names
    the same list, with no departments beside it and no blocks by position.
    """
    reads = _read_cached(tuple((c.id, c.text) for c in job.clauses), True)
    found: dict[frozenset[str], tuple[list[str], str]] = {}
    for read in reads:
        if BLOCK_HEADING.search(fold(read.clause.text)):
            return None
        if read.preferred:
            continue
        for sentence in sentences_of(read.clause.text):
            folded = _strip_marker(fold(sentence)).rstrip(" .,;:")
            conditions = _analyse_sentence(folded).conditions
            named = [c.value for c in conditions if c.kind == K.faculty]
            unnamed = _ANY_FACULTY.search(folded) and not _NOT_A_LIMIT.search(folded)
            if not named and (unnamed or _demands(K.faculty, sentence)):
                return None
            for value in named:
                if value.other_ways:
                    return None
                found[frozenset(value.options)] = (value.options, read.clause.id)
    return next(iter(found.values())) if len(found) == 1 else None


def extract(job: Job, position: Position) -> list[Condition]:
    """Conditions that may decide eligibility; anything doubtful is left out."""
    # A row without the job's own id was attached from Kamu İK.
    whole = job.source == SourceName.sbb
    attached = not position.id.startswith(f"{job.id}#")
    row = job.source == SourceName.kamu_ik or attached
    code_ids = {f"k{code}" for code in position.codes}
    found = list(
        _conditions(
            _Source(
                shared=tuple((c.id, c.text) for c in job.clauses),
                # An attached row is one of those the whole announcement text covers.
                shared_strict=whole or attached or len(job.positions) > 1,
                own=tuple((c.id, c.text) for c in position.clauses if c.id not in code_ids),
                own_strict=whole and not row,
                closes_at=job.closes_at,
                structured=position.structured.model_dump_json() if row else None,
                promote=whole and not attached,
                official=job.source != SourceName.kamu_ik and job.text_status == "ok",
            )
        )
    )
    if position.codes:
        found += _code_conditions(job, position)
    if (named := title_faculties(position.title)) and not any(
        x.kind == K.faculty and x.value.options == named for x in found
    ):
        found.append(_condition(K.faculty, options=named))
    # A listing row that is the announcement's one post takes its faculty limit,
    # which the rule for attached rows would otherwise leave unread.
    readable = any(x.kind == K.faculty and x.value.options != [UNCLEAR] for x in found)
    official = job.source != SourceName.kamu_ik and job.text_status == "ok"
    sole = attached and position.sole_post and official and not readable
    if sole and (limit := _announced_faculty(job)):
        options, clause_id = limit
        taken = _condition(K.faculty, options=options, borrowed=True, or_equivalent=True)
        found = [x for x in found if x.kind != K.faculty]
        found.append(taken.model_copy(update={"clause_id": clause_id}))
    # With no ad text (a Kamu İK listing) it is not known whether equivalents are accepted.
    unread = job.source == SourceName.kamu_ik or job.text_status != "ok"
    if any(x.kind == K.faculty for x in found) and (
        unread or any(_EQUIVALENT.search(fold(c.text)) for c in job.clauses + position.clauses)
    ):
        found = [
            x.model_copy(update={"value": x.value.model_copy(update={"or_equivalent": True})})
            if x.kind == K.faculty
            else x
            for x in found
        ]
    genders = title_genders(position.title)
    if len(genders) == 1 and not any(
        x.kind == K.gender and x.value.options == genders for x in found
    ):
        found.append(_condition(K.gender, options=genders))
    return found


# --- Checking ----------------------------------------------------------------

Result = tuple[Verdict, str]
_MET, _NOT_MET, _UNKNOWN = Verdict.met, Verdict.not_met, Verdict.unknown
_RANK = {_NOT_MET: 0, _UNKNOWN: 1, _MET: 2}

LEVEL_NAMES = {
    EducationLevel.okur_yazar: "okuryazar",
    EducationLevel.ilkokul: "ilkokul",
    EducationLevel.ortaokul: "ortaokul",
    EducationLevel.lise: "lise",
    EducationLevel.onlisans: "ön lisans",
    EducationLevel.lisans: "lisans",
    EducationLevel.yuksek_lisans: "yüksek lisans",
    EducationLevel.doktora: "doktora",
}
_ORDER = list(EducationLevel)
_DEGREE_TYPES = {
    EducationLevel.lise: "P94",
    EducationLevel.onlisans: "P93",
    EducationLevel.lisans: "P3",
}


_UNCLEAR_NAMES = {
    K.education: "öğrenim",
    K.kpss: "KPSS",
    K.age: "yaş",
    K.gender: "cinsiyet",
    K.military: "askerlik",
    K.faculty: "fakülte",
}


def _check_unclear(kind: ConditionKind, profile: Profile) -> Result:
    if kind == K.military and profile.gender == "female":
        return _MET, "Askerlik şartı erkek adaylar içindir."
    name = _UNCLEAR_NAMES[kind]
    return _UNKNOWN, f"İlanda {name} şartı olabilecek bir ifade var; sunucu bunu çözemedi."


def _capital(text: str) -> str:
    """Capitalise the first letter the Turkish way: "ilkokul" becomes "İlkokul"."""
    return ("İ" if text.startswith("i") else text[:1].upper()) + text[1:]


def _check_education(value: ConditionValue, own: Education, profile: Profile) -> Result:
    wanted = value.levels[0]
    name = LEVEL_NAMES[wanted]
    have, need = _ORDER.index(own.level), _ORDER.index(wanted)
    higher = any(_ORDER.index(e.level) > need for e in profile.educations)
    if value.mode == "at_least":
        if have >= need:
            return _MET, f"En az {name} isteniyor; diplomanız yeterli."
        return _NOT_MET, f"En az {name} isteniyor."
    if have == need:
        if value.mode == "exactly" and higher:
            return _NOT_MET, f"Yalnız {name} mezunları isteniyor; daha üst diplomanız var."
        return _MET, f"{_capital(name)} mezuniyeti isteniyor; diplomanız var."
    if have > need:
        if value.mode == "exactly":
            return _NOT_MET, f"Yalnız {name} mezunları isteniyor."
        return (
            _UNKNOWN,
            f"{_capital(name)} isteniyor; üst diploma sayılıyor mu belli değil.",
        )
    return _NOT_MET, f"{_capital(name)} mezuniyeti isteniyor."


def _check_excluded(value: ConditionValue, profile: Profile) -> Result:
    names = ", ".join(LEVEL_NAMES[x] for x in value.levels)
    if not profile.educations:
        return _UNKNOWN, "Öğrenim bilginiz kayıtlı değil."
    if any(e.level in value.levels for e in profile.educations):
        return _NOT_MET, f"Şu mezuniyetlerin bulunmaması isteniyor: {names}."
    lowest = min(_ORDER.index(x) for x in value.levels)
    if any(_ORDER.index(e.level) > lowest for e in profile.educations):
        return _UNKNOWN, f"{names} mezuniyeti istenmiyor; üst diplomanız için ilana bakın."
    return _MET, f"İstenmeyen mezuniyet ({names}) sizde yok."


def _check_department(value: ConditionValue, own: Education) -> Result:
    if own.department and fold(own.department) in value.options:
        return _MET, f"Bölümünüz ({own.department}) ilanda sayılıyor."
    return _UNKNOWN, "İlan belirli bölümler istiyor; bölümünüzün uyup uymadığı okunmalı."


def _check_kpss(
    value: ConditionValue, profile: Profile, now: datetime, own: Education | None
) -> Result:
    if value.not_mandatory:
        return _MET, "KPSS puanı zorunlu değil."
    types = [kpss_code(t) for t in value.options]
    if not profile.kpss:
        if not profile.kpss_none:
            return _UNKNOWN, "KPSS sonucunuz kayıtlı değil."
        if value.not_stated:
            return _UNKNOWN, "Bu kadroda KPSS şartı net değil; resmî ilandan kontrol edin."
        if own and _DEGREE_TYPES.get(own.level) in types:
            types = [_DEGREE_TYPES[own.level]]
        return _NOT_MET, _no_score("/".join(types))
    if not types:
        return _UNKNOWN, "İlan KPSS istiyor ama puan türünü belirtmiyor."
    if own and len(types) > 1 and set(types) <= set(_DEGREE_TYPES.values()):
        matching_type = _DEGREE_TYPES.get(own.level)
        if matching_type in types:
            types = [matching_type]
    label = "/".join(types)
    matching = [k for k in profile.kpss if kpss_code(k.type) in types]
    if not matching:
        return _NOT_MET, f"KPSS {label} puanı isteniyor."
    if value.exam_years:
        years = "/".join(str(y) for y in value.exam_years)
        undated = [k for k in matching if k.year is None]
        matching = [k for k in matching if k.year in value.exam_years]
        if not matching:
            if undated:
                return _UNKNOWN, f"İlan {years} KPSS istiyor; sonucunuzun yılı kayıtlı değil."
            return _NOT_MET, f"İlan {years} yılı KPSS {label} sonucunu istiyor."
    if value.minimum is not None:
        matching = [k for k in matching if k.score >= value.minimum]
        if not matching:
            return _NOT_MET, f"KPSS {label} en az {value.minimum:g} puan isteniyor."
    if not value.exam_years and all(k.year and now.year - k.year > 2 for k in matching):
        return _UNKNOWN, "KPSS sonucunuz eski ve ilan sınav yılını belirtmiyor."
    return _MET, f"KPSS {label} şartını sağlıyorsunuz."


def _no_score(label: str) -> str:
    needed = f"KPSS {label}".rstrip()
    return f"KPSS puanınız yok; bu kadro için {needed} puanı gerekiyor."


def _birthday(born: date, age: int) -> date:
    if born.year + age >= date.max.year:
        return date.max
    try:
        return born.replace(year=born.year + age)
    except ValueError:  # born on 29 February
        return date(born.year + age, 3, 1)


def _check_age(value: ConditionValue, profile: Profile, structured: bool) -> Result:
    born = profile.birth_date
    if born is None:
        return _UNKNOWN, "Doğum tarihiniz kayıtlı değil."
    if value.born_on_or_after:
        limit = f"{value.born_on_or_after:%d.%m.%Y}"
        if born >= value.born_on_or_after:
            return _MET, f"{limit} ve sonrası doğumlu olma şartını sağlıyorsunuz."
        return _NOT_MET, f"{limit} ve sonrasında doğmuş olmak gerekiyor."
    reference = value.reference_date
    if reference is None:
        return _UNKNOWN, "Yaşın hangi tarihe göre hesaplanacağı belli değil."
    results: list[Result] = []
    if value.maximum is not None:
        age = int(value.maximum)
        if structured:
            # "up to 35" and "under 35" cannot be told apart from the number alone.
            years = (
                reference.year
                - born.year
                - ((reference.month, reference.day) < (born.month, born.day))
            )
            verdict = _NOT_MET if years > age else _UNKNOWN if years == age else _MET
        else:
            day = _birthday(born, age)
            if day == reference:
                verdict = _MET if value.boundary_inclusive else _UNKNOWN
            else:
                verdict = _NOT_MET if day < reference else _MET
        results.append((verdict, f"Üst yaş sınırı {age} ({reference:%d.%m.%Y} itibarıyla)."))
    if value.minimum is not None:
        age = int(value.minimum)
        day = _birthday(born, age)
        verdict = _MET if day < reference else _UNKNOWN if day == reference else _NOT_MET
        results.append((verdict, f"En az {age} yaşında olmak gerekiyor."))
    return min(results, key=lambda result: _RANK[result[0]])


FACULTY_APART = "ilanda sayılmıyor; denkliğiniz varsa kuruma sorun."


def _check_faculty(value: ConditionValue, own: Education | None) -> Result:
    degree = own is not None and _ORDER.index(own.level) >= _ORDER.index(EducationLevel.lisans)
    if own is not None and not degree:
        return _UNKNOWN if value.borrowed else _NOT_MET, "İlan fakülte mezunu (lisans) istiyor."
    if own is None or own.faculty is None:
        return _UNKNOWN, (
            "İlan fakülte şartı koyuyor; fakülteniz kayıtlı değil. Sonucu bu tek cevap belirler."
        )
    mine = f"{own.faculty} Fakültesi"
    if faculty.key(own.faculty) in {faculty.key(x) for x in value.options}:
        return _MET, f"Fakülteniz ({mine}) ilanda sayılıyor."
    if value.other_ways:
        return _UNKNOWN, (
            f"Fakülteniz ({mine}) sayılmıyor; ilan bölüm de sayıyor, bölümünüz okunmalı."
        )
    if value.or_equivalent:
        return _UNKNOWN, f"Fakülteniz ({mine}) {FACULTY_APART}"
    wanted = ", ".join(value.options)
    return _NOT_MET, f"İlanda sayılan fakülteler: {wanted}. Sizinki: {mine}."


def _check_military(value: ConditionValue, profile: Profile, structured: bool) -> Result:
    status = profile.military_status
    if profile.gender == "female":
        return _MET, "Askerlik şartı erkek adaylar içindir."
    if structured:
        return _UNKNOWN, "Askerlikle ilgili bir şart var."
    if status in value.options:
        return _MET, "Askerlik durumunuz şartı sağlıyor."
    if profile.gender is None or status is None:
        return _UNKNOWN, "Cinsiyet veya askerlik durumunuz kayıtlı değil."
    if UNCLEAR_POSTPONEMENT in value.options:
        # "No military tie" may also admit those not yet called up.
        return _UNKNOWN, "Tecilli veya çağı gelmemiş adayların durumu belli değil."
    return _NOT_MET, "Askerlik durumunuz ilandaki şartı sağlamıyor."


# The old E (bus) is today's D, which DE includes.
_SAME_LICENCE = {"E": frozenset({"D", "DE"})}
# Old and new letters that may or may not stand for each other.
_UNSURE_LICENCE = {"D": frozenset({"CE", "E"}), "E": frozenset({"CE"})}


def licence_covers(held: str, wanted: str) -> bool:
    return held == wanted or held in _SAME_LICENCE.get(wanted, ())


def _check_licence(value: ConditionValue, profile: Profile) -> Result:
    held = set(profile.driving_licences)
    wanted = set(value.options)
    label = " veya ".join(value.options)
    if not held:
        return _UNKNOWN, "Ehliyet bilginiz kayıtlı değil."
    if "*" in wanted or any(licence_covers(h, w) for h in held for w in wanted):
        return _MET, "İstenen sürücü belgesine sahipsiniz."
    # A higher class may cover a lower one; that is not decided here.
    higher = {"B": "BCD", "BE": "CD", "C": "C", "C1": "C", "D": "D", "D1": "D", "A2": "A"}
    if any(
        h in _UNSURE_LICENCE.get(w, ()) or h[:1] in higher.get(w, w[:1])
        for w in wanted
        for h in held
    ):
        return _UNKNOWN, f"{label} sınıfı isteniyor; belgenizin yerine geçip geçmediği belli değil."
    return _NOT_MET, f"{label} sınıfı sürücü belgesi isteniyor."


def _check_language(value: ConditionValue, profile: Profile) -> Result:
    for language in profile.languages:
        exam = fold(language.exam or "")
        if (
            value.minimum is not None
            and language.score is not None
            and language.score >= value.minimum
            and exam in {fold(x) for x in value.options}
        ):
            return _MET, "Yabancı dil puanınız yeterli."
    return _UNKNOWN, "Yabancı dil şartı var; belgeniz ve eşdeğerliği kontrol edilmeli."


def _check_ales(value: ConditionValue, profile: Profile, now: datetime) -> Result:
    scores = [
        a
        for a in profile.ales
        if not value.options or (a.type and fold(a.type).replace(" ", "_") in value.options)
    ]
    if not scores:
        return _UNKNOWN, "İstenen ALES sonucunuz kayıtlı değil."
    if value.minimum is None:
        return _UNKNOWN, "ALES şartı var."
    passing = [a for a in scores if a.score >= value.minimum]
    if not passing:
        return _NOT_MET, f"ALES en az {value.minimum:g} puan isteniyor."
    if all(a.year and now.year - a.year > 4 for a in passing):
        return _UNKNOWN, "ALES sonucunuzun geçerlilik süresi dolmuş olabilir."
    return _MET, "ALES puanınız yeterli."


def _check_experience(value: ConditionValue, profile: Profile) -> Result:
    wanted = value.options[0] if value.options else None
    years = sum(e.years for e in profile.experience if wanted and fold(e.field) == wanted)
    if wanted and value.minimum is not None and years >= value.minimum:
        return _MET, "Kayıtlı deneyiminiz yeterli."
    return _UNKNOWN, "Deneyim şartı var; belgeleriniz kontrol edilmeli."


def _check_quota(value: ConditionValue, profile: Profile) -> Result:
    if value.options == ["engelli"]:
        own, label = profile.disability, "Engelli"
    else:
        own, label = profile.former_convict, "Eski hükümlü"
    if own is None:
        return _UNKNOWN, f"{label} kontenjanı; durumunuz kayıtlı değil."
    if own:
        return _MET, f"{label} kontenjanı şartını sağlıyorsunuz."
    return _NOT_MET, f"Kadro yalnız {label.lower()} adaylar içindir."


def _check_code_fact(
    condition: Condition, profile: Profile, now: datetime, diplomas: list[Education | None]
) -> Result:
    """A code with no equivalent requirement: a diploma, the table's score, or open."""
    tag, *rest = condition.value.options
    if tag == "kpss":
        if not rest:
            return _UNKNOWN, "Bu kadro KPSS puanıyla yerleştirme; puan türü okunamadı."
        if profile.kpss_none and not profile.kpss:
            return _NOT_MET, _no_score(rest[0])
        verdict, reason = _check_kpss(ConditionValue(options=rest), profile, now, None)
        if verdict == _MET:
            return _MET, reason
        return (
            _UNKNOWN,
            f"Bu tabloya KPSS {rest[0]} puanıyla tercih yapılır; puanınızı kontrol edin.",
        )
    if tag == "no_education_code":
        return _UNKNOWN, "Satırda öğrenim kodu yok; öğrenim şartını resmî kılavuzdan kontrol edin."
    code = (condition.clause_id or "k")[1:]
    open_reason = f"Nitelik kodu {code} şartını sağladığınız doğrulanmadı."
    if tag == INFORMATION:
        return _MET, f"Bilgi: nitelik kodu {code}, bu kadroda vardiya sistemi uygulanıyor."
    if tag == "guard_card":
        held = (" ".join(fold(c).split()).rstrip(".") for c in profile.certificates)
        if any(_GUARD_CARD.fullmatch(c) for c in held):
            return _MET, f"Nitelik kodu {code}: belgelerinizde özel güvenlik kimlik kartı var."
    if tag == "military" and profile.gender == "female":
        return _MET, "Askerlik şartı erkek adaylar içindir."
    if tag not in ("education", "placement"):
        return _UNKNOWN, open_reason
    level, *programs = rest
    need = _ORDER.index(EducationLevel(level))
    own = [e for e in diplomas if e is not None]
    if own and all(_ORDER.index(e.level) < need for e in own):
        name = LEVEL_NAMES[EducationLevel(level)]
        return _NOT_MET, f"Nitelik kodu {code} {name} mezuniyeti istiyor."
    # A higher diploma does not say which programme of this level was finished.
    for e in own:
        above = EducationLevel(level) == EducationLevel.lisans and _ORDER.index(e.level) > need
        if programs == ["any"] and (e.level.value == level or above):
            return _MET, f"Nitelik kodu {code} için öğreniminiz yeterli."
        if e.level.value != level or not e.department:
            continue
        counted = f"Nitelik kodu {code} bölümünüzü ({e.department}) sayıyor."
        if fold(e.department) in map(fold, programs):
            return _MET, counted
        key = programme_key(e.department)
        if tag == "placement" and (near := [p for p in programs if programme_key(p) == key]):
            # "… Teknikleri" is how diplomas are written; prefer it over a bare spelling.
            name = max(near, key=len)
            return _MET, f"{counted} {CHECK_NAME} “{name}” olduğunu kontrol edin."
    # Names are written differently, so a missing one leaves the code open.
    named = [e.department for e in own if e.level.value == level and e.department]
    if named and programs and programs != ["any"]:
        return _UNKNOWN, f"Bölümünüz ({', '.join(named)}) {_NOT_LISTED}"
    return _UNKNOWN, open_reason


def department_unlisted(checks: list[Check]) -> bool:
    """Is the row's education open only because no code of it lists the department?"""
    group = [c for c in checks if (code := code_of(c.condition)) and education_code(code)]
    return bool(group) and all(c.verdict == _UNKNOWN and _NOT_LISTED in c.reason for c in group)


def _one_education_code_is_enough(checks: list[Check]) -> list[Check]:
    group = [c for c in checks if (code := code_of(c.condition)) and education_code(code)]
    met = next((c for c in group if c.verdict == _MET), None)
    if met is not None:
        reason = f"Öğrenim kodlarından biri yeterli; {code_of(met.condition)} ile sağlanıyor."
        changed = {id(c): (_MET, reason) for c in group if c is not met}
    elif any(c.verdict == _UNKNOWN for c in group):
        changed = {
            id(c): (_UNKNOWN, f"{c.reason} Satırdaki başka bir öğrenim kodu yeterli olabilir.")
            for c in group
            if c.verdict == _NOT_MET
        }
    else:
        return checks
    return [
        Check(condition=c.condition, verdict=changed[id(c)][0], reason=changed[id(c)][1])
        if id(c) in changed
        else c
        for c in checks
    ]


def _check_one(
    condition: Condition, profile: Profile, now: datetime, own: Education | None
) -> Result:
    value = condition.value
    if value.options == [UNCLEAR]:
        return _check_unclear(condition.kind, profile)
    structured = condition.source == "structured"
    match condition.kind:
        case K.education:
            if own is None:
                return _UNKNOWN, "Öğrenim bilginiz kayıtlı değil."
            return _check_education(value, own, profile)
        case K.education_excluded:
            return _check_excluded(value, profile)
        case K.department:
            if own is None:
                return _UNKNOWN, "Öğrenim bilginiz kayıtlı değil."
            return _check_department(value, own)
        case K.kpss:
            return _check_kpss(value, profile, now, own)
        case K.faculty:
            return _check_faculty(value, own)
        case K.age:
            return _check_age(value, profile, structured)
        case K.gender:
            if profile.gender is None:
                return _UNKNOWN, "Cinsiyet bilginiz kayıtlı değil."
            if profile.gender in value.options:
                return _MET, "Cinsiyet şartını sağlıyorsunuz."
            label = "erkek" if value.options == ["male"] else "kadın"
            return _NOT_MET, f"Yalnız {label} adaylar alınacak."
        case K.military:
            return _check_military(value, profile, structured)
        case K.licence:
            return _check_licence(value, profile)
        case K.residence:
            home = profile.residence_province
            if home is None:
                return _UNKNOWN, "İkamet iliniz kayıtlı değil."
            if fold(home) in {fold(x) for x in value.options}:
                return _MET, f"İkamet şartını sağlıyorsunuz ({home})."
            return _NOT_MET, f"İkamet şartı: {', '.join(value.options)}."
        case K.ales:
            return _check_ales(value, profile, now)
        case K.experience:
            return _check_experience(value, profile)
        case K.language:
            return _check_language(value, profile)
        case K.quota_type:
            return _check_quota(value, profile)
        case _:
            if profile.general_conditions_confirmed_on:
                return _MET, "Genel şartları sağladığınızı onayladınız."
            return _UNKNOWN, "Genel şartları sağladığınız henüz onaylanmadı."


# Each diploma is one alternative, judged together with its department and KPSS type.
_PER_DIPLOMA = frozenset({K.education, K.department, K.kpss, K.faculty})


def check(
    conditions: list[Condition],
    profile: Profile,
    now: datetime,
    education_indexes: list[int] | None = None,
) -> list[Check]:
    """``education_indexes`` picks the diplomas to apply with (``None``: all of them).

    Conditions that exclude other graduates still see every diploma.
    """
    today = now.astimezone(ISTANBUL)
    per_diploma = [i for i, c in enumerate(conditions) if c.kind in _PER_DIPLOMA]
    chosen = [
        e
        for n, e in enumerate(profile.educations)
        if education_indexes is None or n in education_indexes
    ]
    diplomas: list[Education | None] = [*chosen] or [None]

    def judged(own: Education | None) -> dict[int, Result]:
        return {i: _check_one(conditions[i], profile, today, own) for i in per_diploma}

    def strength(results: dict[int, Result]) -> tuple[int, int]:
        ranks = [_RANK[verdict] for verdict, _ in results.values()]
        return (min(ranks, default=2), sum(ranks))

    best = max((judged(own) for own in diplomas), key=strength)
    # A sentence nobody could read, or one that lets them in, keeps "no score" open.
    doubtful = any(
        c.kind == K.kpss and (c.value.options == [UNCLEAR] or c.value.not_mandatory)
        for c in conditions
    )
    checks = []
    for i, condition in enumerate(conditions):
        code = code_of(condition)
        if code and code in profile.codes_not_met:
            verdict, reason = _NOT_MET, f"Nitelik kodu {code} için karşılamadığınızı belirttiniz."
        elif code and code in profile.codes:
            verdict, reason = _MET, f"Nitelik kodu {code} için karşıladığınızı belirttiniz."
        elif condition.kind == K.qualification:
            verdict, reason = _check_code_fact(condition, profile, today, diplomas)
        else:
            verdict, reason = best[i] if i in best else _check_one(condition, profile, today, None)
        if condition.kind == K.kpss and verdict == _NOT_MET and doubtful and not profile.kpss:
            verdict, reason = (
                _UNKNOWN,
                "İlandaki KPSS ifadeleri net değil; resmî ilandan kontrol edin.",
            )
        if condition.source == "structured" and not code and verdict == _NOT_MET:
            reason += " Bu bilgi Kamu İK kaydından geliyor; resmî ilandan kontrol edin."
        checks.append(Check(condition=condition, verdict=verdict, reason=reason))
    return _one_education_code_is_enough(checks)
