import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from kamu_ilan_mcp.merge import (
    find_position,
    job_view,
    merge_jobs,
    merge_stored,
    notice_notes,
    resolve_id,
)
from kamu_ilan_mcp.models import (
    ISTANBUL,
    ApplicationMethod,
    Job,
    JobType,
    MergedJob,
    PlaceSet,
    Position,
    PositionDetails,
    SourceName,
    TrackState,
    job_id,
    position_id,
)
from kamu_ilan_mcp.store import Store

KK, SBB, KIK = SourceName.kariyer_kapisi, SourceName.sbb, SourceName.kamu_ik
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)


def at(day: int, hour: int = 23, minute: int = 59) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ISTANBUL)


def job(
    source: SourceName,
    key: str,
    institution: str,
    title: str,
    *,
    day: int | None = 31,
    count: int | None = None,
    positions: list[str] | None = None,
    provinces: tuple[str, ...] = (),
    published: int = 15,
    job_type: JobType | None = None,
    cancelled: bool = False,
    time_known: bool = False,
    closes: datetime | None = None,
) -> Job:
    ident = job_id(source, key)
    places = PlaceSet(provinces=set(provinces), unknown=not provinces)
    names = positions if positions is not None else [title]
    return Job(
        id=ident,
        source=source,
        source_key=key,
        institution=institution,
        title=title,
        job_type=job_type,
        published=date(2026, 12, published),
        closes_at=closes or (at(day) if day else None),
        close_time_known=time_known,
        official_url=f"https://example.invalid/{key}",
        positions=[
            Position(
                id=position_id(ident, n),
                title=name,
                count=count if n == 1 else None,
                places=places,
            )
            for n, name in enumerate(names, 1)
        ],
        cancelled=cancelled,
    )


def groups(merged: list[MergedJob]) -> list[set[str]]:
    return sorted(({j.id for j in m.sources} for m in merged), key=sorted)


def together(*jobs: Job) -> bool:
    return len(merge_jobs(list(jobs))) == 1


# --- institutions ------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("TCDD", "T.C. DEVLET DEMİRYOLLARI"),
        ("T.C.DEVLET DEMİRYOLLARI İŞLETMESİ GENEL MÜDÜRLÜĞÜ", "TCDD"),
        ("SİBER GÜVENLİK BAŞKANLIĞI", "Cumhurbaşkanlığı Siber Güvenlik Başkanlığı"),
        ("KONYA BÜYÜKŞEHİR BELEDİYE BAŞKANLIĞI", "Konya Büyükşehir Belediyesi"),
        (
            "NEVŞEHİR HACI BEKTAŞ VELİ ÜNİVERSİTESİ REKTÖRLÜĞÜ",
            "Nevşehir Hacı Bektaş Veli Üniversitesi",
        ),
        ("İPEKYOLU KALKINMA AJANSI (İKA)", "İpekyolu Kalkınma Ajansı"),
        ("Yayladağı SYDV", "Yayladağı Sosyal Yardımlaşma ve Dayanışma Vakfı"),
        ("ELEKTRİK ÜRETİM ANONİM ŞİRKETİ GENEL MÜDÜRLÜĞÜ", "Elektrik Üretim A.Ş."),
    ],
)
def test_same_institution_spelled_differently_merges(first: str, second: str) -> None:
    assert together(
        job(SBB, "a", first, "3 MÜHENDİS ALACAK"), job(KIK, "b", second, "Mühendis", count=3)
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("TCDD", "TCDD TAŞIMACILIK ANONİM ŞİRKETİ GENEL MÜDÜRLÜĞÜ"),
        ("Yumurtalık Belediyesi", "Yumurtalık Belediyesi Personel A.Ş."),
        ("SAĞLIK BAKANLIĞI", "SAĞLIK BİLİMLERİ ÜNİVERSİTESİ"),
        ("PAZAR (RİZE) BELEDİYE BAŞKANLIĞI", "PAZAR (TOKAT) BELEDİYE BAŞKANLIĞI"),
    ],
)
def test_different_institutions_stay_separate(first: str, second: str) -> None:
    assert not together(
        job(SBB, "a", first, "3 MÜHENDİS ALACAK"), job(KIK, "b", second, "Mühendis", count=3)
    )


def test_province_in_the_name_must_fit_the_other_places() -> None:
    sbb = job(SBB, "a", "PAZAR (RİZE) BELEDİYE BAŞKANLIĞI", "4 MEMUR ALACAK")
    near = job(KIK, "b", "Pazar Belediyesi", "Memur", count=4, provinces=("Rize",))
    far = job(KIK, "c", "Pazar Belediyesi", "Memur", count=4, provinces=("Tokat",))
    assert together(sbb, near)
    assert not together(sbb, far)


# --- count, title and date ---------------------------------------------------

UNI = "SAMSUN ÜNİVERSİTESİ"


def test_different_counts_stay_separate() -> None:
    assert not together(
        job(SBB, "a", UNI, "2 SÖZLEŞMELİ PERSONEL ALACAK"),
        job(KIK, "b", UNI, "Büro Personeli", count=3),
    )


def test_different_closing_dates_stay_separate() -> None:
    assert not together(
        job(SBB, "a", UNI, "2 SÖZLEŞMELİ PERSONEL ALACAK", day=30),
        job(KIK, "b", UNI, "Büro Personeli", count=2, day=31),
    )


def test_unknown_closing_date_never_merges() -> None:
    assert not together(
        job(SBB, "a", UNI, "2 MÜHENDİS ALACAK", day=None),
        job(KIK, "b", UNI, "Mühendis", count=2, day=None),
    )


def test_missing_count_needs_a_shared_occupation() -> None:
    generic = job(SBB, "a", UNI, "SÖZLEŞMELİ PERSONEL ALIMI İLANI")
    engineer = job(SBB, "c", UNI, "BİLGİSAYAR MÜHENDİSİ ALIM İLANI")
    other = job(
        KIK, "b", UNI, "Samsun Üniversitesi 2 personel alıyor", positions=["Mühendis"], count=2
    )
    assert not together(generic, other)
    assert together(engineer, other)


def test_same_count_but_another_occupation_stays_separate() -> None:
    assert not together(
        job(SBB, "a", UNI, "3 MUHASEBECİ ALACAK"), job(KIK, "b", UNI, "Mühendis", count=3)
    )


@pytest.mark.parametrize(
    ("title", "position"),
    [
        ("7 ÖĞRETİM ELEMANI ALACAK", "Doçent"),
        ("7 ÖĞRETİM ÜYESİ ALACAK", "Araştırma Görevlisi"),
    ],
)
def test_faculty_and_academic_staff_are_different(title: str, position: str) -> None:
    assert not together(job(SBB, "a", UNI, title), job(KIK, "b", UNI, position, count=7))


