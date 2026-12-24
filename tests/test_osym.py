"""The ÖSYM central-placement source, offline."""

from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from kamu_ilan_mcp.codes import read_grid
from kamu_ilan_mcp.http import PoliteClient
from kamu_ilan_mcp.models import ISTANBUL, EducationLevel, JobType, SourceName
from kamu_ilan_mcp.sources.base import SourceError
from kamu_ilan_mcp.sources.osym import OSYM, table_rows
from kamu_ilan_mcp.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLES = Path(__file__).parents[1] / "plans" / "samples" / "osym"
OPEN = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)
CLOSED = datetime(2026, 12, 25, 0, 0, tzinfo=ISTANBUL)

pytestmark = pytest.mark.anyio

ROUND = "/kpss-20262-bazi-kurumlar-tercih-kilavuzu-ve-tablolar"
DATES = "/kpss-20262-bazi-kurumlar-adaylardan-tercih-alinmasi"


def item(href: str, title: str) -> str:
    return f'<a class="duyuru-list-item" href="{href}" title="{title}">{title}</a>'


LISTING = "<html><body>" + "".join(
    [
        item(
            DATES,
            "KPSS-2026/2: Bazı Kamu Kurum ve Kuruluşlarının Kadro ve Pozisyonlarına "
            "Yerleştirme Yapmak İçin Adaylardan Tercih Alınması",
        ),
        item(
            ROUND,
            "KPSS-2026/2: Bazı Kamu Kurum ve Kuruluşlarının Kadro ve Pozisyonlarına "
            "Yerleştirme Yapmak İçin Tercih Kılavuzu ve Tablolar",
        ),
        item(
            "/eski",
            "KPSS-2026/1: Bazı Kamu Kurum ve Kuruluşlarının Kadro ve Pozisyonlarına "
            "Yerleştirme Yapmak İçin Tercih Kılavuzu ve Tablolar",
        ),
    ]
)
DATES_PAGE = (
    "<html><body><div class='icerikDiv'><p>Tercih işlemleri 17 Aralık 2026 tarihinde saat "
    "14.45’te başlayacak ve 24 Aralık 2026 tarihinde saat 23.59'da sona erecektir.</p></div>"
)
HOST = "https://dokuman.osym.gov.tr/web/2026/12/"
DOCUMENTS = {
    "genel": "Genel Bilgiler",
    "t1": "TABLO-1. Ortaöğretim Mezunlarının Tercihleri",
    "t2": "TABLO-2. Ön Lisans Mezunlarının Tercihleri",
    "t3": "TABLO-3. Lisans Mezunlarının Tercihleri",
    "ozel": "Özel Koşullar",
    "lise": "Ortaöğretim Mezunları İçin Nitelik Kodları",
    "onlisans": "Ön Lisans Mezunları İçin Nitelik Kodları",
    "lisans": "Lisans Mezunları İçin Nitelik Kodları",
}
ROUND_PAGE = "<html><body>" + "".join(
    f'<a href="{HOST}{name}.pdf">{title}</a>' for name, title in DOCUMENTS.items()
)


