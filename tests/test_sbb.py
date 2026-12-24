from datetime import date, datetime
from pathlib import Path

import httpx
import pytest

from kamu_ilan_mcp.http import PoliteClient
from kamu_ilan_mcp.models import ISTANBUL, InstitutionType, JobType, SourceName
from kamu_ilan_mcp.sources.base import SourceError
from kamu_ilan_mcp.sources.sbb import SBB, infer_places, job_type_from_title, stated_count

FIXTURES = Path(__file__).parent / "fixtures"
HOME = (FIXTURES / "sbb_home.html").read_text(encoding="utf-8")
TEXT_PDF = (FIXTURES / "sbb_text.pdf").read_bytes()
SCAN_PDF = (FIXTURES / "sbb_scan.pdf").read_bytes()
BASE = "https://kamuilan.sbb.gov.tr/"
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)


async def no_sleep(seconds: float) -> None:
    pass


def source(home: str = HOME, detail: bytes = TEXT_PDF, status: int = 200, **options):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/":
            cookie = {"set-cookie": "ASP.NET_SessionId=abc; Path=/"}
            return httpx.Response(200, text=home, headers=cookie)
        return httpx.Response(status, content=detail)

    client = PoliteClient(transport=httpx.MockTransport(handler), sleep=no_sleep)
    return client, SBB(client, clock=lambda: NOW, **options), seen


async def listed(**options):
    client, adapter, _ = source(**options)
    async with client:
        return await adapter.list_refs()


async def fetch(number: int = 0, **options):
    client, adapter, seen = source(**options)
    async with client:
        refs = await adapter.list_refs()
        return await adapter.fetch(refs[number]), seen


@pytest.mark.anyio
async def test_slider_and_list_links_become_one_ref():
    refs = await listed()
    assert [ref.title for ref in refs] == [
        "1 SÖZLEŞMELİ PERSONEL ALACAK",
        "3 MEMUR ALACAK",
        "İPTAL İLANI",
        "10 SüREKLİ İŞÇİ ALACAK",
    ]
    assert len({ref.key for ref in refs}) == 4
    assert refs[0].url == BASE + "ilanDetay.aspx?kod=LIST%2bONE"


@pytest.mark.anyio
async def test_listing_fields_are_parsed():
    client, adapter, _ = source()
    async with client:
        assert adapter.name == SourceName.sbb
        refs = await adapter.list_refs()
        job = await adapter.fetch(refs[0])
    assert job.id == f"sbb:{refs[0].key}"
    assert job.fingerprint == refs[0].fingerprint
    assert job.institution == "SAMSUN ÜNİVERSİTESİ"
    assert job.title == "1 SÖZLEŞMELİ PERSONEL ALACAK"
    assert job.published == date(2026, 12, 24)
    assert job.opens_at == datetime(2026, 12, 24, tzinfo=ISTANBUL)
    assert job.closes_at == datetime(2027, 1, 7, 23, 59, 59, tzinfo=ISTANBUL)
    assert not job.close_time_known
    assert job.job_type == JobType.sozlesmeli
    assert job.institution_type == InstitutionType.universite
    assert job.application_methods == [] and job.application_url is None
    assert job.official_url == BASE
    assert job.official_search_title == "SAMSUN ÜNİVERSİTESİ - 1 SÖZLEŞMELİ PERSONEL ALACAK"


@pytest.mark.anyio
async def test_publication_comes_from_the_timeline_not_the_logo_address():
    refs = await listed()
    assert [ref.published for ref in refs] == [date(2026, 12, 24)] * 2 + [date(2026, 12, 22)] * 2


@pytest.mark.anyio
async def test_publication_without_a_timeline_stays_unset():
    only_slider = HOME.split('<div id="nav2">')[0] + "</body></html>"
    job, _ = await fetch(home=only_slider)
    assert job.published is None
    assert job.closes_at == datetime(2027, 1, 7, 23, 59, 59, tzinfo=ISTANBUL)


@pytest.mark.anyio
async def test_key_ignores_the_session_bound_link():
    before = await listed()
    after = await listed(home=HOME.replace("kod=LIST", "kod=OTHER"))
    assert [ref.key for ref in before] == [ref.key for ref in after]
    assert [ref.fingerprint for ref in before] == [ref.fingerprint for ref in after]
    assert before[0].url != after[0].url


@pytest.mark.anyio
async def test_cookie_and_referer_are_sent():
    _, seen = await fetch()
    detail = seen[-1]
    assert detail.url.path == "/ilanDetay.aspx"
    assert detail.headers["cookie"] == "ASP.NET_SessionId=abc"
    assert detail.headers["referer"] == BASE


@pytest.mark.anyio
async def test_text_pdf_is_one_position_with_the_full_announcement():
    job, _ = await fetch()
    assert job.text_status == "ok"
    assert "En az lise mezunu olmak." in job.text
    assert "1- En az lise mezunu olmak." in [clause.text for clause in job.clauses]
    [position] = job.positions
    assert position.id == f"{job.id}#1"
    assert position.title == job.title
    assert position.count == 1
    assert position.places.provinces == {"Samsun"}
    assert position.clauses == [] and position.text == ""


@pytest.mark.anyio
async def test_scanned_pdf_is_unreadable():
    job, _ = await fetch(detail=SCAN_PDF)
    assert job.text_status == "unreadable"
    assert job.text == "" and job.clauses == []


@pytest.mark.anyio
async def test_damaged_pdf_is_unreadable():
    job, _ = await fetch(detail=b"%PDF-1.4 broken")
    assert job.text_status == "unreadable"