def test_faculty_titles_match() -> None:
    assert together(
        job(SBB, "a", UNI, "7 ÖĞRETİM ÜYESİ ALACAK"),
        job(KIK, "b", UNI, "Doçent", positions=["Doçent", "Doktor Öğretim Üyesi"], count=7),
    )


def test_permanent_and_temporary_workers_are_different() -> None:
    assert not together(
        job(SBB, "a", UNI, "2 SÜREKLİ İŞÇİ ALACAK"),
        job(KIK, "b", UNI, "Temizlik Görevlisi", count=2, job_type=JobType.gecici_isci),
    )


@pytest.mark.parametrize(
    "title",
    [
        "2026 YILI (2026/2) SÖZLEŞMELİ (4/B) 1.076 PERSONEL ALIMI 14.12.2026",
        "657 SAYILI KANUNUN 4/B MADDESİ KAPSAMINDA 1076 SÖZLEŞMELİ PERSONEL",
    ],
)
def test_count_is_read_from_the_title_without_years_and_law_numbers(title: str) -> None:
    assert together(job(SBB, "a", UNI, title), job(KIK, "b", UNI, "Büro Personeli", count=1076))
    assert not together(job(SBB, "a", UNI, title), job(KIK, "b", UNI, "Büro Personeli", count=2))


def test_two_possible_partners_leave_everything_separate() -> None:
    one = job(SBB, "a", UNI, "2 SÖZLEŞMELİ PERSONEL ALACAK")
    two = job(SBB, "b", UNI, "2 SÖZLEŞMELİ DESTEK PERSONELİ ALACAK")
    other = job(KIK, "c", UNI, "Büro Personeli", count=2)
    assert len(merge_jobs([one, two, other])) == 3


def test_one_source_is_never_merged_with_itself() -> None:
    one = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    two = job(SBB, "b", UNI, "2 MÜHENDİS ALACAK")
    assert len(merge_jobs([one, two])) == 2


def test_three_sources_join_into_one() -> None:
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    sbb = job(SBB, "b", UNI, "2 MÜHENDİS ALACAK")
    kik = job(KIK, "c", UNI, "Mühendis", count=2)
    [merged] = merge_jobs([kik, sbb, kk])
    assert merged.primary == kk
    assert {j.id for j in merged.sources} == {kk.id, sbb.id, kik.id}
    assert [j.source for j in merged.sources] == [KK, SBB, KIK]


def test_chain_with_a_contradicting_pair_stays_separate() -> None:
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    sbb = job(SBB, "b", UNI, "2 SÖZLEŞMELİ PERSONEL ALACAK")
    kik = job(KIK, "c", UNI, "Muhasebeci", count=2)
    assert len(merge_jobs([kk, sbb, kik])) == 3


# --- patterns seen in real data ----------------------------------------------


def test_office_wording_and_requirement_tails_are_not_occupations() -> None:
    name = "SAĞLIK BAKANLIĞI"
    kk = job(KK, "a", name, "TAŞRA TEŞKİLATI HİZMET BİRİMLERİNE 8.939 SÜREKLİ İŞÇİ ALIM İLANI")
    sbb = job(SBB, "b", name, "8939 SüREKLİ İŞÇİ ALACAK")
    kik = job(
        KIK,
        "c",
        name,
        "Sağlık Bakanlığı 8939 işçi alıyor: yalnız ilde oturanlar, KPSS şartsız",
        positions=["Temizlik Görevlisi"],
        count=8939,
    )
    assert together(kk, sbb, kik)


def test_a_broad_title_is_bridged_by_the_detailed_official_one() -> None:
    sbb = job(SBB, "b", UNI, "3 SÖZLEŞMELİ BİLİŞİM PERSONELİ ALACAK")
    kk = job(
        KK,
        "a",
        UNI,
        "Sözleşmeli Bilişim Personeli Alım İlanı",
        positions=["Yazılım Geliştirme Uzmanı"],
        count=3,
    )
    kik = job(KIK, "c", UNI, "3 personel alıyor", positions=["Yazılım Geliştirme Uzmanı"], count=3)
    assert together(kk, sbb, kik)


def test_a_disagreeing_supplementary_record_does_not_split_the_official_pair() -> None:
    kk = job(KK, "a", UNI, "3 MÜFETTİŞ YARDIMCISI ALIMI", job_type=JobType.sozlesmeli)
    sbb = job(SBB, "b", UNI, "3 MÜFETTİŞ YARDIMCISI ALACAK")
    kik = job(KIK, "c", UNI, "Müfettiş Yardımcısı", count=3, job_type=JobType.memur)
    assert groups(merge_jobs([kk, sbb, kik])) == [{kik.id}, {kk.id, sbb.id}]


def test_cancellation_of_an_earlier_round_does_not_hit_the_new_announcement() -> None:
    replacement = job(SBB, "a", UNI, "1 ARAŞTIRMA GÖREVLİSİ ALACAK", day=31)
    notice = cancel("02.12.2026 TARİHLİ 1 ADET ARAŞTIRMA GÖREVLİSİ KADROSUNUN İLAN İPTALİ", day=30)
    merged = merge_jobs([replacement, notice])
    assert len(merged) == 2
    assert not any(m.cancelled for m in merged)


# --- conflicts and ids -------------------------------------------------------


def test_official_source_wins_and_deadline_difference_is_recorded() -> None:
    kik = job(KIK, "b", UNI, "Mühendis", count=2, closes=at(31, 17, 0), time_known=True)
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2, closes=at(31, 23, 0), time_known=True)
    [merged] = merge_jobs([kik, kk])
    assert merged.primary == kk
    [conflict] = merged.conflicts
    assert (conflict.field, conflict.source) == ("closes_at", KIK)
    assert (conflict.kept, conflict.other) == (at(31, 23, 0).isoformat(), at(31, 17, 0).isoformat())
    assert merged.sources[1] == kik  # every source job stays as it was


def test_an_unstated_time_is_not_a_conflict() -> None:
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2, closes=at(31, 23, 0), time_known=True)
    sbb = job(SBB, "b", UNI, "2 MÜHENDİS ALACAK")
    assert merge_jobs([kk, sbb])[0].conflicts == []


