import json
import time
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest

from kamu_ilan_mcp.http import PoliteClient
from kamu_ilan_mcp.models import (
    ISTANBUL,
    ApplicationMethod,
    InstitutionType,
    JobType,
    SourceName,
)
from kamu_ilan_mcp.sources.base import JobRef, SourceError
from kamu_ilan_mcp.sources.kariyer_kapisi import (
    KariyerKapisi,
    institution_type,
    is_cancellation,
)

FIXTURES = Path(__file__).parent / "fixtures"
RSS = (FIXTURES / "kk_rss.xml").read_bytes()
DETAIL = json.loads((FIXTURES / "kk_detail.json").read_text(encoding="utf-8"))
POSITIONS = json.loads((FIXTURES / "kk_positions.json").read_text(encoding="utf-8"))
KEY = "05df4018-1e84-446c-a0b1-df574f8647f1"
REF = JobRef(key=KEY, title="t", url="u", published=date(2026, 12, 11), fingerprint="abc")


async def no_sleep(seconds: float) -> None:
    pass


def source(rss: bytes = RSS, detail: object = DETAIL, positions: object = POSITIONS):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/RSS":
            return httpx.Response(200, content=rss)
        body = positions if "altilan" in request.url.path else detail
        if isinstance(body, bytes):
            return httpx.Response(200, content=body)
        return httpx.Response(200, json=body)

    client = PoliteClient(transport=httpx.MockTransport(handler), sleep=no_sleep)
    return client, KariyerKapisi(client), seen


async def fetch(**changes):
    positions = changes.pop("positions", POSITIONS)
    client, adapter, _ = source(detail=DETAIL | changes, positions=positions)
    async with client:
        return await adapter.fetch(REF)


@pytest.mark.anyio
async def test_rss_items_become_refs_keyed_by_guid():
    client, adapter, seen = source()
    async with client:
        refs = await adapter.list_refs()
    assert adapter.name == SourceName.kariyer_kapisi
    assert str(seen[0].url) == "https://kariyerkapisi.gov.tr/RSS"
    assert [ref.key for ref in refs] == [KEY, "0ae7c3a2-7bb6-4593-a1e0-63f967f8b7f5"]
    assert refs[0].published == date(2026, 12, 17)
    assert refs[0].url == f"https://kariyerkapisi.gov.tr/IlanDetay?i={KEY}"
    assert refs[0].fingerprint and refs[0].fingerprint != refs[1].fingerprint


@pytest.mark.anyio
async def test_fingerprint_follows_the_listing():
    client, adapter, _ = source()
    changed, other, _ = source(rss=RSS.replace(b"17 Dec 2026 17:10:00", b"18 Dec 2026 17:10:00"))
    async with client, changed:
        before = await adapter.list_refs()
        after = await other.list_refs()
    assert before[0].fingerprint != after[0].fingerprint
    assert before[1].fingerprint == after[1].fingerprint


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        b"<html><body>Hata</body></html>",
        b"not xml at all",
        b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "b">]><rss><channel>&a;</channel></rss>',
        b'<rss version="2.0"></rss>',
        b"<rss><channel><item><link>https://kariyerkapisi.gov.tr/x</link></item></channel></rss>",
    ],
)
async def test_broken_feed_reports_a_changed_site(body):
    client, adapter, _ = source(rss=body)
    async with client:
        with pytest.raises(SourceError) as caught:
            await adapter.list_refs()
    assert caught.value.kind == "changed"