@pytest.mark.anyio
async def test_slow_extraction_is_stopped():
    job, _ = await fetch(pdf_timeout=0.0001)
    assert job.text_status == "unreadable"


@pytest.mark.anyio
async def test_cancellation_announcement_is_cancelled():
    job, _ = await fetch(2)
    assert job.cancelled
    assert job.job_type is None
    assert job.positions[0].count is None


@pytest.mark.anyio
@pytest.mark.parametrize("status", [404, 200])
async def test_html_instead_of_the_announcement_raises_changed(status):
    with pytest.raises(SourceError) as caught:
        await fetch(detail=b"<html><body>Sayfa bulunamadi</body></html>", status=status)
    assert caught.value.kind == "changed"


@pytest.mark.anyio
async def test_home_page_without_announcements_raises_changed():
    with pytest.raises(SourceError) as caught:
        await listed(home="<html><body><h1>Bakım çalışması</h1></body></html>")
    assert caught.value.kind == "changed"


@pytest.mark.parametrize(
    ("institution", "provinces", "districts"),
    [
        ("ORDU ÜNİVERSİTESİ", {"Ordu"}, set()),
        ("ÇANAKKALE ONSEKİZ MART ÜNİVERSİTESİ", {"Çanakkale"}, set()),
        ("İZMİR YÜKSEK TEKNOLOJİ ENSTİTÜSÜ", {"İzmir"}, set()),
        ("VAN VALİLİĞİ", {"Van"}, set()),
        ("T.C. BATMAN BELEDİYE BAŞKANLIĞI", {"Batman"}, set()),
        ("KONYA BÜYÜKŞEHİR BELEDİYE BAŞKANLIĞI", {"Konya"}, set()),
        ("DİKİLİ (İZMİR) BELEDİYE BAŞKANLIĞI", {"İzmir"}, {"Dikili"}),
        ("BARTIN İL ÖZEL İDARESİ", {"Bartın"}, set()),
        ("İSTANBUL SU VE KANALİZASYON İDARESİ GENEL MÜDÜRLÜĞÜ", {"İstanbul"}, set()),
        ("AFYON KOCATEPE ÜNİVERSİTESİ", {"Afyonkarahisar"}, set()),
    ],
)
def test_province_from_a_clear_place_use(institution, provinces, districts):
    places = infer_places(institution, "3 MEMUR ALACAK")
    assert (places.provinces, places.districts, places.unknown) == (provinces, districts, False)


@pytest.mark.parametrize(
    "institution",
    [
        "HAVA KUVVETLERİ ORDU KOMUTANLIĞI",
        "MİLLİ SAVUNMA BAKANLIĞI",
        "KARS PEYNİRİ ENSTİTÜSÜ",
        "ORDU YARDIMLAŞMA KURUMU",
        "GEBZE TEKNİK ÜNİVERSİTESİ",
        "MUDURNU BELEDİYE BAŞKANLIĞI",
        "TÜRKİYE ULUSLARARASI İSLAM, BİLİM VE TEKNOLOJİ ÜNİVERSİTESİ",
        "İPEKYOLU KALKINMA AJANSI",
    ],
)
def test_province_word_without_a_clear_place_use_is_unknown(institution):
    places = infer_places(institution, "VAN VE KARS İÇİN ORDU PERSONELİ")
    assert places.unknown and not places.provinces and not places.nationwide


def test_province_in_the_title_counts_when_clear():
    places = infer_places("SAĞLIK BAKANLIĞI", "RİZE VALİLİĞİ 2 MEMUR ALACAK")
    assert places.provinces == {"Rize"}


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("10 SüREKLİ İŞÇİ ALACAK", JobType.surekli_isci),
        ("5 GEÇİCİ İŞÇİ ALACAK", JobType.gecici_isci),
        ("5 İŞÇİ ALACAK", JobType.isci),
        ("3 MEMUR ALACAK", JobType.memur),
        ("31 ZABITA MEMURU ALACAK", JobType.memur),
        ("2 SÖZLEŞMELİ PERSONEL ALACAK", JobType.sozlesmeli),
        ("23 ÖĞRETİM ÜYESİ ALACAK", JobType.akademik),
        ("1 ARAŞTIRMA GÖREVLİSİ ALACAK", JobType.akademik),
        ("2026 YILI SÖZLEŞMELİ ER TEMİNİ", JobType.askeri),
        ("PİLOT SINIFI MUVAZZAF SUBAY ADAYI TEMİNİ", JobType.askeri),
        ("8 MÜFETTİŞ YARDIMCISI ALACAK", None),
        ("MEMUR VE SÖZLEŞMELİ PERSONEL ALACAK", None),
        ("SÜRE UZATIM İLANI", None),
    ],
)
def test_job_type_only_when_the_title_says_it(title, expected):
    assert job_type_from_title(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("30 ÇEVRE UZMANI YARDIMCISI ALACAK", 30),
        ("1  ALACAK", 1),
        ("5 ADET ÖĞRETİM ÜYESİ ALACAK", 5),
        ("02.12.2026 TARİH VE 33448 SAYILI İLAN İPTALİ", None),
        ("2026 YILI UZMAN ERBAŞ TEMİNİ", None),
        ("ÖĞRETİM ÜYESİ ALIMI İLANI", None),
    ],
)
def test_count_only_when_the_title_starts_with_it(title, expected):
    assert stated_count(title) == expected
