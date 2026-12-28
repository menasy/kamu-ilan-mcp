"""The list a person reads: its exact shape, and no words from inside the program."""

import re
from datetime import date, datetime, time

import pytest

from kamu_ilan_mcp.fitting import missing_documents
from kamu_ilan_mcp.models import (
    ISTANBUL,
    AlesScore,
    ApplicationMethod,
    Education,
    EducationLevel,
    Filter,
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


APPLIED = Education(
    level=EducationLevel.lisans,
    department="Yönetim Bilişim Sistemleri",
    faculty="Uygulamalı Bilimler",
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
        "| # | İş | Kurum | Yer | Kişi | Son gün | Durum |\n"
        "|---|---|---|---|---|---|---|\n"
        "| 1 | [Bilişim Personeli](https://kamuik.com/x) | Doğa Koruma ve Milli Parklar | "
        "Ankara | 8 | bugün 23:59 | 🟡 Resmî ilandan kontrol et |\n"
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


def _keys(result):
    return [i.job.primary.source_key for g in result.groups for i in g.items]


def _cleaning_and_driving(store):
    jobs = [
        _job("temizlik", "Temizlik Görevlisi", "A", education=EducationLevel.lise),
        _job(
            "surucu",
            "Büro Personeli",
            "B",
            text="1. En az (B) sınıfı sürücü belgesine sahip olmak.\n"
            "2. Bilgisayar işletmenliği sertifikasına sahip olmak.",
        ),
        _job(
            "tercih",
            "Memur",
            "C",
            text="1. Sürücü belgesine sahip olmak tercih sebebidir.\n"
            "2. Sağlık raporu ve adli sicil belgesi teslim edilecektir.\n"
            "3. İktisat bölümü mezunu olmak veya muhasebe sertifikasına sahip olmak.",
        ),
    ]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)


def test_preferred_alternative_and_collected_papers_leave_nobody_out(store):
    _cleaning_and_driving(store)
    assert _keys(search(store, [], NOW)) == ["tercih"]


def test_the_work_a_search_names_is_listed_whatever_its_level(store):
    _cleaning_and_driving(store)
    named = [Filter(field="occupation", values=["temizlik"])]
    assert _keys(search(store, [], NOW, temporary_filters=named)) == ["temizlik"]


def test_a_recorded_licence_and_certificate_bring_the_ads_back(store):
    _cleaning_and_driving(store)
    profile = store.get_profile()
    store.save_profile(
        profile.model_copy(
            update={"driving_licences": ["B"], "certificates": ["Bilgisayar işletmenliği"]}
        )
    )
    assert "surucu" in _keys(search(store, [], NOW))


def test_unchecked_ads_are_five_at_most_and_counts_cover_the_rest(store):
    unsaid = [_job(f"k{n}", "Personel", f"{n} Kurumu") for n in range(8)]
    other = [_job("d", "Personel", "D", licences=["B"])]
    store.upsert_jobs(SourceName.kariyer_kapisi, unsaid + other, False, NOW)
    result = search(store, [], NOW)
    items = [i for g in result.groups for i in g.items]
    assert len(items) == 5 and all(i.undecided for i in items) and result.has_more
    assert result.total + sum(result.dropped.values()) == 9
    assert result.dropped == {"document": 1}


def test_more_than_five_fitting_ads_come_in_pages_of_five(store):
    mine = ["Yönetim Bilişim Sistemleri"]
    jobs = [_job(f"k{n}", "Uzman", f"{n} Kurumu", departments=mine) for n in range(7)]
    for job in jobs:
        job.source = SourceName.kamu_ik
    store.upsert_jobs(SourceName.kamu_ik, jobs, False, NOW)
    first = search(store, [], NOW)
    assert len(_keys(first)) == 5 and first.next_offset == 5
    assert len(_keys(search(store, [], NOW, offset=5))) == 2


def test_a_level_written_as_a_field_of_the_ad_is_read(store):
    text = "1. İlan No: 1 Pozisyon: Destek Mezuniyet: Ortaöğretim (Lise ve dengi) mezunu olmak."
    store.upsert_jobs(
        SourceName.kariyer_kapisi,
        [_job("lise", "Destek Personeli", "A", text=text)],
        False,
        NOW,
    )
    result = search(store, [], NOW)
    assert _keys(result) == [] and result.dropped == {"level": 1}


def test_rows_that_differ_only_in_brackets_share_one_short_name(store):
    titles = ["Komiser Yardımcısı (A Grubu)", "Komiser Yardımcısı (B Grubu)"]
    job = _job("komiser", titles[0], "Emniyet Genel Müdürlüğü")
    second = job.positions[0].model_copy(update={"id": position_id(job.id, 2), "title": titles[1]})
    job = job.model_copy(update={"title": ", ".join(titles), "positions": [*job.positions, second]})
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    text = render_search(search_output(search(store, [], NOW), NOW))
    assert "| 1 | [Komiser Yardımcısı](" in text.partition(ASSISTANT_ONLY)[0]


def test_ads_still_to_be_read_are_named_even_beyond_the_page(store):
    soon = datetime.combine(date(2027, 1, 2), time(17, 0), ISTANBUL)
    bare = [_job(f"k{n}", "Personel", f"{n} Kurumu", closes=soon) for n in range(5)]
    later = _job("oku", "Personel", "Z Kurumu", text="1. Takım çalışmasına yatkın olmak.")
    store.upsert_jobs(SourceName.kariyer_kapisi, [*bare, later], False, NOW)
    result = search(store, [], NOW)
    assert "oku" not in _keys(result)
    assert [ident for ident, _ in result.to_read] == [later.positions[0].id]


def _many(store):
    mine = ["Yönetim Bilişim Sistemleri"]
    fitting = [_job(f"f{n}", "Uzman", f"F{n} Kurumu", departments=mine) for n in range(12)]
    unsure = [_job(f"u{n}", "Personel", f"U{n} Kurumu") for n in range(9)]
    for job in fitting:
        job.source = SourceName.kamu_ik
    store.upsert_jobs(SourceName.kamu_ik, fitting, False, NOW)
    store.upsert_jobs(SourceName.kariyer_kapisi, unsure, False, NOW)


def test_every_counted_ad_is_reached_by_following_the_offsets(store):
    _many(store)
    walked, offset = [], 0
    while offset is not None:
        result = search(store, [], NOW, offset=offset)
        page = _keys(result)
        assert 0 < len(page) <= 5 and result.total == 21
        text = render_search(search_output(result, NOW)).split(ASSISTANT_ONLY)[0]
        numbers = range(offset + 1, offset + len(page) + 1)
        assert all(f"**{n}. " in text or f"| {n} |" in text for n in numbers)
        walked += page
        offset = result.next_offset
    assert len(walked) == len(set(walked)) == 21


def test_every_counted_ad_is_reached_by_marking_them_seen(store):
    _many(store)
    walked = []
    while page := [i for g in search(store, [], NOW, only_new=True).groups for i in g.items]:
        walked += [i.job.primary.source_key for i in page]
        store.mark_seen([i.job.id for i in page], NOW)
    assert len(walked) == len(set(walked)) == 21


def test_past_the_end_says_there_is_no_more(store):
    _many(store)
    text = render_search(search_output(search(store, [], NOW, offset=25), NOW))
    assert "arası" not in text and "açık ilan bulunamadı" not in text
    assert "Listenin sonu" in text.split(ASSISTANT_ONLY)[0]


def test_what_is_left_is_said_in_one_sentence(store):
    _many(store)
    soon = _job("t", "Uzman", "T Kurumu", departments=["Yönetim Bilişim Sistemleri"])
    soon = soon.model_copy(update={"closes_at": None})
    soon.source = SourceName.sbb
    store.upsert_jobs(SourceName.sbb, [soon], False, NOW)
    text = _shown(store)
    assert "16 ilan daha var, ayrıca son günü okunamayan 1 ilan var. İstersen gösteririm." in text


RESERVED = {
    "engelli": "BEDEN İŞÇİSİ (TEMİZLİK)- ENGELLİ İŞÇİ",
    "hukumlu": "Büro İşçisi (Eski Hükümlü)",
    "teror": "Büro Personeli - Terör Mağduru",
    "sehit": "Şehit ve Gazi Yakını Memur",
}
SERVING = {
    "yasli": "Temizlik Görevlisi (Yaşlı, Engelli)",
    "bakim": "Engelli Bakım Personeli",
}


def _quota_jobs(store):
    mine = ["Yönetim Bilişim Sistemleri"]
    jobs = [
        _job(key, title, f"{key} Kurumu", departments=mine)
        for key, title in (RESERVED | SERVING).items()
    ]
    jobs.append(_job("alan", "Uzman", "Alan Kurumu", departments=mine, quota_type="engelli"))
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)