@pytest.mark.anyio
async def test_detail_requests_and_job_fields():
    client, adapter, seen = source()
    async with client:
        job = await adapter.fetch(REF)
    assert [(r.method, r.url.host, r.url.path) for r in seen] == [
        ("POST", "api.kariyerkapisi.gov.tr", "/api/ilan/GetIlanPreviewPublic"),
        ("POST", "api.kariyerkapisi.gov.tr", "/api/altilan/GetAltIlanInfoByIlanIdPublic"),
    ]
    assert [json.loads(r.content) for r in seen] == [{"ilanGuid": KEY}] * 2
    assert job.id == f"kariyer_kapisi:{KEY}"
    assert job.source_key == KEY
    assert job.fingerprint == "abc"
    assert job.institution == "ÇANAKKALE ONSEKİZ MART ÜNİVERSİTESİ REKTÖRLÜĞÜ"
    assert job.title.startswith("ÇANAKKALE ONSEKİZ MART ÜNİVERSİTESİ REKTÖRLÜĞÜ’NDEN")
    assert job.job_type == JobType.sozlesmeli
    assert job.institution_type == InstitutionType.universite
    assert job.published == date(2026, 12, 11)
    assert job.opens_at == datetime(2026, 12, 11, 8, 0, tzinfo=ISTANBUL)
    assert job.closes_at == datetime(2026, 12, 25, 13, 0, tzinfo=ISTANBUL)
    assert job.close_time_known
    assert job.official_url == f"https://kariyerkapisi.gov.tr/IlanDetay?i={KEY}"
    assert job.official_search_title is None
    assert job.text_status == "ok"
    assert "[" not in job.text
    assert [c.id for c in job.clauses] == ["c1", "c2", "c3"]
    assert not job.cancelled


@pytest.mark.anyio
async def test_exact_deadline_is_istanbul_time():
    job = await fetch(bitTarih="2026-12-24T23:59:00")
    assert job.closes_at == datetime(2026, 12, 24, 23, 59, tzinfo=ISTANBUL)
    assert job.close_time_known


@pytest.mark.anyio
@pytest.mark.parametrize("value", ["2026-12-24T00:00:00", "2026-12-24"])
async def test_deadline_without_a_time_means_end_of_day(value):
    job = await fetch(bitTarih=value)
    assert job.closes_at == datetime(2026, 12, 24, 23, 59, 59, tzinfo=ISTANBUL)
    assert not job.close_time_known


@pytest.mark.anyio
async def test_unreadable_dates_stay_unset():
    job = await fetch(bitTarih="yakında", basTarih=None)
    assert job.closes_at is None and job.opens_at is None
    assert not job.close_time_known


@pytest.mark.anyio
async def test_positions_map_places_counts_and_clauses():
    job = await fetch()
    [position] = job.positions
    assert position.id == f"{job.id}#1"
    assert position.title == "PSİKOLOG (REKTÖRLÜK)"
    assert position.count == 2
    assert position.places.provinces == {"Çanakkale"}
    assert position.places.districts == {"Merkez"}
    assert [c.id for c in position.clauses] == ["p1c1", "p1c2"]


@pytest.mark.anyio
async def test_several_places_are_merged():
    rows = [{"il": "ANKARA / ÇANKAYA", "kontenjan": 2}, {"il": "KONYA", "kontenjan": 3}]
    job = await fetch(positions=[POSITIONS[0] | {"kontenjanList": rows}, POSITIONS[0]])
    assert job.positions[0].count == 5
    assert job.positions[0].places.provinces == {"Ankara", "Konya"}
    assert job.positions[0].places.districts == {"Çankaya"}
    assert [c.id for c in job.positions[1].clauses] == ["p2c1", "p2c2"]


@pytest.mark.anyio
async def test_without_positions_the_announcement_is_one_position():
    job = await fetch(positions=[], kontenjan=0)
    [position] = job.positions
    assert position.title == job.title
    assert position.count is None
    assert position.places.unknown
    assert position.clauses == []


