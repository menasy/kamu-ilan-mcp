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


def keeps_open(title: str) -> bool:
    """The title mentions a cancellation but the announcement is not cancelled."""
    return "iptal" in fold(title) and notice_kind(title) != "cancel"
