"""The list a person reads: its exact shape, and no words from inside the program."""

import re
from datetime import date, datetime, time

import pytest

from kamu_ilan_mcp.models import (
    ISTANBUL,
    Education,
    EducationLevel,
    Job,
    PlaceSet,
    Position,
    PositionDetails,
    Profile,
    SourceName,
    job_id,
    position_id,
)
from kamu_ilan_mcp.render import ASSISTANT_ONLY, cased, render_search, search_output
from kamu_ilan_mcp.search import search
from kamu_ilan_mcp.store import Store
from kamu_ilan_mcp.text import split_clauses

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=ISTANBUL)
FORBIDDEN = re.compile(
    r"sunucu|çözemedi|section|filter|include_|job_id|position_id|goal_id|\bid:|#\d|[a-z_]+:[a-z0-9-]+#"
    r"|şart cümleleri değerlendirilmedi|(?<!\()https?://",
    re.IGNORECASE,
)


def _job(key, title, institution, *, source=SourceName.kariyer_kapisi, closes=None, **details):
    ident = job_id(source, key)
    closes = closes or datetime.combine(date(2027, 1, 7), time(17, 0), ISTANBUL)
    text = details.pop("text", "")
    position = Position(
        id=position_id(ident, 1),
        title=title,
        count=details.pop("count", 3),
        places=PlaceSet(provinces={"Ankara"}),
        structured=PositionDetails(**details),
    )
    return Job(
        id=ident,
        source=source,
        source_key=key,
        institution=institution,
        title=title,
        closes_at=closes,
        close_time_known=True,
        official_url=f"https://kariyerkapisi.gov.tr/IlanDetay?i={key}",
        text=text,
        clauses=split_clauses(text) if text else [],
        positions=[position],
        fingerprint=key,
    )


@pytest.fixture
def store(tmp_path):
    found = Store(tmp_path / "kamu.sqlite3")
    found.save_profile(
        Profile(
            educations=[
                Education(level=EducationLevel.lisans, department="Yönetim Bilişim Sistemleri")
            ],
            gender="male",
        )
    )
    yield found
    found.close()


def _shown(store):
    result = search(store, [], NOW)
    return render_search(search_output(result, NOW)).split(ASSISTANT_ONLY)[0].strip()


def test_the_list_has_exactly_this_shape(store):
    kamu = _job(
        "b",
        "BİLİŞİM PERSONELİ",
        "DOĞA KORUMA VE MİLLİ PARKLAR",
        source=SourceName.kamu_ik,
        closes=datetime(2026, 12, 28, 23, 59, tzinfo=ISTANBUL),
        count=8,
        departments=["Yönetim Bilişim Sistemleri"],
        education=EducationLevel.lisans,
    )
    kamu.official_url = "https://kamuik.com/x"
    store.upsert_jobs(SourceName.kamu_ik, [kamu], False, NOW)
    assert _shown(store) == (
        "**1. Bilişim Personeli** · Doğa Koruma ve Milli Parklar\n"
        "Ankara · 8 kişi · Son gün: **bugün 23:59**\n"
        "🟡 Kontrol et: şartları resmî ilandan kontrol et · "
        "[Kamu İK'da aç](https://kamuik.com/x)\n"
        "\n"
        "Kamu İK resmî kaynak değil; başvurmadan önce resmî ilanı bul."
    )


def test_what_is_left_out_is_counted_in_one_line(store):
    jobs = [
        _job("surucu", "Şoför", "A Belediyesi", education=EducationLevel.lisans),
        _job("lise", "Memur", "B Belediyesi", education=EducationLevel.lise),
        _job("bolum", "Uzman", "C Belediyesi", departments=["Gıda Mühendisliği"]),
    ]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)
    shown = _shown(store)
    assert (
        "Gösterilmeyen: 1 belge/ehliyet, 1 başka bölüm, 1 öğrenim düzeyi. "
        "Görmek istersen söyle." in shown
    )
    assert "Şoför" not in shown and "Memur" not in shown


def test_nothing_for_the_program_reaches_the_person(store):
    text = "1. Yönetim Bilişim Sistemleri lisans mezunu olmak.\n2. 35 yaşını doldurmamış olmak."
    jobs = [
        _job("a", "Büro Personeli (BP02)", "ANKARA ÜNİVERSİTESİ REKTÖRLÜĞÜ", text=text),
        _job("b", "Uzman (3513.06)", "B Kurumu", departments=["Yönetim Bilişim Sistemleri"]),
        _job("c", "Şoför", "C Kurumu"),
    ]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)
    shown = _shown(store)
    assert not FORBIDDEN.search(shown), FORBIDDEN.search(shown)
    assert "BP02" not in shown and "3513" not in shown
    result = search(store, [], NOW)
    everything = render_search(search_output(result, NOW))
    assert jobs[1].positions[0].id in everything.split(ASSISTANT_ONLY)[1]


@pytest.mark.parametrize(
    ("written", "shown"),
    [
        ("İSTANBUL SU VE KANALİZASYON İDARESİ", "İstanbul Su ve Kanalizasyon İdaresi"),
        ("ŞIRNAK ÜNİVERSİTESİ", "Şırnak Üniversitesi"),
        ("TÜBİTAK BİLGEM", "TÜBİTAK BİLGEM"),
        ("Ankara Üniversitesi", "Ankara Üniversitesi"),
    ],
)
def test_names_are_written_in_turkish_casing(written, shown):
    assert cased(written) == shown
