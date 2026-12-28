"""What an announcement's title says it does to other announcements.

The one rule for cancellations, on top of the adapters' ``is_cancellation``.
"""

import re
from typing import Literal

from .sources.kariyer_kapisi import is_cancellation
from .text import fold

NoticeKind = Literal["cancel", "extension", "partial"]

# A new opening of posts that were cancelled earlier is an ordinary job.
_REOPENS = re.compile(r"\biptal edilen\b.*\b(?:yeniden|tekrar)\b")


def _reopens(folded: str) -> bool:
    # A second "iptal" cancels the new opening itself.
    return folded.count("iptal") == 1 and _REOPENS.search(folded) is not None


def notice_kind(title: str) -> NoticeKind | None:
    """``partial`` is a partial cancellation or a correction: the job stays open."""
    folded = fold(title)
    if "iptal" in folded:
        if _reopens(folded):
            return None
        return "cancel" if is_cancellation(title) else "partial"
    return "extension" if "sure uzat" in folded else None


# Corrections and results speak of an announcement; none of them offers a post.
_ABOUT_AN_AD = re.compile(
    r"\bduzeltme (?:ilani|duyurusu|metni)\b|\bzeyilname"
    r"|\bsonuc(?:u|lari)? (?:ilani|duyurusu|aciklan|hakkinda)|\bsinav sonuc"
)
# An institution sending its own staff abroad: nobody outside can apply.
_OWN_STAFF = re.compile(r"\byurt disina gonderilecek\b.*\bpersonel")


def about_an_ad(title: str) -> bool:
    """A correction, result or own-staff notice."""
    folded = fold(title)
    return _ABOUT_AN_AD.search(folded) is not None or _OWN_STAFF.search(folded) is not None


def keeps_open(title: str) -> bool:
    """The title mentions a cancellation but the announcement is not cancelled."""
    return "iptal" in fold(title) and notice_kind(title) != "cancel"