@pytest.mark.anyio
async def test_empty_text_is_missing():
    job = await fetch(ilanMetni="")
    assert job.text_status == "missing"
    assert job.text == "" and job.clauses == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("Sürekli İşçi,", JobType.surekli_isci),
        ("Sürekli İşçi,İşçi İlanları,", JobType.surekli_isci),
        ("İşçi İlanları", JobType.isci),
        ("A Grubu Memur (Kariyer Meslek),", JobType.memur),
        ("B Grubu Memur", JobType.memur),
        ("Askeri Personel İlanları,", JobType.askeri),
        ("Yurt Dışı Eğitim İlanları", JobType.diger),
        ("Merkezi Yerleştirme (ÖSYM)", None),
        ("Sözleşmeli Personel İlanları,B Grubu Memur", None),
        ("", None),
    ],
)
async def test_job_type_comes_from_the_announcement_type(kind, expected):
    assert (await fetch(ilanTuru=kind)).job_type == expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("link", "edevlet", "shown", "methods", "url"),
    [
        ("https://ais.osym.gov.tr ", "", 0, [ApplicationMethod.osym], "https://ais.osym.gov.tr"),
        (
            "https://esube.iskur.gov.tr/x",
            "",
            0,
            [ApplicationMethod.iskur],
            "https://esube.iskur.gov.tr/x",
        ),
        (
            "https://personeltemin.msb.gov.tr/x",
            "https://www.turkiye.gov.tr/y",
            "0",
            [ApplicationMethod.kurum_sitesi],
            "https://personeltemin.msb.gov.tr/x",
        ),
        (
            "",
            "https://www.turkiye.gov.tr/y",
            "1",
            [ApplicationMethod.kariyer_kapisi, ApplicationMethod.e_devlet],
            "https://www.turkiye.gov.tr/y",
        ),
        ("", "https://www.turkiye.gov.tr/y", 0, [], None),
        ("javascript:alert(1)", "", 0, [], None),
    ],
)
async def test_application_method_and_url(link, edevlet, shown, methods, url):
    job = await fetch(basvuruLinki=link, eDevletServisURL=edevlet, eDevletteGorunsun=shown)
    assert job.application_methods == methods
    assert job.application_url == url


@pytest.mark.anyio
async def test_cancellation_is_read_from_the_title():
    assert (await fetch(ilanBaslik="SAĞLIK BAKANLIĞI - İPTAL İLANI")).cancelled
    assert not (await fetch(ilanBaslik="KISMİ İPTAL VE DÜZELTME İLANI")).cancelled


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ADANA BÜYÜKŞEHİR BELEDİYE BAŞKANLIĞI", InstitutionType.belediye),
        ("EGE ÜNİVERSİTESİ REKTÖRLÜĞÜ", InstitutionType.universite),
        ("FATİH SULTAN MEHMET VAKIF ÜNİVERSİTESİ", InstitutionType.vakif_universitesi),
        ("SAĞLIK BAKANLIĞI", InstitutionType.bakanlik),
        ("ORMAN GENEL MÜDÜRLÜĞÜ", InstitutionType.kurum),
        ("ANKARA KALKINMA AJANSI", InstitutionType.kurum),
        ("BİLİNMEYEN KURULUŞ", None),
    ],
)
def test_institution_type_from_the_name(name, expected):
    assert institution_type(name) == expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("detail", "positions"),
    [
        (b"<html><body>Oturum a\xc3\xa7\xc4\xb1n</body></html>", POSITIONS),
        ({"message": "yok"}, POSITIONS),
        (DETAIL, b"<html></html>"),
        (DETAIL, {"message": "yok"}),
    ],
)
async def test_unexpected_answer_raises_changed(detail, positions):
    client, adapter, _ = source(detail=detail, positions=positions)
    async with client:
        with pytest.raises(SourceError) as caught:
            await adapter.fetch(REF)
    assert caught.value.kind == "changed"


@pytest.mark.anyio
async def test_key_that_is_not_a_guid_is_not_sent():
    client, adapter, seen = source()
    async with client:
        with pytest.raises(SourceError):
            await adapter.fetch(REF.model_copy(update={"key": "../x"}))
    assert seen == []


@pytest.mark.anyio
async def test_missing_detail_names_the_address_that_failed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    async with PoliteClient(transport=httpx.MockTransport(handler), sleep=no_sleep) as client:
        with pytest.raises(SourceError) as caught:
            await KariyerKapisi(client).fetch(REF)
    assert caught.value.kind == "changed"
    assert "/api/ilan/GetIlanPreviewPublic" in caught.value.message


# --- Untrusted input ---------------------------------------------------------