class Site:
    """The fixtures stand for every table and code list; requests are counted."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(path)
        if self.status != 200:
            return httpx.Response(self.status)
        pages = {"/SinavGrubu/Index/3": LISTING, ROUND: ROUND_PAGE, DATES: DATES_PAGE}
        if path in pages:
            return httpx.Response(200, html=pages[path])
        name = path.rsplit("/", 1)[1].removesuffix(".pdf")
        files = {"t1": "osym_table", "t2": "osym_table", "t3": "osym_table"}
        files |= {"lisans": "osym_codes_lisans", "onlisans": "osym_codes_lisans"}
        fixture = files.get(name, "osym_codes_lise")
        return httpx.Response(200, content=(FIXTURES / f"{fixture}.pdf").read_bytes())

    def documents(self) -> int:
        return sum(path.endswith(".pdf") for path in self.asked)


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture
def store(tmp_path: Path):
    store = Store(tmp_path / "kamu.sqlite3")
    yield store
    store.close()


def source(site: Site, store: Store, now: datetime = OPEN) -> OSYM:
    client = PoliteClient(transport=httpx.MockTransport(site), sleep=no_sleep)
    return OSYM(client, store, clock=lambda: now)


async def read_all(osym: OSYM, store: Store) -> None:
    for ref in await osym.list_refs():
        job = await osym.fetch(ref)
        store.upsert_jobs(SourceName.osym, [job], False, OPEN)


async def test_one_job_per_institution_with_a_position_per_row(store: Store) -> None:
    site = Site()
    osym = source(site, store)
    await read_all(osym, store)
    jobs = {job.institution: job for job in store.list_jobs()}
    afad = jobs["AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI"]
    assert afad.code_round == "KPSS-2026/2"
    assert afad.closes_at == datetime(2026, 12, 24, 23, 59, tzinfo=ISTANBUL)
    assert afad.close_time_known
    assert afad.opens_at == datetime(2026, 12, 17, 14, 45, tzinfo=ISTANBUL)
    assert afad.official_url == f"https://osym.gov.tr{ROUND}"
    assert afad.job_type == JobType.memur
    first = next(p for p in afad.positions if p.osym_code == "302010101")
    assert (first.title, first.count, first.codes) == ("ENFORMASYON MEMURU", 1, ["4700"])
    assert first.places.provinces == {"Bartın"}
    assert first.places.districts == {"Merkez"}
    assert first.structured.education is not None
    assert [c.id for c in first.clauses] == ["k4700"]  # the code, for eligibility to read
    assert "4700" in first.clauses[0].text
    assert first.id.startswith(f"{afad.id}#")
    assert {p.structured.education for p in afad.positions} == {
        EducationLevel.lise,
        EducationLevel.onlisans,
        EducationLevel.lisans,
    }
    book = store.code_book()
    assert book is not None and book.round == "KPSS-2026/2"
    assert book.codes["4003"].programs == ["Türk Dili ve Edebiyatı"]
    assert book.codes["2003"].level == "ortaogretim"
    assert osym.rejected == 0


async def test_documents_are_read_again_only_when_the_links_change(store: Store) -> None:
    site = Site()
    await read_all(source(site, store), store)
    assert site.documents() == len(DOCUMENTS)
    again = source(site, store)  # a new process
    refs = await again.list_refs()
    assert {(await again.fetch(ref)).id for ref in refs} == {job.id for job in store.list_jobs()}
    assert site.documents() == len(DOCUMENTS)


async def test_a_half_stored_round_is_read_again(store: Store) -> None:
    site = Site()
    osym = source(site, store)
    refs = await osym.list_refs()
    store.upsert_jobs(SourceName.osym, [await osym.fetch(refs[0])], False, OPEN)
    assert len(await source(site, store).list_refs()) == len(refs)
    assert site.documents() == 2 * len(DOCUMENTS)


async def test_a_new_install_after_closing_gets_only_the_code_book_once(store: Store) -> None:
    site = Site()
    assert await source(site, store, CLOSED).list_refs() == []
    assert sorted(p.rsplit("/", 1)[1] for p in site.asked if p.endswith(".pdf")) == sorted(
        f"{name}.pdf" for name in DOCUMENTS if not name.startswith("t")
    )
    book = store.code_book()
    assert book is not None and book.round == "KPSS-2026/2"
    assert book.codes["4003"].programs == ["Türk Dili ve Edebiyatı"]
    site.asked.clear()
    assert await source(site, store, CLOSED).list_refs() == []
    assert site.asked == ["/SinavGrubu/Index/3", DATES]  # not even the round page
    assert store.list_jobs() == []


async def test_the_next_round_loads_in_full_after_a_closed_one(store: Store) -> None:
    site = Site()
    await source(site, store, CLOSED).list_refs()
    await read_all(source(site, store), store)
    assert store.list_jobs()


async def test_a_failing_code_document_is_named_and_keeps_what_is_stored(store: Store) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("lisans.pdf"):
            return httpx.Response(404)
        return Site()(request)

    client = PoliteClient(transport=httpx.MockTransport(broken), sleep=no_sleep)
    with pytest.raises(SourceError) as error:
        await OSYM(client, store, clock=lambda: CLOSED).list_refs()
    assert error.value.kind == "changed"
    assert error.value.message.startswith("ÖSYM nitelik kodu belgeleri okunamadı: ")
    assert store.code_book() is None


async def test_nothing_is_downloaded_after_closing_when_the_book_is_stored(store: Store) -> None:
    site = Site()
    await read_all(source(site, store), store)
    site.asked.clear()
    refs = await source(site, store, CLOSED).list_refs()
    assert {ref.key for ref in refs} == {job.source_key for job in store.list_jobs()}
    assert all(ref.closes < CLOSED.date() for ref in refs)  # type: ignore[attr-defined]
    assert site.documents() == 0


async def test_a_refused_request_is_a_blocked_source(store: Store) -> None:
    site = Site()
    site.status = 403
    with pytest.raises(SourceError) as error:
        await source(site, store).list_refs()
    assert error.value.kind == "blocked"
    assert len(site.asked) == 1


async def test_a_listing_without_a_round_is_a_changed_page(store: Store) -> None:
    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, html="<html><body>Bakım çalışması</body>")

    client = PoliteClient(transport=httpx.MockTransport(empty), sleep=no_sleep)
    with pytest.raises(SourceError) as error:
        await OSYM(client, store, clock=lambda: OPEN).list_refs()
    assert error.value.kind == "changed"


def test_a_row_that_cannot_be_read_is_counted_and_not_guessed() -> None:
    header = ["ÖSYM KODU", "KURUM ADI", "İSTİHDAM ŞEKLİ", "KADRO-ÜNVANI", "İL", "İLÇE"]
    header += ["ADET", "Nit1", "Nit2"]
    good = ["100000001", "KURUM", "MEMUR", "Memur", "ANKARA", "TÜM İLÇELER", "2", "2001", ""]
    bad = [
        ["10000000", *good[1:]],  # eight digits
        [*good[:6], "", *good[7:]],  # no count
        [*good[:7], "", ""],  # no code
        [*good[:7], "200", ""],  # not a code
    ]
    rows, rejected = table_rows([[["TABLO-1"], header, good, *bad]])
    assert [row.osym_code for row in rows] == ["100000001"]
    assert rows[0].district == ""
    assert rejected == 4


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="the real samples are not in the repository")
async def test_the_real_tables_have_every_row_post_and_code() -> None:
    expected = {
        "tablo-1ortaogretim-mezunlari.pdf": (184, 568),
        "tablo-2on-lisans-mezunlarini.pdf": (656, 1030),
        "tablo-3-lisans-mezunlarinin-.pdf": (982, 2180),
    }
    used: Counter[str] = Counter()
    seen: set[str] = set()
    for name, (count, posts) in expected.items():
        rows, rejected = table_rows(await read_grid((SAMPLES / name).read_bytes(), 120.0))
        assert (len(rows), sum(row.count for row in rows), rejected) == (count, posts, 0), name
        used.update(code for row in rows for code in row.codes)
        seen.update(row.osym_code for row in rows)
    assert len(seen) == 1822
    assert len(used) == 240