def test_an_hour_only_another_source_states_is_recorded() -> None:
    sbb = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK", count=2)
    kik = job(KIK, "b", UNI, "Mühendis", count=2, closes=at(31, 17, 0), time_known=True)
    [merged] = merge_jobs([sbb, kik])
    [conflict] = merged.conflicts
    assert (conflict.field, conflict.other) == ("close_time", at(31, 17, 0).isoformat())
    assert merged.primary.close_time_known is False  # the official record is left as it was


def test_merged_id_stays_when_a_higher_source_arrives() -> None:
    kik = job(KIK, "b", UNI, "Mühendis", count=2)
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    [alone] = merge_jobs([kik])
    [both] = merge_jobs([kik, kk])  # given oldest first
    assert alone.id == both.id == kik.id
    assert both.primary.id == kk.id


def test_known_pair_stays_together_and_shows_what_changed() -> None:
    kik = job(KIK, "b", UNI, "Mühendis", count=2)
    kk = job(KK, "a", UNI, "3 MÜHENDİS ALIMI", count=3, day=30)
    [merged] = merge_jobs([kk, kik], {kk.id: kik.id})
    assert merged.id == kik.id
    assert {c.field for c in merged.conflicts} == {"closes_at", "count"}


def test_known_alias_holds_when_the_first_job_is_gone() -> None:
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    [merged] = merge_jobs([kk], {kk.id: "kamu_ik:b"})
    assert merged.id == "kamu_ik:b"


def test_joining_two_known_ids_keeps_the_preferred_else_the_older() -> None:
    kik = job(KIK, "b", UNI, "Mühendis", count=2)
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    assert merge_jobs([kk, kik])[0].id == kk.id
    assert merge_jobs([kk, kik], preferred={kik.id})[0].id == kik.id


# --- cancellations and extensions --------------------------------------------

ICISLERI = "İÇİŞLERİ BAKANLIĞI"


def cancel(title: str = "İPTAL İLANI", institution: str = UNI, day: int = 31) -> Job:
    return job(SBB, "iptal", institution, title, day=day, published=22, cancelled=True)


def test_cancellation_attaches_to_the_only_matching_job() -> None:
    target = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    other = job(SBB, "b", "SİNOP ÜNİVERSİTESİ", "2 MÜHENDİS ALACAK")
    merged = merge_jobs([target, other, cancel()])
    assert groups(merged) == [{target.id}, {other.id}]
    found = next(m for m in merged if m.id == target.id)
    assert found.cancelled
    assert [n.id for n in found.notices] == [cancel().id]


def test_ambiguous_cancellation_stays_a_visible_notice() -> None:
    one = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    two = job(SBB, "b", UNI, "3 MUHASEBECİ ALACAK")
    merged = merge_jobs([one, two, cancel()])
    assert len(merged) == 3
    assert not any(m.cancelled for m in merged)
    notice = next(m for m in merged if m.id == cancel().id)
    assert [n.id for n in notice.notices] == [notice.primary.id]


def test_cancellation_of_some_posts_does_not_cancel_a_larger_announcement() -> None:
    target = job(SBB, "a", UNI, "16 ARAŞTIRMA GÖREVLİSİ ALACAK")
    notice = cancel("1 ARAŞTIRMA GÖREVLİSİ İLANI İPTAL EDİLDİ")
    merged = merge_jobs([target, notice])
    assert len(merged) == 2
    assert not any(m.cancelled for m in merged)


def test_bare_cancellation_with_another_closing_date_is_not_attached() -> None:
    target = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK", day=30)
    assert len(merge_jobs([target, cancel(day=29)])) == 2


def test_cancellation_ignores_a_job_published_after_it() -> None:
    target = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK", published=23)
    assert len(merge_jobs([target, cancel()])) == 2


def test_cancellation_reaches_a_merged_pair() -> None:
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    kik = job(KIK, "b", UNI, "Mühendis", count=2)
    [merged] = merge_jobs([kk, kik, cancel()])
    assert merged.cancelled and len(merged.sources) == 2


def extension(institution: str = ICISLERI) -> Job:
    return job(SBB, "uzatma", institution, "SÜRE UZATIM İLANI", day=31, published=20)


def test_extension_replaces_the_deadline_and_keeps_the_old_one() -> None:
    target = job(KK, "a", ICISLERI, "5 MÜHENDİS ALIMI", day=24, count=5)
    [merged] = merge_jobs([target, extension()])
    assert merged.primary.closes_at == at(31)
    assert merged.sources[0].closes_at == at(24)
    [conflict] = merged.conflicts
    assert (conflict.field, conflict.kept, conflict.other) == (
        "closes_at",
        at(31).isoformat(),
        at(24).isoformat(),
    )
    assert [n.id for n in merged.notices] == [extension().id]


def test_ambiguous_extension_changes_nothing() -> None:
    one = job(KK, "a", ICISLERI, "5 MÜHENDİS ALIMI", day=24, count=5)
    two = job(KK, "b", ICISLERI, "3 MUHASEBECİ ALIMI", day=24, count=3)
    merged = merge_jobs([one, two, extension()])
    assert len(merged) == 3
    assert {m.primary.closes_at for m in merged if m.id != extension().id} == {at(24)}


def test_extension_ignores_a_job_already_closed_when_it_was_published() -> None:
    closed = job(KK, "a", ICISLERI, "5 MÜHENDİS ALIMI", day=18, count=5, published=10)
    assert len(merge_jobs([closed, extension()])) == 2


@pytest.mark.parametrize("title", ["2 MÜHENDİS ALIMI KISMİ İPTAL İLANI", "Düzeltme ve Kısmi İptal"])
def test_a_partial_cancellation_leaves_the_job_listed_with_a_note(title: str) -> None:
    target = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    notice = job(SBB, "kismi", UNI, title, published=22)
    [merged] = merge_jobs([target, notice])
    assert not merged.cancelled and merged.primary == target
    assert [n.id for n in merged.notices] == [notice.id]
    [note] = notice_notes(merged)
    assert title in note and notice.official_url in note


def test_a_partial_cancellation_that_fits_no_job_is_listed_itself() -> None:
    one = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    two = job(SBB, "b", UNI, "3 MUHASEBECİ ALACAK")
    notice = job(SBB, "kismi", UNI, "KISMİ İPTAL İLANI", published=22)
    merged = merge_jobs([one, two, notice])
    own = by_id(merged, notice.id)
    assert own.notices == [] and not own.cancelled
    assert by_id(merged, one.id).related_notices == [notice.id]
    assert by_id(merged, two.id).related_notices == [notice.id]


def test_a_new_opening_of_cancelled_posts_is_an_ordinary_job() -> None:
    title = "İptal Edilen Kadrolar İçin Yeniden 2 Mühendis Alım İlanı"
    again = job(SBB, "a", UNI, title, cancelled=True)  # the adapter's title rule says so
    [merged] = merge_jobs([again])
    assert merged.notices == [] and not merged.cancelled and not merged.primary.cancelled


