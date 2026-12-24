import pytest

from kamu_ilan_mcp.places import parse_places, provinces


def test_places() -> None:
    assert parse_places("ANKARA / ÇANKAYA").provinces == {"Ankara"}
    assert parse_places("ANKARA / ÇANKAYA").districts == {"Çankaya"}
    assert parse_places("TÜRKİYE GENELİ").nationwide
    assert parse_places("BAKANLIK MERKEZ TEŞKİLATI").unknown


def test_there_are_81_provinces() -> None:
    assert len(provinces()) == len(set(provinces())) == 81


def test_every_province_round_trips_in_capitals() -> None:
    for name in provinces():
        upper = name.replace("i", "İ").upper()
        assert parse_places(upper).provinces == {name}, name


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("İSTANBUL / PENDİK", ({"İstanbul"}, {"Pendik"})),
        ("İstanbul", ({"İstanbul"}, set())),
        ("BURSA İL TARIM VE ORMAN MÜDÜRLÜĞÜ", ({"Bursa"}, set())),
        ("ANKARA / ÇANKAYA, İZMİR / BORNOVA", ({"Ankara", "İzmir"}, {"Çankaya", "Bornova"})),
        ("Gaziantep, Adıyaman, Kilis", ({"Gaziantep", "Adıyaman", "Kilis"}, set())),
        ("Afyon", ({"Afyonkarahisar"}, set())),
    ],
)
def test_province_and_district(value: str, expected: tuple[set[str], set[str]]) -> None:
    places = parse_places(value)
    assert (places.provinces, places.districts) == expected
    assert not places.unknown
    assert not places.nationwide


@pytest.mark.parametrize(
    "value",
    [
        "",
        "GENEL MÜDÜRLÜK",
        " BAKANLIK MERKEZ TEŞKİLATI /  BAKANLIK MERKEZ TEŞKİLATI",
        "VANA ATÖLYESİ",
    ],
)
def test_unknown_place(value: str) -> None:
    places = parse_places(value)
    assert places.unknown
    assert places.provinces == set()
    assert places.districts == set()


def test_nationwide_with_leading_space() -> None:
    places = parse_places(" TÜRKİYE GENELİ")
    assert places.nationwide
    assert not places.unknown