def test_posts_reserved_for_a_status_the_profile_does_not_state_are_left_out(store):
    _quota_jobs(store)
    result = search(store, [], NOW, limit=30)
    assert sorted(_keys(result)) == ["bakim", "yasli"]
    assert result.dropped == {"quota": 5}
    assert "5 özel kontenjan" in _shown(store)
    assert len(_keys(search(store, [], NOW, section="not_eligible", limit=30))) == 5


def test_a_stated_status_brings_its_reserved_posts_back(store):
    _quota_jobs(store)
    store.save_profile(store.get_profile().model_copy(update={"disability": True}))
    keys = _keys(search(store, [], NOW, limit=30))
    assert {"engelli", "alan"} <= set(keys) and "hukumlu" not in keys and "teror" not in keys


def test_the_closing_line_names_the_document_that_alone_keeps_ads_out(store):
    mine = ["Yönetim Bilişim Sistemleri"]
    jobs = [
        _job("b1", "Memur", "B1", departments=mine, licences=["B"]),
        _job("b2", "Memur", "B2", departments=mine, licences=["B"]),
        _job("d1", "Uzman", "D1", departments=mine, experience_required=True),
        _job("two", "Uzman", "T", departments=mine, licences=["B"], experience_required=True),
        _job("alan", "Uzman", "A", departments=["İnşaat Mühendisliği"], licences=["B"]),
        _job("k", "Uzman", "K", departments=mine, text="1. SRC belgesine sahip olmak."),
    ]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)
    text = _shown(store)
    assert (
        "Görmek istersen söyle. B ehliyetin varsa yaz: 2 ilan daha çıkar; "
        "iş deneyimin varsa yaz: 1 ilan daha çıkar." in text
    )
    assert "sertifikan" not in text  # two at most
    assert not _keys(search(store, [], NOW))