def test_cancelling_the_new_opening_still_cancels() -> None:
    title = "İptal Edilen Kadrolar İçin Yeniden Alım İlanının İptali"
    [merged] = merge_jobs([job(SBB, "a", UNI, title, cancelled=True)])
    assert [n.id for n in merged.notices] == [merged.id]


# --- the store ---------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "kamu.sqlite3")
    store.set_enabled_sources([KK, SBB, KIK])
    for name in (KK, SBB, KIK):
        store.record_source(name, True, None, NOW, 0)
    return store


def save(store: Store, *jobs: Job) -> None:
    for item in jobs:
        store.upsert_jobs(item.source, [item], False, NOW)


def test_tracked_job_keeps_its_id_when_a_higher_source_merges(store: Store) -> None:
    kik = job(KIK, "b", UNI, "Mühendis", count=2)
    save(store, kik)
    [alone] = merge_stored(store)
    store.set_tracking(alone.id, TrackState.applied, "", NOW)
    store.mark_seen([alone.id], NOW)
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    save(store, kk)
    [merged] = merge_stored(store)
    assert merged.id == kik.id
    assert merged.id in store.seen_ids()
    assert store.list_tracking()[0].job_id == merged.id
    assert store.get_job(merged.id) is not None
    assert store.resolve_alias(kk.id) == kik.id


def test_two_known_ids_join_under_the_tracked_one(store: Store) -> None:
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    kik = job(KIK, "b", UNI, "Mühendis", count=3)
    save(store, kk, kik)
    assert len(merge_stored(store)) == 2
    store.set_tracking(kik.id, TrackState.saved, "", NOW)
    save(store, job(KIK, "b", UNI, "Mühendis", count=2))
    [merged] = merge_stored(store)
    assert merged.id == kik.id
    assert resolve_id(store, kk.id) == kik.id


def test_resolve_follows_a_chain(store: Store) -> None:
    store.save_alias("c", "b")
    store.save_alias("b", "a")
    assert resolve_id(store, "c") == "a"
    assert resolve_id(store, "a") == "a"


def test_merge_stored_can_leave_the_store_untouched(store: Store) -> None:
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    kik = job(KIK, "b", UNI, "Mühendis", count=2)
    save(store, kik, kk)
    [merged] = merge_stored(store, save=False)
    assert merged.id == kik.id
    assert store.resolve_alias(kk.id) == kk.id


def gone(store: Store, source: SourceName, *present: str) -> None:
    for _ in range(2):
        store.mark_missing(source, present, NOW)


def test_a_cancellation_outlives_its_notice(store: Store) -> None:
    target = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    save(store, target, cancel())
    assert merge_stored(store)[0].cancelled
    gone(store, SBB)
    [merged] = merge_stored(store)
    assert merged.cancelled and merged.id == target.id


def test_a_tracked_job_replaced_by_a_cancellation_is_cancelled(store: Store) -> None:
    target = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    save(store, target)
    store.set_tracking(target.id, TrackState.applied, "", NOW)
    save(store, cancel())
    gone(store, SBB, "iptal")
    [merged] = merge_stored(store)
    assert merged.id == target.id and merged.cancelled


def test_a_tracked_job_retitled_as_cancelled_is_cancelled(store: Store) -> None:
    save(store, job(SBB, "a", UNI, "2 MÜHENDİS ALACAK"))
    store.set_tracking("sbb:a", TrackState.saved, "", NOW)
    save(store, job(SBB, "a", UNI, "2 MÜHENDİS ALACAK İPTAL İLANI", cancelled=True))
    [merged] = merge_stored(store)
    assert merged.cancelled


def test_missing_jobs_are_not_listed(store: Store) -> None:
    save(store, job(SBB, "a", UNI, "2 MÜHENDİS ALACAK"), job(SBB, "b", UNI, "1 MEMUR ALACAK"))
    store.set_tracking("sbb:a", TrackState.saved, "", NOW)
    gone(store, SBB)
    assert merge_stored(store) == []


@pytest.mark.parametrize("enabled", [[KK, SBB, KIK], []])
def test_no_join_is_saved_until_every_enabled_source_has_been_read(
    tmp_path: Path, enabled: list[SourceName]
) -> None:
    store = Store(tmp_path / "kamu.sqlite3")
    store.set_enabled_sources(enabled)
    store.record_source(KK, True, None, NOW, 0)
    store.record_source(SBB, False, "yok", NOW, 0)
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    save(store, kk, job(KIK, "b", UNI, "Mühendis", count=2))
    [merged] = merge_stored(store)
    assert len(merged.sources) == 2
    assert store.resolve_alias("kamu_ik:b") == "kamu_ik:b"
    assert store.resolve_alias(kk.id) == kk.id


def test_a_switched_off_source_is_not_waited_for(tmp_path: Path) -> None:
    store = Store(tmp_path / "kamu.sqlite3")
    store.set_enabled_sources([KK, SBB])
    store.record_source(KK, True, None, NOW, 0)
    store.record_source(SBB, True, None, NOW, 0)
    kk = job(KK, "a", UNI, "2 MÜHENDİS ALIMI", count=2)
    save(store, job(SBB, "b", UNI, "2 MÜHENDİS ALACAK"), kk)
    [merged] = merge_stored(store)
    assert store.resolve_alias(kk.id) == merged.id != kk.id


# --- one announcement split into several Kamu İK records ----------------------


def part(key: str, name: str, count: int | None, *, employer: str = UNI) -> Job:
    return job(KIK, key, employer, f"{name} alıyor", positions=[name], count=count)


def test_parts_that_add_up_to_the_official_count_are_joined() -> None:
    sbb = job(SBB, "a", UNI, "5 SÖZLEŞMELİ PERSONEL ALACAK")
    merged = merge_jobs([sbb, part("b", "Psikolog", 3), part("c", "Destek Personeli", 2)])
    [only] = merged
    assert only.primary == sbb
    assert [j.id for j in only.sources] == [sbb.id, "kamu_ik:b", "kamu_ik:c"]
    assert only.conflicts == []
    [again] = merge_jobs(only.sources, {"kamu_ik:b": only.id, "kamu_ik:c": only.id})
    assert again.id == only.id


