"""Faculty names: the one place that says which spellings mean which faculty.

Names that are only alike stay apart ("İşletme" is not "İktisadi ve İdari Bilimler"):
nothing here compares by similarity.
"""

import re

from .text import fold

# name -> the other ways it is written, folded
_ALIASES: dict[str, tuple[str, ...]] = {
    "İktisadi ve İdari Bilimler": ("iibf", "iktisadi idari bilimler", "iktisadi idari",
                                   "iktisadi ve idari"),
    "Siyasal Bilgiler": ("sbf", "siyasal"),
    "İktisat": (),
    "İşletme": (),
    "İşletme ve Yönetim Bilimleri": (),
    "Yönetim Bilimleri": (),
    "Ekonomi ve İdari Bilimler": (),
    "Hukuk": (),
    "Uygulamalı Bilimler": (),
    "Mühendislik": (),
    "Mühendislik ve Mimarlık": (),
    "Mimarlık": (),
    "Teknoloji": (),
    "Bilgisayar ve Bilişim Bilimleri": (),
    "Fen Edebiyat": ("fen ve edebiyat", "fen-edebiyat"),
    "Fen": (),
    "Edebiyat": (),
    "Eğitim": (),
    "Eğitim Bilimleri": (),
    "İletişim": (),
    "İlahiyat": (),
    "Tıp": (),
    "Diş Hekimliği": (),
    "Eczacılık": (),
    "Veteriner": (),
    "Sağlık Bilimleri": (),
    "Ziraat": (),
    "Orman": (),
    "Su Ürünleri": (),
    "Güzel Sanatlar": (),
    "Turizm": (),
    "Spor Bilimleri": (),
    "Denizcilik": (),
    "Havacılık ve Uzay Bilimleri": (),
}  # fmt: skip
_NAMES = {written: name for name, aliases in _ALIASES.items() for written in (fold(name), *aliases)}
# The folded spellings that can stand in an announcement's list, longest first.
WRITTEN = tuple(sorted(_NAMES, key=len, reverse=True))
_SUFFIX = re.compile(r"\s*\bfak(?:ulte(?:si|leri)?)?\b\s*$")
# Words that name no faculty on their own.
_GENERIC = frozenset({"bilimler", "bilimleri", "uygulamali", "ve", "fakulte", "fakultesi"})


def name_of(written: str) -> str:
    """The name of a spelling in ``WRITTEN``."""
    return _NAMES[written]


def key(name: str) -> str:
    """The folded name two spellings of one faculty share."""
    folded = " ".join(fold(name).replace("-", " ").split())
    return fold(_NAMES.get(folded, folded)).replace("-", " ")


def normalise(written: str) -> str | None:
    """The faculty's name, or ``None`` when it is not clear which one is meant."""
    text = " ".join(written.split())
    folded = fold(text).replace("-", " ")
    if re.fullmatch(r"(?:[a-z] ?\. ?)+f?\.?", folded):  # "i.i.b.f."
        folded = re.sub(r"[ .]", "", folded)
    plain = " ".join(_SUFFIX.sub("", folded.rstrip(" .")).split()).rstrip(" .")
    if name := _NAMES.get(plain):
        return name
    # A faculty the list does not hold, written out as one.
    words = plain.split()
    spelled = re.search(r"fakultesi\s*$", folded)
    if spelled and words and len(plain) >= 5 and set(words) - _GENERIC and plain.isascii():
        return re.sub(r"(?i)\s*fak[üu]ltesi\s*$", "", text)
    return None