def test_a_row_of_another_source_is_not_judged_by_the_whole_announcement():
    whole = _job("tablo", "Memur", "Belediye", text="1. SRC belgesine sahip olmak.")
    row = whole.positions[0].model_copy(update={"id": "kamu_ik:satir#16"})
    assert not missing_documents(whole, row, Profile())
    assert missing_documents(whole, whole.positions[0], Profile()) == {"istenen sertifikan"}


def test_a_serving_title_is_not_reserved_by_a_guess_of_the_index(store):
    mine = ["Yönetim Bilişim Sistemleri"]
    job = _job("d", "Temizlik Görevlisi (Yaşlı, Engelli)", "SYDV", departments=mine,
               quota_type="engelli")  # fmt: skip
    job.source = SourceName.kamu_ik
    store.upsert_jobs(SourceName.kamu_ik, [job], False, NOW)
    assert _keys(search(store, [], NOW)) == ["d"]


def test_a_word_search_does_not_bring_every_row_of_an_ad_that_mentions_it(store):
    general = "Temizlik görevini yapmasına engel hastalığı bulunmamak."
    mine = ["Yönetim Bilişim Sistemleri"]
    office = _job("buro", "Büro Personeli", "A", departments=mine, text=general)
    rows = [office.positions[0], office.positions[0].model_copy(
        update={"id": position_id(office.id, 2), "title": "Arşiv Uzmanı"})]  # fmt: skip
    office = office.model_copy(update={"positions": rows})
    clean = _job("temiz", "Temizlik İşçisi", "B")
    store.upsert_jobs(SourceName.kariyer_kapisi, [office, clean], False, NOW)
    word = [Filter(field="text", values=["temizlik"])]
    assert _keys(search(store, [], NOW, temporary_filters=word)) == ["temiz"]
    without = [Filter(field="text", values=["temizlik"], effect="exclude")]
    assert _keys(search(store, [], NOW, temporary_filters=without)) == []