@pytest.mark.parametrize(
    "others",
    [
        [part("c", "Destek Personeli", 1)],  # sum is short
        [part("c", "Destek Personeli", 2), part("d", "Şoför", 1)],  # sum is over
        [part("c", "Destek Personeli", None)],  # a count is unknown
    ],
)
def test_parts_that_do_not_add_up_stay_separate(others: list[Job]) -> None:
    sbb = job(SBB, "a", UNI, "5 SÖZLEŞMELİ PERSONEL ALACAK")
    assert len(merge_jobs([sbb, part("b", "Psikolog", 3), *others])) == 2 + len(others)


def test_parts_need_a_single_official_announcement_to_belong_to() -> None:
    one = job(SBB, "a", UNI, "5 SÖZLEŞMELİ PERSONEL ALACAK")
    two = job(SBB, "d", UNI, "5 SÖZLEŞMELİ DESTEK PERSONELİ ALACAK")
    merged = merge_jobs([one, two, part("b", "Psikolog", 3), part("c", "Şoför", 2)])
    assert len(merged) == 4


def test_parts_of_the_other_academic_group_are_left_out() -> None:
    staff = job(SBB, "a", UNI, "7 ÖĞRETİM ELEMANI ALACAK")
    merged = merge_jobs(
        [staff, part("b", "Arş. Gör.", 2), part("c", "Öğr. Gör.", 5), part("d", "Doçent", 4)]
    )
    assert groups(merged) == [{"kamu_ik:b", "kamu_ik:c", staff.id}, {"kamu_ik:d"}]


# --- institution and occupation wording --------------------------------------


@pytest.mark.parametrize(
    ("official", "other"),
    [
        ("AKSEKİ BELEDİYE BAŞKANLIĞI", "Antalya Akseki Belediyesi"),
        (
            "İSTANBUL SU VE KANALİZASYON İDARESİ GENEL MÜDÜRLÜĞÜ",
            "İstanbul Büyükşehir Belediyesi İstanbul Su ve Kanalizasyon İdaresi",
        ),
        ("SAĞLIK BAKANLIĞI", "Sağlık Bakanlığı Teftiş Kurulu"),
        (
            "DOĞA KORUMA VE MİLLİ PARKLAR GENEL MÜDÜRLÜĞÜ",
            "Tarım ve Orman Bakanlığı Doğa Koruma ve Milli Parklar Genel Müdürlüğü",
        ),
    ],
)
def test_prefixed_and_sub_unit_names_merge(official: str, other: str) -> None:
    assert together(
        job(SBB, "a", official, "35 MÜFETTİŞ YARDIMCISI ALACAK"),
        job(KIK, "b", other, "Müfettiş Yardımcısı", count=35),
    )


def test_a_sub_unit_needs_the_same_occupation_and_count() -> None:
    sbb = job(SBB, "a", "SAĞLIK BAKANLIĞI", "35 SÖZLEŞMELİ PERSONEL ALACAK")
    kik = job(KIK, "b", "Sağlık Bakanlığı Teftiş Kurulu", "Müfettiş Yardımcısı", count=35)
    assert not together(sbb, kik)


def test_academic_titles_are_not_treated_as_different_occupations() -> None:
    assert together(
        job(SBB, "a", UNI, "95 ÖĞRETİM ÜYESİ ALACAK"), job(KIK, "b", UNI, "Doçent", count=95)
    )


# --- possible duplicates and related notices ---------------------------------


def by_id(merged: list[MergedJob], ident: str) -> MergedJob:
    return next(m for m in merged if m.id == ident)


def test_unprovable_twins_point_at_each_other() -> None:
    sbb = job(SBB, "a", UNI, "2 ARAŞTIRMA GÖREVLİSİ ALACAK")
    one, two = part("b", "Araştırma Görevlisi", 2), part("c", "Araştırma Görevlisi", 2)
    faculty = part("d", "Doçent", 4)
    merged = merge_jobs([sbb, one, two, faculty])
    assert by_id(merged, sbb.id).possible_duplicates == [one.id, two.id]
    assert by_id(merged, one.id).possible_duplicates == [sbb.id]  # not its own source
    assert by_id(merged, faculty.id).possible_duplicates == []


@pytest.mark.parametrize(
    "other",
    [
        job(KIK, "b", "SİNOP ÜNİVERSİTESİ", "Memur", count=2),
        job(KIK, "b", UNI, "Memur", count=2, day=30),
        job(SBB, "b", UNI, "3 MEMUR ALACAK"),
    ],
)
def test_other_employer_day_or_same_source_is_no_duplicate(other: Job) -> None:
    merged = merge_jobs([job(SBB, "a", UNI, "2 MEMUR ALACAK"), other])
    assert [m.possible_duplicates for m in merged] == [[], []]


def test_general_academic_wording_can_still_be_the_faculty_record() -> None:
    sbb = job(SBB, "a", UNI, "25 ÖĞRETİM ELEMANI ALACAK")
    merged = merge_jobs([sbb, part("b", "Profesör", 19)])
    assert by_id(merged, sbb.id).possible_duplicates == ["kamu_ik:b"]


def test_an_unattached_notice_warns_every_job_it_could_concern() -> None:
    one = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    two = job(SBB, "b", UNI, "3 MUHASEBECİ ALACAK", day=30)
    later = job(SBB, "c", UNI, "1 MEMUR ALACAK", published=23)
    elsewhere = job(SBB, "d", "SİNOP ÜNİVERSİTESİ", "2 MÜHENDİS ALACAK")
    closed = job(SBB, "e", UNI, "4 MEMUR ALACAK", day=18, published=10)
    notice = cancel(day=29)
    merged = merge_jobs([one, two, later, elsewhere, closed, notice])
    warned = {m.id for m in merged if m.related_notices == [notice.id]}
    assert warned == {one.id, two.id}
    assert not any(m.cancelled for m in merged)


def test_a_notice_about_other_staff_warns_no_one_else() -> None:
    faculty = job(SBB, "a", UNI, "2 ÖĞRETİM ÜYESİ ALACAK")
    merged = merge_jobs([faculty, cancel("1 ARAŞTIRMA GÖREVLİSİ İLANI İPTAL EDİLDİ")])
    assert by_id(merged, faculty.id).related_notices == []


def test_an_attached_notice_is_not_listed_as_related() -> None:
    target = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    [merged] = merge_jobs([target, cancel()])
    assert merged.related_notices == []


# --- position details ----------------------------------------------------------


def detailed(
    source: SourceName,
    key: str,
    rows: list[tuple[str, int | None, PositionDetails, tuple[str, ...]]],
) -> Job:
    base = job(source, key, UNI, f"{sum(r[1] or 0 for r in rows)} PERSONEL ALACAK")
    positions = [
        Position(
            id=position_id(base.id, n),
            title=title,
            count=count,
            structured=details,
            places=PlaceSet(provinces=set(where), unknown=not where),
        )
        for n, (title, count, details, where) in enumerate(rows, 1)
    ]
    return base.model_copy(update={"positions": positions})


