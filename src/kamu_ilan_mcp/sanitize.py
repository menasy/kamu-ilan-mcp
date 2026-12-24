"""Making text that came from a source safe to put in a tool result.

A result is read by the connected AI and often rendered as markdown, so source
text must not add lines of its own, load an image, hide characters or pretend to
end the quoted announcement.
"""

import html
import re
import unicodedata
from urllib.parse import urlsplit

_HOSTS = frozenset(
    {
        "kariyerkapisi.gov.tr",
        "www.kariyerkapisi.gov.tr",
        "kamuilan.sbb.gov.tr",
        "kamuik.com",
        "www.kamuik.com",
    }
)
_OSYM_SUBDOMAIN = re.compile(r"(?:[a-z0-9-]+\.)+osym\.gov\.tr")
# No brackets, quotes or spaces: the link cannot turn into markdown around it.
_URL = re.compile(r"[A-Za-z0-9\-._~:/?#@!$&'+,;=%]{1,300}")
_HOST = re.compile(r"(?=.{4,100}$)(?:[a-z0-9-]+\.)+[a-z]{2,}")
_ID = re.compile(r"[A-Za-z0-9_:#.\-]{1,200}")

# Invisible characters that Unicode does not file under "control" or "format".
_HIDDEN = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\uffa0"
    "\ufe00-\ufe0f\U000e0000-\U000e0fff]"
)
_OPENING = re.compile(r"(?:[<＜﹤‹〈⟨《«≪]\s*){2,}|⋘")
_CLOSING = re.compile(r"(?:[>＞﹥›〉⟩》»≫]\s*){2,}|⋙")
_INVISIBLE = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
# Only entities closed by ";": "&copy=2" in an address is not one.
_ENTITY = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
_END_WORDS = re.compile(r"([İIiı]LAN)\s+(METN[İIiı])\s+(SONU)", re.IGNORECASE)


def clean(text: str) -> str:
    """No control, formatting or invisible characters; new lines stay."""
    text = _HIDDEN.sub("", text.replace("\r\n", "\n"))
    return "".join(c for c in text if c == "\n" or unicodedata.category(c) not in _INVISIBLE)


def undelimited(text: str) -> str:
    """``clean`` text that cannot open or close the quoted block; new lines stay."""
    text = clean(text.replace("\u2028", "\n").replace("\u2029", "\n"))
    text = _OPENING.sub("«", text)
    text = _CLOSING.sub("»", text)
    return _END_WORDS.sub(r"\1-\2-\3", text)


def unmarked(text: str) -> str:
    """Also unable to become an image, a link or a tag; new lines stay.

    HTML entities are decoded here, once, before anything is made harmless.
    """
    text = undelimited(_ENTITY.sub(lambda found: html.unescape(found[0]), text))
    for found, safe in (("[", "("), ("]", ")"), ("<", "‹"), (">", "›"), ("＜", "‹"), ("＞", "›")):
        text = text.replace(found, safe)
    return text.replace("://", ": //").replace("www.", "www .")


def short(text: str, limit: int = 100) -> str:
    """One safe line, shortened."""
    spaced = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    line = " ".join(unmarked(" ".join(spaced.split())).split())
    if len(line) <= limit:
        return line
    cut = line[: limit - 1]
    # Do not stop inside a word, unless that would drop half of the line.
    if line[limit - 1] != " " and (space := cut.rfind(" ")) >= limit // 2:
        cut = cut[:space]
    return cut.rstrip() + "…"


def safe_link(url: str) -> str:
    """The address if it is https on one of the sources; otherwise no link."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        plain = parts.port is None and "@" not in parts.netloc
    except ValueError:
        return "(bağlantı gösterilmedi)"
    ours = host in _HOSTS or host == "osym.gov.tr" or bool(_OSYM_SUBDOMAIN.fullmatch(host))
    if parts.scheme == "https" and ours and plain and _URL.fullmatch(url):
        return url
    if _HOST.fullmatch(host):
        return f"{host} (bağlantı gösterilmedi)"
    return "(bağlantı gösterilmedi)"


def safe_id(ident: str) -> bool:
    """Ids come from sources and are printed as they are, so only plain ones pass."""
    return _ID.fullmatch(ident) is not None
