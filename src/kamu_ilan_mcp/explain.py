"""What ÖSYM qualification codes mean and whether the profile meets them.

The verdicts are the same the search gives: a code is turned into the condition a
placement row would carry, and checked against the profile. A meaning always
belongs to one round's code book; without it nothing is guessed.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import datetime

from .conditions import CHECK_NAME, check, code_of, education_code, extract
from .eligibility import with_codes
from .models import (
    Check,
    CodeBook,
    CodeFit,
    Job,
    Position,
    Profile,
    SourceName,
    Verdict,
)
from .sanitize import short

_PREFIX = re.compile(r"^Nitelik kodu \d{4}: ")
_FILLER = frozenset({"kod", "kodu", "kodlar", "kodları", "nitelik", "ve", "veya", "ile", "no"})
_SHOWN = 6  # codes named in one line; the rest are counted
_ONE_IS_ENOUGH = "Öğrenim kodlarından biri yeterli"  # how the check words it
_NOT_LISTED = "bu kodun bölüm listesinde yok."


def read_codes(values: Iterable[str], digits: int = 4) -> tuple[list[str], list[str]]:
    """The codes in free text ("kod 6506, 7257") and what could not be read."""
    codes: dict[str, None] = {}
    bad: dict[str, None] = {}
    for value in values:
        found = False
        for token in re.split(r"[\s,;/+&]+", value):
            token = token.strip(".:()[]-'\"“”")
            if re.fullmatch(rf"\d{{{digits}}}", token):
                codes[token] = None
                found = True
            elif any(c.isdigit() for c in token) or (token and token.lower() not in _FILLER):
                bad[short(token, 30)] = None
                found = True
        if not found and value.strip():
            bad[short(value.strip(), 30)] = None
    return list(codes), list(bad)


def meaning_of(code: str, book: CodeBook | None) -> str | None:
    """The official sentence; for a "Bakınız" code, what it points to."""
    entry = book.codes.get(code) if book else None
    if entry is None:
        return None
    if entry.text.lower().startswith("bakınız") and entry.detail:
        return entry.detail
    return entry.text


def named(code: str, meaning: str | None, limit: int = 45) -> str:
    """ "6506 (B sınıfı sürücü belgesi…)": a code is never shown bare."""
    words = (meaning or "anlamı bu dönemin listesinde yok").rstrip(". ")
    return f"{code} ({short(words, limit)})"


def listed(codes: Sequence[str], meanings: dict[str, str], limit: int = 45) -> str:
    shown = [named(c, meanings.get(c), limit) for c in codes[:_SHOWN]]
    more = f" +{len(codes) - _SHOWN} kod daha" if len(codes) > _SHOWN else ""
    return ", ".join(shown) + more


def fit_of(checks: Sequence[Check], codes: Sequence[str], known: bool) -> CodeFit:
    """Sort the codes of one row into met, open and failed."""
    verdicts = {code: c.verdict for c in checks if (code := code_of(c.condition))}
    reasons = {code: c.reason for c in checks if (code := code_of(c.condition))}
    fit = CodeFit(codes=list(dict.fromkeys(codes)), known=known)
    # The education codes of a row are alternatives: one met is enough.
    education = [c for c in fit.codes if education_code(c)]
    enough = any(verdicts.get(c) == Verdict.met for c in education)
    refused = bool(education) and all(verdicts.get(c) == Verdict.not_met for c in education)
    for code in fit.codes:
        verdict = verdicts.get(code, Verdict.unknown)
        reason = reasons.get(code, "")
        if verdict == Verdict.unknown and _NOT_LISTED in reason:
            fit.unlisted.append(code)
        if verdict == Verdict.met and reason.startswith("Bilgi:"):
            fit.info.append(code)
        elif verdict == Verdict.met and reason.startswith(_ONE_IS_ENOUGH):
            fit.alternatives.append(code)
        elif verdict == Verdict.met:
            fit.met.append(code)
            if CHECK_NAME in reason:
                fit.reasons[code] = reason
        elif education_code(code) and (enough or (verdict == Verdict.not_met and not refused)):
            continue  # another education code of the row can still be, or is, met
        elif verdict == Verdict.not_met:
            fit.failed.append(code)
        else:
            fit.open.append(code)
            fit.reasons[code] = reasons.get(code, "")
    return fit


def position_fit(
    job: Job,
    position: Position,
    profile: Profile,
    now: datetime,
    education_indexes: list[int] | None = None,
) -> CodeFit | None:
    """The fit of a listed position; None when it carries no codes."""
    if not position.codes:
        return None
    checks = check(extract(job, position), profile, now, education_indexes)
    fit = fit_of(checks, position.codes, profile != Profile())
    for clause in position.clauses:
        if (found := _PREFIX.match(clause.text)) and clause.id[1:] in position.codes:
            fit.meanings[clause.id[1:]] = short(clause.text[found.end() :], 300)
    return fit


def codes_fit(
    codes: Sequence[str], book: CodeBook | None, profile: Profile, now: datetime
) -> CodeFit:
    """The fit of codes that come from no listing, e.g. a row read from a PDF."""
    job = Job(
        id="osym:kod",
        source=SourceName.osym,
        source_key="kod",
        institution="-",
        title="-",
        official_url="https://osym.gov.tr/",
        code_round=book.round if book else None,
    )
    position = with_codes(job, Position(id="osym:kod#1", title="-", codes=list(codes)), book)
    fit = position_fit(job, position, profile, now) or CodeFit(known=profile != Profile())
    for code in fit.codes:
        if meaning := meaning_of(code, book):
            fit.meanings[code] = short(meaning, 300)
    return fit


def education_line(fit: CodeFit) -> str | None:
    """Which education code is met when the row accepts others too."""
    if not fit.alternatives:
        return None
    met = ", ".join(c for c in fit.met if education_code(c))
    return f"Öğrenim şartı {met} ile sağlanıyor (biri yeterli)"


def fit_line(fit: CodeFit, limit: int = 45) -> str:
    """One line about a row's codes for a list of results."""
    if not fit.known:
        return f"Nitelik kodları: {listed(fit.codes, fit.meanings, limit)}"
    parts = []
    either = education_line(fit)
    if fit.full:
        if either:
            shown = listed(fit.met, fit.meanings, limit)
            parts.append(f"Bütün kod şartları profiline uyuyor. {either}: {shown}")
        elif fit.met:
            parts.append(f"Bütün kodlar profiline uyuyor: {listed(fit.met, fit.meanings, limit)}")
    else:
        if fit.failed:
            parts.append(f"Profiline uymayan kod: {listed(fit.failed, fit.meanings, limit)}")
        if fit.open:
            parts.append(f"Açık kalan kod: {listed(fit.open, fit.meanings, limit)}")
        if either:
            parts.append(either)
        if met := [c for c in fit.met if not (either and education_code(c))]:
            parts.append(f"uyan: {', '.join(met)}")
    parts += [r.rstrip(".") for c, r in fit.reasons.items() if c in fit.met and CHECK_NAME in r]
    if fit.info:
        parts.append(f"Bilgi: {listed(fit.info, fit.meanings, limit)}")
    return "; ".join(parts)