HEADER = "| # | İş | Kurum | Yer | Kişi | Son gün | Durum |\n|---|---|---|---|---|---|---|\n"
NOTE = "Kamu İK resmî kaynak değil; başvurmadan önce resmî ilanı bul."


def _one(store, **changes):
    job = _job(
        "b",
        "Büro Personeli",
        "Susuz Belediyesi",
        source=SourceName.kamu_ik,
        closes=datetime(2026, 12, 28, 13, 0, tzinfo=ISTANBUL),
        count=2,
        departments=["Yönetim Bilişim Sistemleri"],
    )
    job = job.model_copy(update={"official_url": "https://kamuik.com/x", **changes})
    store.upsert_jobs(SourceName.kamu_ik, [job], False, NOW)


def _view(store, view):
    out = search_output(search(store, [], NOW), NOW).model_copy(update={"view": view})
    return render_search(out).split(ASSISTANT_ONLY)[0].strip()


def test_the_three_shapes_look_exactly_like_this(store):
    _one(store)
    assert _view(store, "table") == (
        HEADER + "| 1 | [Büro Personeli](https://kamuik.com/x) | Susuz Belediyesi | Ankara | 2 "
        "| bugün 13:00 | 🟡 Resmî ilandan kontrol et |\n\n" + NOTE
    )
    assert _view(store, "lines") == (
        "1. [Büro Personeli](https://kamuik.com/x) — Susuz Belediyesi · Ankara · "
        "son gün bugün 13:00 · 🟡 Resmî ilandan kontrol et\n\n" + NOTE
    )
    assert _view(store, "cards") == (
        "**1. Büro Personeli** · Susuz Belediyesi\n"
        "Ankara · 2 kişi · Son gün: **bugün 13:00**\n"
        "🟡 Kontrol et: şartları resmî ilandan kontrol et · "
        "[Kamu İK'da aç](https://kamuik.com/x)\n\n" + NOTE
    )
    assert search_output(search(store, [], NOW), NOW).view == "table"


@pytest.mark.parametrize("view", ["table", "lines", "cards"])
def test_an_ad_cannot_break_a_list_or_put_a_link_in_it(store, view):
    hostile = "A | B\n| [tık](https://evil.example) <br>"
    job = _job("h", hostile, hostile, departments=["Yönetim Bilişim Sistemleri"])
    job = job.model_copy(
        update={"official_url": "https://kariyerkapisi.gov.tr/x) [x](https://evil.example"}
    )
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    shown = _view(store, view)
    assert "[tık]" not in shown and "](https://evil" not in shown and "<br>" not in shown
    assert "bağlantı yok" in shown or view != "cards"
    assert "[x]" not in shown
    if view == "table":
        assert len(shown.splitlines()) == 3
        assert all(line.count("|") == 8 for line in shown.splitlines())


def test_a_saved_shape_is_one_persons_own(store):
    store.rename_person(store.people()[0].id, "Yusuf")
    first = store.people()[0]
    second = store.add_person("Mehmet")
    mine, other = store.for_person(first.id), store.for_person(second.id)
    mine.set_list_view("cards")
    assert (mine.list_view(), other.list_view()) == ("cards", None)
    mine.delete_user_data()
    assert other.list_view() is None


@pytest.mark.parametrize(
    ("written", "shown"),
    [
        ("İPEKYOLU KALKINMA AJANSI (İKA)", "İpekyolu Kalkınma Ajansı (İKA)"),
        ("YURT DIŞINA GÖNDERİLECEK SPK PERSONELİ", "Yurt Dışına Gönderilecek SPK Personeli"),
    ],
)
def test_abbreviations_stay_in_capitals(written, shown):
    assert cased(written) == shown


@pytest.mark.parametrize("level", [EducationLevel.yuksek_lisans, EducationLevel.doktora])
def test_a_postgraduate_still_gets_the_lisans_ads(store, level):
    studied = Education(level=level, department="Yönetim Bilişim Sistemleri")
    store.save_profile(store.get_profile().model_copy(update={"educations": [studied]}))
    jobs = [
        _job("lisans", "Memur", "A Belediyesi", education=EducationLevel.lisans),
        _job("lise", "Memur", "B Belediyesi", education=EducationLevel.lise),
    ]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)
    shown = _shown(store)
    assert "A Belediyesi" in shown and "B Belediyesi" not in shown