NOTHING = PositionDetails()


def test_an_announcement_without_rows_borrows_the_supplementary_ones() -> None:
    sbb = job(SBB, "a", UNI, "5 SÖZLEŞMELİ PERSONEL ALACAK")
    one = detailed(KIK, "b", [("Psikolog", 3, PositionDetails(age_max=35), ("Samsun",))])
    two = detailed(KIK, "c", [("Şoför", 2, NOTHING, ())])
    [merged] = merge_jobs([sbb, one, two])
    view = job_view(merged)
    assert view.job == sbb
    assert view.positions == [*one.positions, *two.positions]
    assert view.details_from == {"kamu_ik:b#1": KIK, "kamu_ik:c#1": KIK}


def test_official_rows_only_get_what_they_leave_empty() -> None:
    kk = detailed(
        KK,
        "a",
        [
            ("Psikolog", 3, PositionDetails(age_max=30), ()),
            ("Şoför", 2, NOTHING, ("Ankara",)),
        ],
    )
    kik = detailed(
        KIK,
        "b",
        [
            ("PSİKOLOG", 3, PositionDetails(age_max=35, age_min=18), ("Ankara",)),
            ("Şoför", 2, NOTHING, ("Samsun",)),
        ],
    )
    [merged] = merge_jobs([kk, kik])
    view = job_view(merged)
    first, second = view.positions
    assert [first.id, second.id] == [p.id for p in kk.positions]
    assert (first.structured.age_max, first.structured.age_min) == (30, 18)
    assert first.places.provinces == {"Ankara"}
    assert second == kk.positions[1]
    assert view.details_from == {first.id: KIK}
    assert kk.positions[0].structured.age_min is None


def test_twin_row_titles_borrow_nothing() -> None:
    age = PositionDetails(age_max=35)
    kk = detailed(KK, "a", [("Şoför", 1, NOTHING, ()), ("Memur", 4, NOTHING, ())])
    kik = detailed(KIK, "b", [("Şoför", 1, age, ()), ("Şoför", 1, age, ()), ("Memur", 3, age, ())])
    [merged] = merge_jobs([kk, kik])
    view = job_view(merged)
    assert view.positions == kk.positions and view.details_from == {}


@pytest.mark.parametrize("why", ["disabled", "missing"])
def test_unavailable_supplementary_rows_fall_back(why: str) -> None:
    sbb = job(SBB, "a", UNI, "3 SÖZLEŞMELİ PERSONEL ALACAK")
    kik = detailed(KIK, "b", [("Psikolog", 3, NOTHING, ())])
    if why == "missing":
        kik = kik.model_copy(update={"missing": True})
    [merged] = merge_jobs([sbb, kik])
    view = job_view(merged, exclude={KIK} if why == "disabled" else set())
    assert view.positions == sbb.positions and view.details_from == {}


def test_find_position_covers_attached_rows_and_earlier_ids(store: Store) -> None:
    sbb = job(SBB, "a", UNI, "5 SÖZLEŞMELİ PERSONEL ALACAK")
    one = detailed(KIK, "b", [("Psikolog", 3, NOTHING, ())])
    two = detailed(KIK, "c", [("Şoför", 2, NOTHING, ())])
    save(store, one)
    before = find_position(store, "kamu_ik:b#1")
    assert before is not None and before[1].title == "Psikolog"
    save(store, two, sbb)
    for ident in ("kamu_ik:b#1", "kamu_ik:c#1"):
        found = find_position(store, ident)
        assert found is not None
        view, position = found
        assert (view.job.id, position.id) == (sbb.id, ident)
    assert find_position(store, "sbb:a#9") is None
    assert find_position(store, "nothing") is None
    # Its one row was replaced by two, so which one was meant cannot be told.
    assert find_position(store, "sbb:a#1") is None
    off = find_position(store, "sbb:a#1", exclude={KIK})
    assert off is not None and off[0].positions == sbb.positions
    assert find_position(store, "kamu_ik:b#1", exclude={KIK}) is not None


def test_a_replaced_official_row_id_gives_the_row_that_is_shown(store: Store) -> None:
    sbb = job(SBB, "a", UNI, "3 SÖZLEŞMELİ PERSONEL ALACAK")
    kik = detailed(KIK, "b", [("Psikolog", 3, PositionDetails(age_max=35), ())])
    save(store, sbb, kik)
    found = find_position(store, "sbb:a#1")
    assert found is not None
    assert found[1].id == "kamu_ik:b#1" and found[1].structured.age_max == 35


def test_a_secondary_copys_row_id_never_bypasses_the_shown_rows(store: Store) -> None:
    kk = detailed(KK, "a", [("Psikolog", 3, NOTHING, ()), ("Şoför", 2, NOTHING, ())])
    sbb = job(SBB, "b", UNI, "5 PERSONEL ALACAK")
    save(store, kk, sbb)
    assert len(merge_stored(store)) == 1
    assert find_position(store, "sbb:b#1") is None


_HOSTILE = [
    "(" * 200_000,
    ")" * 200_000,
    "()" * 100_000,
    "1" * 200_000,
    "1 " * 100_000,
    "a " * 100_000,
    "cumhurbaskanligi " * 12_000,
    "x baskanligi" + " isletmesi" * 20_000,
    "bakanligi " * 20_000,
    "ankara " + "a " * 100_000,
    "iptal edilen " * 15_000,
    "buyuksehir belediye " * 10_000,
    "dr " * 60_000,
]


@pytest.mark.parametrize("text", _HOSTILE, ids=lambda t: f"{t[:12]!r}x{len(t)}")
def test_hostile_names_and_titles_are_handled_quickly(text: str) -> None:
    jobs = [job(SBB, "a", text, text), job(KIK, "b", text, text)]
    started = time.process_time()  # a busy machine must not fail this
    merge_jobs(jobs)
    assert time.process_time() - started < 1.0


FAR = datetime(9999, 12, 31, 23, 59, tzinfo=UTC)  # past the calendar once in Istanbul


def test_one_impossible_date_does_not_lose_the_other_records(
    caplog: pytest.LogCaptureFixture,
) -> None:
    good = job(SBB, "a", UNI, "2 MÜHENDİS ALACAK")
    broken = job(SBB, "b", UNI, "3 MEMUR ALACAK", closes=FAR)
    notice = job(SBB, "c", UNI, "İPTAL İLANI", closes=FAR)
    assert groups(merge_jobs([good, broken, notice])) == [{good.id}]
    assert "2 kayıt" in caplog.text