@pytest.mark.anyio
async def test_an_impossible_publication_date_does_not_spoil_the_list():
    rss = RSS.replace(b"Thu, 17 Dec 2026 17:10:00 +0300", b"Fri, 31 Dec 9999 23:00:00 +0000")
    rss = rss.replace(b"17 Dec 2026 17:10:00", b"31 Dec 9999 23:59:00")
    assert rss != RSS
    client, adapter, _ = source(rss=rss)
    async with client:
        refs = await adapter.list_refs()
    assert len(refs) == 2
    assert refs[0].published is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "stated",
    ["9999-12-31T23:00:00+00:00", "9999-12-31", "0001-01-01T00:00:00", "1999-05-01T10:00:00"],
)
async def test_an_implausible_year_is_dropped(stated):
    job = await fetch(basTarih=stated, bitTarih=stated)
    assert job.opens_at is None and job.closes_at is None and not job.close_time_known


@pytest.mark.anyio
async def test_one_broken_item_leaves_the_others(monkeypatch, caplog):
    real = KariyerKapisi._ref
    calls = []

    def flaky(self, item):
        calls.append(item)
        if len(calls) == 1:
            raise RecursionError
        return real(self, item)

    monkeypatch.setattr(KariyerKapisi, "_ref", flaky)
    client, adapter, _ = source()
    async with client:
        refs = await adapter.list_refs()
    assert len(refs) == 1
    assert adapter.skipped == 1
    assert "1 kayıt atlandı" in caplog.text


@pytest.mark.anyio
async def test_deeply_nested_json_is_a_source_error():
    with pytest.raises(SourceError):
        await fetch(positions=b"[" * 300_000 + b"]" * 300_000)


@pytest.mark.anyio
async def test_an_endless_number_costs_only_its_own_field():
    detail = json.dumps(DETAIL | {"kontenjan": 0}).replace(
        '"kontenjan": 0', '"kontenjan": ' + "9" * 5000
    )
    client, adapter, _ = source(detail=detail.encode(), positions=[])
    async with client:
        job = await adapter.fetch(REF)
    assert job.positions[0].count is None and job.institution


@pytest.mark.anyio
async def test_a_huge_count_is_dropped():
    assert (await fetch(positions=[], kontenjan=10**12)).positions[0].count is None


@pytest.mark.anyio
async def test_invisible_characters_are_removed_and_line_breaks_kept():
    hidden = "\u202e\u200b\x00\x1b\ufeff\u2066"
    job = await fetch(
        kurumAdi=f"ÖRNEK{hidden} KURUMU",
        ilanBaslik=f"PERSONEL{hidden} ALIMI",
        ilanMetni=f"1) Birinci{hidden} koşul.\r\n2) İkinci\tkoşul.\u2028Son",
        basvuruLinki=f"https://ornek.gov.tr/{hidden}basvuru",
        positions=[{"ilanBaslik": f"Büro{hidden}", "ilanMetni": f"a{hidden}\nb"}],
    )
    assert job.institution == "ÖRNEK KURUMU"
    assert job.title == "PERSONEL ALIMI"
    assert job.text == "1) Birinci koşul.\n2) İkinci koşul.\nSon"
    assert job.application_url == "https://ornek.gov.tr/basvuru"
    assert job.positions[0].title == "Büro" and job.positions[0].text == "a\nb"


@pytest.mark.anyio
async def test_long_values_are_capped():
    row = {"ilanBaslik": "k" * 900, "ilanMetni": "m" * 300_000}
    job = await fetch(
        kurumAdi="K" * 900,
        ilanBaslik="B" * 900,
        ilanMetni="z" * 300_000,
        basvuruLinki="https://ornek.gov.tr/" + "a" * 5000,
        positions=[row] * 4 + [{"ilanBaslik": "k" * 900}] * 800,
    )
    assert len(job.institution) == 300 and len(job.title) == 500
    assert len(job.text) == 200_000
    assert "ornek.gov.tr" not in (job.application_url or "")  # refused, not cut
    assert len(job.positions) == 500 and len(job.positions[0].title) == 500
    total = len(job.text) + sum(len(p.text) for p in job.positions)
    assert total <= 600_000


