"""Announcement text and filter values are untrusted: none may stall the server."""

import time
from datetime import datetime

import pytest

from kamu_ilan_mcp.conditions import check, extract
from kamu_ilan_mcp.eligibility import clauses_to_review
from kamu_ilan_mcp.filters import FIELDS, filter_options, match_filter
from kamu_ilan_mcp.fitting import level_field, missing_documents
from kamu_ilan_mcp.models import (
    ISTANBUL,
    Filter,
    Job,
    Position,
    PositionDetails,
    Profile,
    SourceName,
)
from kamu_ilan_mcp.text import fold, split_clauses

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)


def repeated(head, unit, tail="", size=1000):
    return head + unit * (size // len(unit) + 1) + tail


SHAPES = [
    ("KPSS ", "KPSS P3, ", "x"),
    ("En az lise mezunu olmak", ".", "x"),
    ("", "kpss olmayan ", ""),
    ("lisans ", "program ", ""),
    ("", "lisans program mezun ", ""),
    ("", "puan almak kaydiyla, basvur en yuksek puandan baslanarak ", ""),
    ("", "[url=", ""),
    ("", "- ", "x"),
    ("", "1) ", "x"),
    ("", "a. ", ""),
    ("", "En az lise mezunu olmak.\n", ""),
    ("", "35 yaşını doldurmamış olmak.\n", ""),
    ("", "Başvurular alınacaktır. ", ""),
    ("", "sonuc ", ""),
    ("", "liste itiraz asil ", ""),
    ("", "pozisyon", ""),
    ("", "pozisyonu icin ", ""),
    ("", "sartlar ", "!"),
    ("", "veya ", "x"),
    ("", "B, ", "sinifi"),
    ("", "en az 1 yil ", ""),
    ("", "hizmet sozlesmesi esaslarina aykiri hareket etmesi nedeniyle ", ""),
    ("", "kasten islenen ", ""),
    ("", "(erkek ", ""),
    ("", "\n", ""),
    ("a", "\u0301\u0316", ""),
    ("", "x", ""),
]


@pytest.mark.parametrize("shape", SHAPES, ids=[repr(s[:2]) for s in SHAPES])
@pytest.mark.parametrize("size", [1_000, 200_000])
def test_hostile_text_is_read_in_time(shape, size):
    read_everything(repeated(*shape, size=size))


@pytest.mark.parametrize("shape", SHAPES, ids=[repr(s[:2]) for s in SHAPES])
def test_many_sentences_just_under_the_analysed_length_are_read_in_time(shape):
    # Distinct sentences, so that no cache answers for the next one.
    read_everything("".join(f"{repeated(*shape, size=1800)} {n}. A" for n in range(100)))


def read_everything(text):
    started = time.perf_counter()
    fold(text)
    clauses = split_clauses(text)
    position = Position(
        id="sbb:1#1",
        title=text[:5000],
        text=text,
        clauses=split_clauses(text, prefix="p1c"),
        structured=PositionDetails(),
    )
    job = Job(
        id="sbb:1",
        source=SourceName.sbb,
        source_key="1",
        institution="Kurum",
        title="Alım",
        official_url="https://example.test",
        text=text,
        clauses=clauses,
        positions=[position],
    )
    clauses_to_review(job, position, check(extract(job, position), Profile(), NOW))
    for field in FIELDS:
        match_filter(Filter(field=field, values=["evet", "lise", "3"]), job, position)
    missing_documents(job, position, Profile())
    level_field(c.text for c in [*clauses, *position.clauses])
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("field", sorted(FIELDS))
def test_hostile_filter_values_are_matched_in_time(field):
    position = Position(id="sbb:1#1", title="Personel", text="metin " * 2000)
    job = Job(
        id="sbb:1",
        source=SourceName.sbb,
        source_key="1",
        institution="Kurum",
        title="Alım",
        official_url="https://example.test",
        positions=[position],
    )
    values = ["a " * 100_000, "[" * 100_000, *[f"kelime{n}" for n in range(5000)]]
    started = time.perf_counter()
    match_filter(Filter(field=field, values=values), job, position)
    filter_options(field, "a b " * 50_000, [job])
    assert time.perf_counter() - started < 1.0
