"""Province, district, nationwide and unknown place parsing."""

import json
import re
from functools import cache
from importlib.resources import files

from .models import PlaceSet
from .text import fold

_ALIASES = {
    "afyon": "Afyonkarahisar",
    "antep": "Gaziantep",
    "icel": "Mersin",
    "maras": "Kahramanmaraş",
    "urfa": "Şanlıurfa",
}
_NATIONWIDE = re.compile(r"\b(turkiye geneli|tum turkiye|yurt geneli|tum iller|81 il)")


@cache
def provinces() -> tuple[str, ...]:
    data = files("kamu_ilan_mcp").joinpath("data/provinces.json").read_text(encoding="utf-8")
    return tuple(json.loads(data))


@cache
def _by_fold() -> dict[str, str]:
    return {fold(name): name for name in provinces()} | _ALIASES


@cache
def _province_pattern() -> re.Pattern[str]:
    names = "|".join(sorted(_by_fold(), key=len, reverse=True))
    return re.compile(rf"\b({names})\b")


def _title(name: str) -> str:
    """Turkish title case: "PENDİK" -> "Pendik", "IĞDIR" -> "Iğdır"."""
    words = []
    for word in name.split():
        lower = word[1:].replace("I", "ı").replace("İ", "i").lower()
        words.append(word[0].replace("i", "İ").upper() + lower)
    return " ".join(words)


def parse_places(s: str) -> PlaceSet:
    """Read a place such as "ANKARA / ÇANKAYA", "İstanbul" or "TÜRKİYE GENELİ"."""
    found: set[str] = set()
    districts: set[str] = set()
    for part in re.split(r"[,;\n]", s):
        found.update(_by_fold()[name] for name in _province_pattern().findall(fold(part)))
        left, slash, right = part.partition("/")
        district = " ".join(right.split())
        if slash and fold(left) in _by_fold() and district and fold(district) not in _by_fold():
            districts.add(_title(district))
    nationwide = bool(_NATIONWIDE.search(fold(s)))
    return PlaceSet(
        provinces=found,
        districts=districts,
        nationwide=nationwide,
        unknown=not found and not nationwide,
    )