def test_find_position_of_a_row_that_only_filled_in_an_official_one(store: Store) -> None:
    kk = detailed(KK, "a", [("Psikolog", 3, NOTHING, ()), ("Şoför", 2, NOTHING, ())])
    kik = detailed(
        KIK,
        "b",
        [("Psikolog", 3, PositionDetails(age_max=35), ()), ("Şoför", 2, NOTHING, ())],
    )
    save(store, kik, kk)
    found = find_position(store, "kamu_ik:b#1")
    assert found is not None
    assert (found[1].id, found[1].structured.age_max) == ("kariyer_kapisi:a#1", 35)


def test_an_official_announcement_without_a_count_does_not_block_the_parts() -> None:
    kk = job(KK, "a", UNI, "SÖZLEŞMELİ PERSONEL ALIM İLANI", count=5)
    bare = job(SBB, "d", UNI, "SÖZLEŞMELİ (4/B) PERSONEL ALIMI")
    merged = merge_jobs([kk, bare, part("b", "Psikolog", 3), part("c", "Şoför", 2)])
    assert groups(merged) == [{"kamu_ik:b", "kamu_ik:c", kk.id}, {bare.id}]


def test_identical_official_titles_settle_a_tie() -> None:
    name = "MİLLİ SAVUNMA BAKANLIĞI"
    first = "KARA KUVVETLERİ KOMUTANLIĞI 2026/3 DÖNEM SÖZLEŞMELİ ER TEMİNİ"
    second = "KARA KUVVETLERİ KOMUTANLIĞI 2026/5 DÖNEM UZMAN ERBAŞ TEMİNİ"
    jobs = [
        job(KK, "a", name, f"{name} - {first}"),
        job(KK, "b", name, f"{name} - {second}"),
        job(SBB, "c", name, first),
        job(SBB, "d", name, second),
    ]
    assert groups(merge_jobs(jobs)) == [
        {"kariyer_kapisi:a", "sbb:c"},
        {"kariyer_kapisi:b", "sbb:d"},
    ]


def test_a_ministry_unit_record_joins_the_whole_official_pair() -> None:
    name = "SAĞLIK BAKANLIĞI"
    kk = job(KK, "a", name, "SÖZLEŞMELİ BİLİŞİM PERSONELİ", positions=["Yazılım Uzmanı"], count=9)
    sbb = job(SBB, "b", name, "9 SÖZLEŞMELİ BİLİŞİM PERSONELİ ALACAK")
    kik = job(
        KIK, "c", f"{name} Sağlık Bilgi Sistemleri", "9 alım", positions=["Yazılım Uzmanı"], count=9
    )
    assert together(kk, sbb, kik)


# --- ÖSYM central placement --------------------------------------------------

TUIK = "TÜRKİYE İSTATİSTİK KURUMU BAŞKANLIĞI"


def placement() -> Job:
    found = job(SourceName.osym, "2026-2-a", TUIK, "KPSS-2026/2 merkezî yerleştirme", day=24)
    positions = [found.positions[0].model_copy(update={"count": 3, "title": "İstatistikçi"})]
    return found.model_copy(
        update={"code_round": "KPSS-2026/2", "opens_at": at(17, 14, 45), "positions": positions}
    )


def announcement(
    title: str = "TÜİK - ÖSYM MERKEZİ YERLEŞTİRME DUYURUSU",
    institution: str = "TÜRKİYE İSTATİSTİK KURUMU (TÜİK)",
    source: SourceName = KK,
    **changes: object,
) -> Job:
    found = job(source, "duyuru", institution, title, day=24)
    update: dict[str, object] = {
        "application_methods": [ApplicationMethod.osym],
        "text_status": "missing",
        "opens_at": at(17, 10, 0),
    }
    return found.model_copy(update=update | changes)


def test_an_empty_announcement_joins_the_tables_of_its_institution_and_round() -> None:
    merged = merge_jobs([announcement(closes_at=at(24, 23, 0)), placement()])
    assert len(merged) == 1
    assert merged[0].primary.source == SourceName.osym
    assert {j.source for j in merged[0].sources} == {SourceName.osym, KK}
    assert job_view(merged[0]).job.positions[0].title == "İstatistikçi"
    named = announcement("TÜİK KPSS-2026/2 merkezi yerleştirme")
    assert len(merge_jobs([placement(), named])) == 1


@pytest.mark.parametrize(
    "other",
    [
        announcement("TÜİK KPSS 2026/1 merkezi yerleştirme"),
        announcement(institution="ET VE SÜT KURUMU GENEL MÜDÜRLÜĞÜ"),
        announcement(closes_at=at(31)),
        announcement(opens_at=at(10)),
        announcement(opens_at=None),
        announcement(text_status="ok", text="Sınavla personel alınacaktır."),
        announcement(application_methods=[]),
        announcement(source=KIK),
    ],
    ids=["round", "institution", "closing", "opening", "undated", "text", "method", "kamu_ik"],
)
def test_nothing_else_joins_the_tables_without_proof(other: Job) -> None:
    assert len(merge_jobs([placement(), other])) == 2


# --- the job type only Kamu İK states ----------------------------------------


def typed(official: JobType | None, *others: JobType | None) -> MergedJob:
    # Two rows of its own, so Kamu İK's rows neither replace nor fill them.
    primary = job(KK, "a", UNI, "Personel Alımı", positions=["Büro", "Şoför"], job_type=official)
    extras = [
        job(KIK, f"k{n}", UNI, "Memur Alımı", job_type=kind) for n, kind in enumerate(others, 1)
    ]
    every = [primary, *extras]
    return MergedJob(id=primary.id, primary=primary, sources=every)


def test_the_job_type_kamu_ik_states_fills_an_official_silence() -> None:
    view = job_view(typed(None, JobType.memur))
    assert [p.borrowed_job_type for p in view.positions] == [JobType.memur] * 2
    assert view.details_from == {p.id: KIK for p in view.positions}
    assert view.job.job_type is None  # nothing that judges a row may see it


def test_an_official_job_type_is_never_replaced() -> None:
    merged = typed(JobType.sozlesmeli, JobType.memur)
    view = job_view(merged)
    assert view.job.job_type == JobType.sozlesmeli
    assert [p.borrowed_job_type for p in view.positions] == [None] * 2
    assert view.details_from == {}


def test_two_kamu_ik_types_that_differ_leave_it_empty() -> None:
    view = job_view(typed(None, JobType.memur, JobType.sozlesmeli))
    assert [p.borrowed_job_type for p in view.positions] == [None] * len(view.positions)


