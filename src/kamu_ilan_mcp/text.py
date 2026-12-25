"""Turkish folding, BBCode removal, clause splitting and date ranges."""

import hashlib
import re
import unicodedata
from datetime import date
from functools import lru_cache

from .models import Clause

_DOTTED = str.maketrans({"İ": "i", "I": "i", "ı": "i"})


class _DropCombining(dict[int, int | None]):
    """A translation table that learns each character once."""

    def __missing__(self, code: int) -> int | None:
        value = self[code] = None if unicodedata.combining(chr(code)) else code
        return value


_DROP_COMBINING = _DropCombining()


@lru_cache(maxsize=65536)
def fold(s: str) -> str:
    """Lowercase without diacritics and with single spaces, for matching only."""
    composed = unicodedata.normalize("NFC", s).translate(_DOTTED).casefold()
    plain = unicodedata.normalize("NFKD", composed).translate(_DROP_COMBINING)
    return " ".join(plain.split())


_BULLET_TAG = re.compile(r"\[(?:\*|li)\]", re.IGNORECASE)
_BBCODE = re.compile(
    r"\[/?(?:b|i|u|s|url|color|size|font|justify|center|left|right|indent|quote|code|img"
    r"|list|ul|ol|li|table|tbody|tr|td|th|sub|sup|h[1-6])(?:=[^\[\]\n]*)?\]",
    re.IGNORECASE,
)


def strip_bbcode(s: str) -> str:
    text = s.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return _BBCODE.sub("", _BULLET_TAG.sub("\n• ", text))


# A dash is a bullet before a space or a capital ("-En az ..."), not in "-15-".
_BULLET = re.compile(r"^(?:[•·●▪■◦❖➢►✓✔*\uf0b7\uf0a7\uf0d8]|[-–—](?=\s|[A-ZÇĞİÖŞÜ]))")
_PARENTHESISED = re.compile(r"^\((?:\d{1,2}|[a-zçğıöşü])\)")
_NUMBER = re.compile(
    r"^\d{1,3}\s?(?P<mark>[.)\-–])(?!\s?\d{1,2}[.\-/]\d)(?P<rest>\s*\D.*|\s+\d.*)$"
)
_LETTER = re.compile(r"^(?:[a-zA-ZçğıöşüÇĞİÖŞÜ]\)|[a-zA-ZçğıöşüÇĞİÖŞÜ][.\-]\s)")
_ROMAN = re.compile(r"^(?:X{0,2})(?:IX|IV|V?I{1,3}|V|X)[.)\-]\s")
_SENTENCE_END = (".", ":", ";", "!", "?")


def _starts_marker(line: str, previous: str) -> bool:
    if any(p.match(line) for p in (_BULLET, _PARENTHESISED, _LETTER, _ROMAN)):
        return True
    number = _NUMBER.match(line)
    if not number:
        return False
    # "657 sayılı Kanunun / 48. maddesi": an ordinal that wrapped onto its own line.
    wrapped_ordinal = (
        number["mark"] == "."
        and number["rest"].lstrip()[:1].islower()
        and not previous.endswith(_SENTENCE_END)
    )
    return not wrapped_ordinal


def _is_heading(line: str) -> bool:
    letters = [ch for ch in line if ch.isalpha()]
    return (
        len(line) <= 80
        and len(letters) >= 8
        and len(line.split()) >= 2
        and not line.endswith(",")
        and all(ch.isupper() for ch in letters)
    )


def split_clauses(s: str, prefix: str = "c") -> list[Clause]:
    """Split announcement text into numbered conditions in document order.

    A clause starts at a number, letter or bullet marker, at an all-capitals
    heading (which is a clause of its own) and after a blank line that does not
    fall inside a sentence. Other line breaks join the previous clause.
    """
    blocks: list[list[str]] = []
    blank = False
    heading = False
    for raw in strip_bbcode(s).split("\n"):
        line = " ".join(raw.split())
        if not line:
            blank = True
            continue
        previous = blocks[-1][-1] if blocks else ""
        line_is_heading = _is_heading(line)
        new = (
            not blocks
            or line_is_heading
            or heading
            or _starts_marker(line, previous)
            or (blank and (previous.endswith(_SENTENCE_END) or not line[0].islower()))
        )
        if new:
            blocks.append([line])
        else:
            blocks[-1].append(line)
        blank = False
        heading = line_is_heading
    return [Clause(id=f"{prefix}{n}", text=" ".join(block)) for n, block in enumerate(blocks, 1)]


