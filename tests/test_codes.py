"""The code books of a KPSS round, read from small excerpts of the official PDFs."""

from pathlib import Path

import pytest

from kamu_ilan_mcp.codes import book_entries, guide_details, programme_names, read_grid

FIXTURES = Path(__file__).parent / "fixtures"

pytestmark = pytest.mark.anyio


async def entries(name: str, level: str):
    pages = await read_grid((FIXTURES / name).read_bytes(), 60.0)
    return book_entries(pages, level)


async def test_secondary_codes_list_their_fields() -> None:
    found = await entries("osym_codes_lise.pdf", "ortaogretim")
    assert found["2001"].text == "Ortaöğretim Kurumlarının herhangi bir alanından mezun olmak."
    assert found["2003"].programs == [
        "ADALET ALANI VE DALLARI",
        "BÜRO YÖNETİMİ ALANI - HUKUK SEKRETERLİĞİ DALI",
        "BÜRO YÖNETİMİ VE YÖNETİCİ ASİSTANLIĞI ALANI -HUKUK SEKRETERLİĞİ DALI",
    ]
    assert found["2003"].level == "ortaogretim"


async def test_degree_codes_name_their_programmes() -> None:
    found = await entries("osym_codes_lisans.pdf", "lisans")
    assert found["4001"].programs == []  # any programme: nothing to list
    assert found["4003"].text == "Türk Dili ve Edebiyatı lisans programından mezun olmak."
    assert found["4003"].programs == ["Türk Dili ve Edebiyatı"]
    assert found["4010"].programs == [
        "Azerbaycan Türkçesi ve Edebiyatı",
        "Azerbaycan Dili ve Edebiyatı",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Herhangi bir lisans programından mezun olmak.",
        "Tıp fakültesinden mezun olup uzmanlık belgesi sahibi olmak.",
    ],
)
def test_programmes_are_not_guessed(text: str) -> None:
    assert programme_names(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Anestezi veya Sigorta önlisans programlarının birinden mezun olmak.",
        "Anestezi veya Sigorta ön lisans programlarından birinden mezun olmak.",
        "Anestezi, Sigorta lisans programlarnın birinden mezun olmak.",
    ],
)
def test_lists_of_programmes_are_split(text: str) -> None:
    assert programme_names(text) == ["Anestezi", "Sigorta"]


def test_the_guide_explains_a_see_code() -> None:
    guide = """2. BAŞVURMA ÖZEL ŞARTLARI
Giriş.
2.1. APRON MEMURU (7321)
a) Renk körlüğü bulunmamak.
    6
2.4. DESTEK PERSONELİ (7348)
a) “6262: Bakınız: Başvurma Özel Şartları - Temizlik” şartı istenen pozisyona atanacak adaylar
temizlik hizmetlerinde görevlendirilecektir.
2.13. KORUMA VE GÜVENLİK GÖREVLİSİ (7303) - KORUMA VE GÜVENLİK GÖREVLİSİ-
SİLAHLI (7304)
Silahlı görevliler için yaş şartı.
3. DİĞER HUSUSLAR
Başka.
"""
    found = guide_details(guide, {"7321", "7348", "6262", "7303", "7304", "9999"})
    assert found["7321"] == "2.1. APRON MEMURU (7321) a) Renk körlüğü bulunmamak."
    assert "Temizlik" in found["6262"] and "temizlik hizmetlerinde" in found["7348"]
    assert "Başka" not in found["7348"]
    assert "9999" not in found
    assert found["7303"] == found["7304"] and "yaş şartı" in found["7304"]


def test_a_cell_cut_by_a_page_end_is_joined() -> None:
    pages = [
        [["4703", "Endüstri Mühendisliği lisans programının birinden"]],
        [["", "mezun olmak."]],
    ]
    found = book_entries(pages, "lisans")
    assert found["4703"].text.endswith("birinden mezun olmak.")