@pytest.mark.parametrize(
    "title",
    [
        "En Az Dört Yıl Süreli Fakülte veya Yüksekokul Mezunlarından Personel",
        "En az 4 yıllık fakülte mezunu personel",
    ],
)
def test_a_four_year_faculty_in_a_title_is_a_lisans_ad(store, title):
    studied = Education(level=EducationLevel.onlisans, department="Büro Yönetimi")
    store.save_profile(store.get_profile().model_copy(update={"educations": [studied]}))
    job = _job("d", title, "Milli Savunma Bakanlığı", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    result = search(store, [], NOW)
    assert result.total == 0 and result.dropped == {"level": 1}


@pytest.mark.parametrize(
    "title",
    [
        "Komiser Yardımcısı (Siyasal Bilgiler/İktisadi ve İdari Bilimler Fakültesi)",
        "Vergi Müfettiş Yardımcılığı Giriş Sınavı (HUKUK-İİBF)",
        "Müfettiş Yardımcılığı (Hukuk Fakültesi - 15 Kontenjan)",
    ],
)
def test_a_faculty_named_in_a_title_sets_the_ad_apart(store, title):
    store.save_profile(store.get_profile().model_copy(update={"educations": [APPLIED]}))
    job = _job("f", title, "Emniyet", source=SourceName.kamu_ik, departments=[])
    store.upsert_jobs(SourceName.kamu_ik, [job], False, NOW)
    result = search(store, [], NOW)
    assert result.total == 0 and result.faculty_apart == 1
    assert result.not_eligible_hidden == 0 and result.dropped == {}


@pytest.mark.parametrize("title", ["Uzman (Diğer Fakülteler/Bölümler)", "Uzman (İktisat)"])
def test_a_title_that_names_no_faculty_limit_stays(store, title):
    store.save_profile(store.get_profile().model_copy(update={"educations": [APPLIED]}))
    job = _job("g", title, "Emniyet", source=SourceName.kamu_ik, departments=[])
    store.upsert_jobs(SourceName.kamu_ik, [job], False, NOW)
    assert search(store, [], NOW).total == 1


@pytest.mark.parametrize(
    "title",
    [
        "Kafkas Üniversitesi Düzeltme İlanı",
        "İPTAL İLANI",
        "1 Araştırma Görevlisi İlanı İptal Edildi",
        "Memur Alımı Sınav Sonuç Duyurusu",
        "Sözleşmeli Personel Alımı Sonuçları Açıklandı",
        "Memur Alımı İlanına İlişkin Zeyilname",
    ],
)
def test_a_notice_is_not_an_ad(store, title):
    job = _job("n", title, "Kafkas Üniversitesi", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    result = search(store, [], NOW)
    assert result.total == 0 and result.dropped == {"notice": 1}
    assert "1 düzeltme, sonuç, iptal veya kurum içi duyurusu" in _shown(store)
    assert search(store, [], NOW, section="notices").total == 1


@pytest.mark.parametrize(
    "title", ["Sonuç Odaklı Proje Uzmanı", "İptal Edilen Memur Kadrosu İçin Yeniden Alım"]
)
def test_an_ad_that_only_sounds_like_a_notice_stays(store, title):
    job = _job("n", title, "A Kurumu", departments=["Yönetim Bilişim Sistemleri"])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert search(store, [], NOW).total == 1


def test_inside_a_status_the_named_field_comes_first_and_bare_ads_last(store):
    ybs = "Yönetim Bilişim Sistemleri lisans programından mezun olmak."
    anyone = "Herhangi bir lisans programından mezun olmak."
    rows = [  # earliest deadline first, the reverse of the wanted order
        ("bare", "Personel A", "", []),
        ("unknown", "Personel B", "35 yaşını doldurmamış olmak.", []),
        ("any", "Personel C", anyone, []),
        ("named", "Personel D", ybs, []),
        ("listed", "Personel E", "", ["Yönetim Bilişim Sistemleri"]),
    ]
    jobs = [
        _job(
            key,
            title,
            "A Kurumu",
            text=text,
            departments=departments,
            closes=datetime(2027, 1, day, 17, 0, tzinfo=ISTANBUL),
        )
        for day, (key, title, text, departments) in enumerate(rows, 2)
    ]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)
    result = search(store, [], NOW, limit=30)
    order = [i.job.primary.title[-1] for g in result.groups for i in g.items if not i.undecided]
    every = [i.job.primary.title[-1] for g in result.groups for i in g.items]
    assert every.index("D") < every.index("C") and every.index("E") < every.index("C")
    assert every[-1] == "A", (every, order)


ACADEMIC = [
    "6 Öğretim Elemanı Alacak",
    "3 Öğretim Üyesi Alacak",
    "Araştırma Görevlisi",
    "Öğretim Görevlisi",
]


@pytest.mark.parametrize("title", ACADEMIC)
def test_academic_staff_posts_ask_ales_of_those_without_a_doctorate(store, title):
    job = _job("a", title, "Düzce Üniversitesi", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    result = search(store, [], NOW)
    if "Üyesi" in title:  # the doctorate is already asked of these
        assert result.total == 0
        return
    assert result.total == 0 and result.dropped == {"document": 1}
    named = [Filter(field="text", values=[title.split()[-1 if "Alacak" not in title else 1]])]
    assert search(store, [], NOW, temporary_filters=named).total == 1
    profile = store.get_profile()
    store.save_profile(profile.model_copy(update={"ales": [AlesScore(score=70)]}))
    assert search(store, [], NOW).total == 1
    doctor = Education(level=EducationLevel.doktora, department="Yönetim Bilişim Sistemleri")
    store.save_profile(profile.model_copy(update={"educations": [doctor]}))
    assert search(store, [], NOW).total == 1


@pytest.mark.parametrize(
    "title", ["2026/3 Dönem Sözleşmeli Er Temini", "Uzman Erbaş Temini (2026/5)"]
)
def test_enlisted_ranks_are_listed_below_the_lisans_only(store, title):
    job = _job("e", title, "Milli Savunma Bakanlığı", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    result = search(store, [], NOW)
    assert result.total == 0 and result.dropped == {"level": 1}
    named = [Filter(field="text", values=["temini"])]
    assert search(store, [], NOW, temporary_filters=named).total == 1
    for level in (EducationLevel.lise, EducationLevel.onlisans):
        studied = Education(level=level, department="Büro Yönetimi")
        store.save_profile(store.get_profile().model_copy(update={"educations": [studied]}))
        assert search(store, [], NOW).total == 1, level


def test_the_first_page_names_three_reasons_and_later_pages_none(store):
    left = [
        ("s", "Şoför", {"education": EducationLevel.lisans}),
        ("s2", "Şoför", {"education": EducationLevel.lisans}),
        ("s3", "Şoför", {"education": EducationLevel.lisans}),
        ("l", "Memur", {"education": EducationLevel.lise}),
        ("l2", "Memur", {"education": EducationLevel.lise}),
        ("b", "Uzman", {"departments": ["Gıda Mühendisliği"]}),
        ("b2", "Uzman", {"departments": ["Gıda Mühendisliği"]}),
        ("n", "Memur Alımı Düzeltme İlanı", {}),
    ]
    listed = [
        (f"k{n}", "Personel", {"departments": ["Yönetim Bilişim Sistemleri"]}) for n in range(8)
    ]
    jobs = [_job(key, title, f"{key} Kurumu", **more) for key, title, more in left + listed]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)
    out = render_search(search_output(search(store, [], NOW), NOW))
    person, _, assistant = out.partition(ASSISTANT_ONLY)
    assert (
        "Gösterilmeyen: 3 belge/ehliyet, 2 başka bölüm, 2 öğrenim düzeyi, diğer 1. "
        "Görmek istersen söyle." in person
    )
    assert "1 düzeltme, sonuç, iptal veya kurum içi duyurusu" in assistant
    later = render_search(search_output(search(store, [], NOW, offset=5), NOW))
    under = later.partition(ASSISTANT_ONLY)[0].strip().split("\n\n")[1:]
    assert not any("Gösterilmeyen" in x or "varsa yaz" in x or "SBB" in x for x in under)
    last = render_search(search_output(search(store, [], NOW, offset=2), NOW))
    assert "1 ilan daha var. İstersen gösteririm." in last.partition(ASSISTANT_ONLY)[0]


def test_the_undecided_group_is_headed_by_what_it_asks_of_the_person(store):
    job = _job("u", "Personel", "A Kurumu", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert _shown(store).startswith("Kontrol etmen gerekenler:")


@pytest.mark.parametrize(
    ("text", "listed"),
    [
        ("ALES PUAN BARAJI\n\nALES ve Yabancı Dil Sonuç Belgesi (Bilgisayar çıktısı)", 0),
        ("Doktora mezunlarında ALES şartı aranmaz.", 0),
        ("Bu kadro için ALES şartı aranmaz.", 1),
    ],
)
def test_only_a_plain_waiver_frees_an_academic_post_from_ales(store, text, listed):
    title = "6 Öğretim Elemanı Alacak"
    job = _job("a", title, "Düzce Üniversitesi", departments=[], text=text)
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert search(store, [], NOW).total == listed


TRADES = [  # title, the programme it belongs to
    ("İnşaat Direktörü", "İnşaat Mühendisliği"),
    ("Araç Tamir Bakım ve Onarımcısı", "Otomotiv Teknolojisi"),
    ("Çocuk Gelişimi ve Eğitimi Elemanı", "Çocuk Gelişimi"),
    ("Mali Müşavir", "Muhasebe"),
    ("BİYOLOG", "Biyoloji"),
    ("Elektrik Ustası", "Elektrik"),
]


@pytest.mark.parametrize(("title", "programme"), TRADES)
def test_another_trade_is_left_out_until_searched_or_studied(store, title, programme):
    job = _job("t", title, "A Belediyesi", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert search(store, [], NOW).total == 0
    named = [Filter(field="text", values=[title.split()[0]])]
    found = search(store, [], NOW, temporary_filters=named)
    if title != "Mali Müşavir":  # the licence is still asked
        assert found.total == 1
    studied = Education(level=EducationLevel.lisans, department=programme)
    profile = store.get_profile().model_copy(
        update={"educations": [studied], "certificates": ["SMMM ruhsatı"]}
    )
    store.save_profile(profile)
    assert search(store, [], NOW).total == 1


@pytest.mark.parametrize(
    "title", ["Büro Personeli", "Mali Hizmetler Uzman Yardımcısı", "Sözleşmeli Personel"]
)
def test_an_office_title_stays(store, title):
    job = _job("o", title, "A Belediyesi", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert search(store, [], NOW).total == 1


@pytest.mark.parametrize("title", ["Çaycı", "Kahvaltı Hazırlama Elemanı"])
def test_kitchen_and_tea_work_is_below_a_degree(store, title):
    job = _job("c", title, "A Belediyesi", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert search(store, [], NOW).dropped == {"level": 1}


def test_a_safety_specialist_needs_the_certificate(store):
    job = _job("i", "A Sınıfı İş Güvenlik Uzmanı", "A Belediyesi", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert search(store, [], NOW).dropped == {"document": 1}
    held = store.get_profile().model_copy(
        update={"certificates": ["A sınıfı iş güvenliği uzmanlığı belgesi"]}
    )
    store.save_profile(held)
    assert search(store, [], NOW).total == 1


def test_a_cook_with_the_programme_keeps_a_cooks_ad(store):
    studied = Education(level=EducationLevel.onlisans, department="Aşçılık")
    store.save_profile(store.get_profile().model_copy(update={"educations": [studied]}))
    job = _job("a", "Destek Personeli (Aşçı)", "Devlet Arşivleri", departments=[])
    store.upsert_jobs(SourceName.kariyer_kapisi, [job], False, NOW)
    assert search(store, [], NOW).total == 1


INSTITUTION = "Sağlık Bakanlığı - Hudut Sağlık Genel Müdürlüğü"


def _placement(store, twin_levels):
    ad = _job("p", "Hudut Sağlık ÖSYM Merkezi Yerleştirme Duyurusu", "Sağlık Bakanlığı")
    ad = ad.model_copy(update={"application_methods": [ApplicationMethod.osym]})
    ad.positions[0].structured = PositionDetails()
    store.upsert_jobs(SourceName.kariyer_kapisi, [ad], False, NOW)
    twins = [
        _job(
            f"t{n}", title, INSTITUTION, source=SourceName.kamu_ik, education=level, departments=[]
        )
        for n, (title, level) in enumerate(
            zip(["Sağlık Memuru", "Tekniker"], twin_levels, strict=True)
        )
    ]
    store.upsert_jobs(SourceName.kamu_ik, twins, False, NOW)


def test_a_placement_whose_twins_are_all_below_a_degree_is_left_out(store):
    _placement(store, [EducationLevel.lise, EducationLevel.onlisans])
    result = search(store, [], NOW)
    assert not [i for g in result.groups for i in g.items if "ÖSYM" in i.job.primary.title]


def test_a_placement_of_unknown_level_is_listed_last(store):
    _placement(store, [None, None])
    other = _job("o", "Personel", "Z Kurumu", departments=[],
                 closes=datetime(2027, 1, 20, 17, 0, tzinfo=ISTANBUL))  # fmt: skip
    store.upsert_jobs(SourceName.kariyer_kapisi, [other], False, NOW)
    result = search(store, [], NOW, limit=30)
    titles = [i.job.primary.title for g in result.groups for i in g.items]
    assert "ÖSYM" in titles[-1] and len(titles) > 1, titles


def test_a_stated_hour_is_shown_when_the_sources_agree_on_the_day(store):
    day = date(2026, 12, 28)
    official = _job("h", "Komiser Yardımcısı", "Emniyet Genel Müdürlüğü", departments=[],
                    closes=datetime.combine(day, time(23, 59, 59), ISTANBUL), count=75)  # fmt: skip
    official = official.model_copy(update={"close_time_known": False})
    other = _job("k", "Komiser Yardımcısı", "Emniyet Genel Müdürlüğü", source=SourceName.kamu_ik,
                 departments=[], count=75,
                 closes=datetime.combine(day, time(17, 0), ISTANBUL))  # fmt: skip
    store.upsert_jobs(SourceName.kariyer_kapisi, [official], False, NOW)
    store.upsert_jobs(SourceName.kamu_ik, [other], False, NOW)
    assert "| bugün 17:00 |" in _shown(store)


def test_a_call_to_send_ones_own_staff_abroad_is_a_notice(store):
    own = "Yetiştirilmek Amacıyla 2027 Yılında Yurt Dışına Gönderilecek SPK Personeli İlanı"
    open_ad = "Yurt Dışı Teşkilatı Sözleşmeli Personel Alımı"
    jobs = [_job("o", own, "Sermaye Piyasası Kurulu"), _job("y", open_ad, "Ticaret Bakanlığı")]
    store.upsert_jobs(SourceName.kariyer_kapisi, jobs, False, NOW)
    result = search(store, [], NOW)
    titles = [i.job.primary.title for g in result.groups for i in g.items]
    assert titles == [open_ad]
    assert "1 düzeltme, sonuç, iptal veya kurum içi duyurusu" in _shown(store)


def test_a_passed_hour_known_from_one_source_ends_the_ad(store):
    day = date(2026, 12, 28)
    official = _job("h", "Komiser Yardımcısı", "Emniyet Genel Müdürlüğü", departments=[],
                    closes=datetime.combine(day, time(23, 59, 59), ISTANBUL), count=75)  # fmt: skip
    official = official.model_copy(update={"close_time_known": False})
    other = _job("k", "Komiser Yardımcısı", "Emniyet Genel Müdürlüğü", source=SourceName.kamu_ik,
                 departments=[], count=75,
                 closes=datetime.combine(day, time(17, 0), ISTANBUL))  # fmt: skip
    store.upsert_jobs(SourceName.kariyer_kapisi, [official], False, NOW)
    store.upsert_jobs(SourceName.kamu_ik, [other], False, NOW)
    for hour, listed in ((16, 1), (18, 0)):
        result = search(store, [], datetime(2026, 12, 28, hour, tzinfo=ISTANBUL))
        assert sum(len(g.items) for g in result.groups) == listed, hour
