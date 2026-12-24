from datetime import date

import pytest

from kamu_ilan_mcp.text import (
    _version,
    fold,
    parse_day_range,
    split_clauses,
    strip_bbcode,
    text_version,
)


def test_fold_turkish() -> None:
    assert fold("İŞÇİ ısı Ğ") == "isci isi g"


def test_fold_normalises_decomposed_letters_and_spacing() -> None:
    assert fold("  I\u0307S\u0327C\u0327I\u0307\xa0 Âlim ") == "isci alim"


def test_range_crosses_year() -> None:
    assert parse_day_range("24 Aralık - 7 Ocak", date(2026, 12, 24)) == (
        date(2026, 12, 24),
        date(2027, 1, 7),
    )


def test_future_range_uses_nearest_year() -> None:
    assert parse_day_range("1 Mart - 12 Mart", date(2026, 12, 24)) == (
        date(2027, 3, 1),
        date(2027, 3, 12),
    )


def test_range_published_in_january_for_december_start() -> None:
    assert parse_day_range("28 Aralık - 8 Ocak", date(2027, 1, 2)) == (
        date(2026, 12, 28),
        date(2027, 1, 8),
    )


@pytest.mark.parametrize(
    "title",
    [
        "HAZİNE VE MALİYE BAKANLIĞI 10 STAJYER KONTROLÖRÜ ALACAK  28 Aralık - 8 Ocak",
        "ADALET BAKANLIĞI 18 SÖZLEŞMELİ MÜHENDİS ALINACAKTIR.  15 ARALIK - 29 ARALIK",
        "BOZKÖY BELEDİYE BAŞKANLIĞI 1 ZABITA MEMURU ALACAK  18 Ocak – 20 Ocak",
    ],
)
def test_range_is_found_inside_a_title(title: str) -> None:
    assert parse_day_range(title, date(2026, 12, 24)) is not None


def test_range_glued_to_the_title() -> None:
    title = "SAMSUN ÜNİVERSİTESİ 1 SÖZLEŞMELİ PERSONEL ALACAK24 Aralık - 7 Ocak"
    assert parse_day_range(title, date(2026, 12, 24)) == (date(2026, 12, 24), date(2027, 1, 7))


@pytest.mark.parametrize(
    "value", ["", "124 Aralık - 7 Ocak", "SÜREKLİ İŞÇİ ALACAK", "30 Şubat - 31 Şubat"]
)
def test_unreadable_range_is_none(value: str) -> None:
    assert parse_day_range(value, date(2026, 12, 24)) is None


def test_strip_bbcode_keeps_ordinary_brackets() -> None:
    source = "[justify][size=14pt][url=https://a.example]adres[/url] [1] [b]x[/b]\xa0y[/size]"
    assert strip_bbcode(source) == "adres [1] x y"


def test_bbcode_and_clauses() -> None:
    c = split_clauses("[size=14pt]1- Lise mezunu olmak.\n2- 35 yaşını\ndoldurmamış olmak.[/size]")
    assert [x.text for x in c] == ["1- Lise mezunu olmak.", "2- 35 yaşını doldurmamış olmak."]
    assert [x.id for x in c] == ["c1", "c2"]


def test_clause_ids_take_a_prefix() -> None:
    assert [x.id for x in split_clauses("a) Bir.\nb) İki.", prefix="p1c")] == ["p1c1", "p1c2"]


@pytest.mark.parametrize(
    "marker",
    ["1.", "12)", "9 -", "(2)", "(ç)", "ç)", "A-", "b.", "IV.", "●", "•", "\uf0b7", "-", "*", "❖"],
)
def test_each_marker_starts_a_clause(marker: str) -> None:
    text = f"Aranan nitelikler:\n{marker} Lisans mezunu olmak."
    assert [x.text for x in split_clauses(text)] == [
        "Aranan nitelikler:",
        f"{marker} Lisans mezunu olmak.",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Başvurular\n01.01.1992 tarihinden itibaren alınır.",
        "Tercih saati\n23.59 itibarıyla sona erer.",
        "657 sayılı Kanunun\n48. maddesindeki şartları taşımak.",
        "Başvuru\ne-Devlet üzerinden yapılır.",
        "Alt ünvanlı kadrolara\n\nbaşvuru yapamazlar.",
        "Sınav ücreti\n-15- numaralı sayfadadır.",
        "Puan türü\n(KPSSP3) olarak alınır.",
    ],
)
def test_wrapped_lines_are_joined(text: str) -> None:
    assert len(split_clauses(text)) == 1


def test_dash_glued_to_a_capital_is_a_bullet() -> None:
    text = "1 Mühendis\n-Lisans mezunu olmak,\n-En az (B) sınıfı sürücü belgesine sahip olmak."
    assert len(split_clauses(text)) == 3


def test_blank_lines_and_headings_end_a_clause() -> None:
    text = (
        "●Sağlık engeli bulunmamak.\n \nKPSS PUAN TÜRÜ : KPSS P3\nGENEL ŞARTLAR\n●Vatandaş olmak."
    )
    assert [x.text for x in split_clauses(text)] == [
        "●Sağlık engeli bulunmamak.",
        "KPSS PUAN TÜRÜ : KPSS P3",
        "GENEL ŞARTLAR",
        "●Vatandaş olmak.",
    ]


def test_empty_text_has_no_clauses() -> None:
    assert split_clauses(" \n[b][/b]\n") == []


def test_text_version_ignores_case_and_spacing_but_not_words() -> None:
    a = text_version(split_clauses("1- Lise mezunu olmak."))
    assert a == text_version(split_clauses("1-  LİSE MEZUNU OLMAK."))
    assert a != text_version(split_clauses("1- Lisans mezunu olmak."))
    assert len(a) == 12
    assert int(a, 16) >= 0


def test_folding_and_text_versions_are_cached_with_a_bound():
    clauses = split_clauses("1- En az lise mezunu olmak.\n2- Seyahate engeli bulunmamak.")
    first = text_version(clauses)
    for cached in (fold, _version):
        assert cached.cache_info().maxsize
    before = _version.cache_info().hits
    assert text_version(clauses) == first
    assert _version.cache_info().hits == before + 1


def test_every_combining_mark_is_dropped():
    assert fold("a\u20d7b\u0301 “Şart”") == "ab “sart”"