def text_version(clauses: list[Clause]) -> str:
    """Short fingerprint of clause wording; AI reviews are bound to it."""
    return _version(tuple(clause.text for clause in clauses))


# Searching versions every position's clauses again on each call.
@lru_cache(maxsize=16384)
def _version(texts: tuple[str, ...]) -> str:
    joined = "\n".join(fold(text) for text in texts)
    return hashlib.sha256(joined.encode()).hexdigest()[:12]


_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "ocak",
            "subat",
            "mart",
            "nisan",
            "mayis",
            "haziran",
            "temmuz",
            "agustos",
            "eylul",
            "ekim",
            "kasim",
            "aralik",
        ),
        1,
    )
}
_MONTH = "|".join(_MONTHS)
_DAY_RANGE = re.compile(rf"(?<!\d)(\d{{1,2}}) ({_MONTH}) ?[-–—] ?(\d{{1,2}}) ({_MONTH})\b")


def _day(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_day_range(s: str, published: date) -> tuple[date, date] | None:
    """Read "24 Aralık - 7 Ocak"; the start year is the one nearest ``published``."""
    found = _DAY_RANGE.findall(fold(s))
    if not found:
        return None
    first_day, first_month, last_day, last_month = found[-1]
    starts = [
        start
        for year in (published.year - 1, published.year, published.year + 1)
        if (start := _day(year, _MONTHS[first_month], int(first_day)))
    ]
    if not starts:
        return None
    start = min(starts, key=lambda value: abs((value - published).days))
    end = _day(start.year, _MONTHS[last_month], int(last_day))
    if end is not None and end < start:
        end = _day(start.year + 1, _MONTHS[last_month], int(last_day))
    return None if end is None else (start, end)


# Lists write one programme with and without these; the family before them is the same.
_SAME_PROGRAMME = re.compile(
    r" (?:teknikerligi|teknikleri|teknolojisi|teknolojileri|programi|bolumu)$"
)
_PROGRAMMES = re.compile(r"(.*?) (?:[öo]n ?lisans|lisans) program", re.IGNORECASE)


def programme_key(name: str) -> str:
    """The one comparison of programme names: equal keys are one programme."""
    found = fold(name).replace("laboratuar", "laboratuvar")
    while (shorter := _SAME_PROGRAMME.sub("", found)) != found:
        found = shorter
    return found


def programmes_in(text: str) -> list[str]:
    """The programmes a code's text names, as written."""
    found = _PROGRAMMES.match(re.sub(r"^Nitelik kodu \d+: ", "", text))
    if not found or fold(found[1]).startswith("herhangi"):
        return []
    return re.split(r", ?| veya | veyahut | ya da ", found[1])


_GENDER_WORD = r"(?:erkek|kadin|bayan|bay)"
_QUALIFIER = r"(?:silahli|silahsiz|aday(?:lar)?|[^a-z()])"
# "(Erkek)", "(ERKEK- SİLAHLI)", "... - Kadın": the title says who the post is for.
# A dash counts only at an end, so "- Kadın Doğum" and "- Kadın ve Aile" do not.
_GENDER_IN_TITLE = re.compile(
    rf"\((?:{_QUALIFIER})*{_GENDER_WORD}(?:{_QUALIFIER}|{_GENDER_WORD})*\)"
    rf"|[-–]\s*{_GENDER_WORD}(?=\s*(?:$|[()]|vefa\b))"
)


def title_genders(title: str) -> list[str]:
    """ "male" and "female" as a post's title names them; both when it names both."""
    found = _GENDER_IN_TITLE.finditer(fold(title))
    words = {w for m in found for w in re.findall(rf"\b{_GENDER_WORD}\b", m[0])}
    return sorted({"male" if w in ("erkek", "bay") else "female" for w in words})
