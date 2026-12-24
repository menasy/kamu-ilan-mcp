from datetime import date, datetime
from pathlib import Path

import pytest

from kamu_ilan_mcp.merge import merge_jobs, merge_stored, resolve_id
from kamu_ilan_mcp.models import (
    ISTANBUL,
    Job,
    JobType,
    MergedJob,
    PlaceSet,
    Position,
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


# --- the store ---------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "kamu.sqlite3")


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