@pytest.mark.anyio
@pytest.mark.parametrize("link", ["", "https://www.turkiye.gov.tr/ornek"])
async def test_a_central_placement_is_applied_for_through_osym(link):
    job = await fetch(
        ilanTuru="Merkezi Yerleştirme (ÖSYM),",
        basvuruLinki="",
        eDevletServisURL=link,
        eDevletteGorunsun=1,
        ilanMetni="",
    )
    assert job.application_methods[0] == ApplicationMethod.osym
    assert job.application_url == (link or None)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("İPTAL İLANI", True),
        ("PERSONEL ALIM İLANI İPTALİ", True),
        ("KISMİ İPTAL İLANI", False),
        ("KISMEN İPTAL DUYURUSU", False),
        ("İPTAL İLANI DÜZELTME", False),
        ("İPTAL EDİLEN KADROLARIN DÜZELTİLMESİ", False),
        ("İPTAL EDİLEN KADROLAR İÇİN YENİDEN PERSONEL ALIMI", False),
        ("İptal edilen sınavın tekrar yapılacak alım ilanı", False),
        ("İPTAL EDİLEN İLANIN YENİDEN ALIM İLANI İPTALİ", True),
    ],
)
def test_only_a_full_cancellation_counts(title, expected):
    assert is_cancellation(title) is expected


@pytest.mark.anyio
async def test_unclosed_markup_does_not_stall_the_reading():
    hostile = "[url=" * 40_000
    started = time.monotonic()
    job = await fetch(ilanMetni=hostile, positions=[{"ilanMetni": hostile}])
    assert time.monotonic() - started < 5
    assert job.text and job.positions[0].text


@pytest.mark.anyio
async def test_ordinary_markup_is_still_removed():
    job = await fetch(ilanMetni="[b]Koşul[/b] [url=https://ornek.gov.tr/a]bağlantı[/url] [1]")
    assert job.text == "Koşul bağlantı [1]"


# --- "TÜRKİYE GENELİ" on an institution that sits in one province ------------


def nationwide_row(text: str = "", province: str = "TÜRKİYE GENELİ") -> dict[str, object]:
    return {
        "ilanBaslik": "Güvenlik Görevlisi",
        "ilanMetni": text,
        "kontenjanList": [{"il": province, "kontenjan": 4}],
    }


async def places_of(institution: str, *rows: dict[str, object], text: str = "Alım yapılacaktır."):
    job = await fetch(
        kurumAdi=institution, ilanBaslik="Personel Alımı", ilanMetni=text, positions=list(rows)
    )
    return [(p.places.provinces, p.places.nationwide) for p in job.positions]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("institution", "province"),
    [
        ("TRABZON ÜNİVERSİTESİ REKTÖRLÜĞÜ", "Trabzon"),
        ("ANKARA HACI BAYRAM VELİ ÜNİVERSİTESİ REKTÖRLÜĞÜ", "Ankara"),
        ("SAMSUN BÜYÜKŞEHİR BELEDİYE BAŞKANLIĞI", "Samsun"),
    ],
)
async def test_the_name_places_a_local_institution_marked_nationwide(institution, province):
    assert await places_of(institution, nationwide_row()) == [({province}, False)]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("institution", "text"),
    [
        ("MARMARA ÜNİVERSİTESİ REKTÖRLÜĞÜ", "Alım yapılacaktır."),  # no province in the name
        ("ANKARA İL ÖZEL KURUMU", "Alım yapılacaktır."),  # not a university or municipality
        ("TRABZON ÜNİVERSİTESİ REKTÖRLÜĞÜ", "Görev yeri Giresun yerleşkesidir."),
        ("TRABZON ÜNİVERSİTESİ REKTÖRLÜĞÜ", "Türkiye geneli görevlendirilecektir."),
    ],
)
async def test_a_possibly_nationwide_ad_stays_nationwide(institution, text):
    assert await places_of(institution, nationwide_row(), text=text) == [(set(), True)]


@pytest.mark.anyio
async def test_another_workplace_in_a_row_keeps_every_row_as_stated():
    found = await places_of(
        "TRABZON ÜNİVERSİTESİ REKTÖRLÜĞÜ", nationwide_row(), nationwide_row(province="RİZE")
    )
    assert found == [(set(), True), ({"Rize"}, False)]