def test_a_switched_off_kamu_ik_lends_no_job_type() -> None:
    view = job_view(typed(None, JobType.memur), exclude={KIK})
    assert [p.borrowed_job_type for p in view.positions] == [None] * 2


def test_a_different_official_job_type_is_recorded_as_a_conflict() -> None:
    merged = merge_jobs(
        [
            job(SBB, "a", UNI, "Sözleşmeli Personel Alımı", job_type=JobType.sozlesmeli, count=3),
            job(KIK, "b", UNI, "Sözleşmeli Personel Alımı", job_type=JobType.memur, count=3),
        ]
    )[0]
    assert len(merged.sources) == 2
    conflict = next(c for c in merged.conflicts if c.field == "job_type")
    assert (conflict.kept, conflict.other, conflict.source) == ("sozlesmeli", "memur", KIK)


def test_a_kind_of_worker_does_not_contradict_worker() -> None:
    merged = merge_jobs(
        [
            job(SBB, "a", UNI, "İşçi Alımı", job_type=JobType.isci, count=3),
            job(KIK, "b", UNI, "İşçi Alımı", job_type=JobType.surekli_isci, count=3),
        ]
    )[0]
    assert len(merged.sources) == 2
    assert not [c for c in merged.conflicts if c.field == "job_type"]


# --- Titles with head counts and other decoration ----------------------------


def _with_departments(title: str, count: int | None, department: str = "Elektrik"):
    return (title, count, PositionDetails(departments=[department]), ())


@pytest.mark.parametrize(
    "official, supplementary",
    [
        ("YAZILIM UZMANI (1 KİŞİ)", "Yazılım Uzmanı"),
        ("SİSTEM UZMANI (1 kişi, Tam Zamanlı, Aylık Brüt Sözleşme Ücret)", "Sistem Uzmanı"),
        ("B.5. Linux Sistem Uzmanı (Tam zamanlı, aylık brüt ücret)", "Linux Sistem Uzmanı"),
        ("Kıdemli Uzman (Java) (2 Kişi - Tam Zamanlı)", "Kıdemli Uzman (Java)"),
        ("D01- Destek Personeli (Şoför)", "Destek Personeli (Şoför)"),
        ("2026-2/01 BÜRO PERSONELİ", "Büro Personeli"),
    ],
)
def test_decoration_around_a_title_does_not_stop_the_row_match(official, supplementary) -> None:
    kk = detailed(KK, "a", [(official, None, NOTHING, ())])
    kik = detailed(KIK, "b", [_with_departments(supplementary, None)])
    view = job_view(MergedJob(id=kk.id, primary=kk, sources=[kk, kik], cancelled=False))
    assert view.positions[0].structured.departments == ["Elektrik"]


@pytest.mark.parametrize(
    "official, supplementary",
    [
        ("TEKNİSYEN (ELEKTRİK)", "Teknisyen (Kaynak)"),
        ("GÜVENLİK GÖREVLİSİ (I.GRUP)", "Güvenlik Görevlisi (II.Grup)"),
        ("Müfettiş Yardımcısı (Hukuk - 15 Kontenjan)", "Müfettiş Yardımcısı"),
    ],
)
def test_words_that_tell_posts_apart_are_kept(official, supplementary) -> None:
    kk = detailed(KK, "a", [(official, None, NOTHING, ())])
    kik = detailed(KIK, "b", [_with_departments(supplementary, None)])
    view = job_view(MergedJob(id=kk.id, primary=kk, sources=[kk, kik], cancelled=False))
    assert view.positions[0].structured.departments == []


def test_two_rows_with_one_bare_title_are_told_apart_by_their_counts() -> None:
    kk = detailed(
        KK,
        "a",
        [("Uzman (1 KİŞİ)", None, NOTHING, ()), ("Uzman (2 KİŞİ)", None, NOTHING, ())],
    )
    kik = detailed(
        KIK,
        "b",
        [_with_departments("Uzman", 2, "Makine"), _with_departments("Uzman", 1, "Elektrik")],
    )
    view = job_view(MergedJob(id=kk.id, primary=kk, sources=[kk, kik], cancelled=False))
    assert [p.structured.departments for p in view.positions] == [["Elektrik"], ["Makine"]]


def test_two_rows_that_nothing_tells_apart_stay_unmatched() -> None:
    kk = detailed(KK, "a", [("Uzman (Tam Zamanlı)", None, NOTHING, ())] * 2)
    kik = detailed(KIK, "b", [_with_departments("Uzman", None)])
    view = job_view(MergedJob(id=kk.id, primary=kk, sources=[kk, kik], cancelled=False))
    assert [p.structured.departments for p in view.positions] == [[], []]


# --- a unit of a general directorate -----------------------------------------

DIRECTORATE = "EMNİYET GENEL MÜDÜRLÜĞÜ"
ACADEMY = "Emniyet Genel Müdürlüğü Polis Akademisi Başkanlığı"


def test_a_directorate_and_its_unit_merge_on_count_day_and_title() -> None:
    assert together(
        job(SourceName.sbb, "1", DIRECTORATE, "75 KOMİSER YARDIMCISI ALACAK", count=75),
        job(SourceName.kamu_ik, "2", ACADEMY, "Komiser Yardımcısı", count=75),
    )


@pytest.mark.parametrize(
    ("institution", "other", "title", "count", "day"),
    [
        (DIRECTORATE, ACADEMY, "Komiser Yardımcısı", 74, 31),
        (DIRECTORATE, ACADEMY, "Komiser Yardımcısı", 75, 30),
        (DIRECTORATE, ACADEMY, "Memur", 75, 31),
        ("İstanbul Üniversitesi", "İstanbul Üniversitesi Cerrahpaşa", "Komiser Yardımcısı", 75, 31),
    ],
)
def test_nothing_less_merges_a_unit(institution, other, title, count, day) -> None:
    assert not together(
        job(SourceName.sbb, "1", institution, "75 KOMİSER YARDIMCISI ALACAK", count=75),
        job(SourceName.kamu_ik, "2", other, title, count=count, day=day),
    )


def test_an_hour_of_the_old_day_does_not_follow_an_extension() -> None:
    target = job(KK, "a", ICISLERI, "5 MÜHENDİS ALIMI", day=24, count=5)
    old = at(24).replace(hour=17, minute=0)
    kik = job(KIK, "b", ICISLERI, "Mühendis", count=5, closes=old, time_known=True)
    [merged] = merge_jobs([target, kik, extension()])
    assert merged.primary.closes_at == at(31)
    assert merged.primary.hour_elsewhere is None
