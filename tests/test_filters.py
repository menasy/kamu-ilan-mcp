from datetime import date, datetime

import pytest

from kamu_ilan_mcp.filters import (
    FIELDS,
    apply_filters,
    filter_notes,
    filter_options,
    match_filter,
)
from kamu_ilan_mcp.models import (
    ISTANBUL,
    AlesRequirement,
    ApplicationMethod,
    Candidate,
    Clause,
    CodeBook,
    EducationLevel,
    Filter,
    Goal,
    InstitutionType,
    Job,
    JobType,
    PlaceSet,
    Position,
    PositionDetails,
    QualificationCode,
    SourceName,
    Status,
)

FULL = PositionDetails(
    education=EducationLevel.onlisans,
    kpss_requirement="gerekli",
    kpss_types=["P93"],
    kpss_min=70,
    age_min=18,
    age_max=35,
    gender="female",
    licences=["B"],
    experience_required=True,
    experience_years=2,
    residence="Ankara",
    departments=["Muhasebe ve Vergi Uygulamaları"],
    language_min=50,
    ales=AlesRequirement(required=True, min_score=70),
    military="tamam",
    duration="daimi",
    quota_type="engelli",
)


def candidate(
    *,
    title="Temizlik Görevlisi",
    institution="Ankara Büyükşehir Belediyesi",
    provinces=("Ankara",),
    districts=("Çankaya",),
    details=FULL,
    nationwide=False,
    text="Lojman sağlanacaktır.",
    number=1,
    source=SourceName.kamu_ik,
    status=Status.maybe,
    count=3,
    **job_fields,
):
    fields = {
        "job_type": JobType.surekli_isci,
        "institution_type": InstitutionType.belediye,
        "application_methods": [ApplicationMethod.iskur],
        "published": date(2026, 12, 20),
        "closes_at": datetime(2027, 1, 7, 23, 59, tzinfo=ISTANBUL),
    } | job_fields
    position = Position(
        id=f"x:{number}#1",
        title=title,
        count=count,
        places=PlaceSet(
            provinces=set(provinces),
            districts=set(districts),
            nationwide=nationwide,
            unknown=not provinces and not nationwide,
        ),
        text=text,
        structured=details,
    )
    job = Job(
        id=f"x:{number}",
        source=source,
        source_key=str(number),
        institution=institution,
        title="İlan",
        official_url="https://example.test",
        positions=[position],
        **fields,
    )
    return Candidate(job=job, position=position, sources=[source], status=status)


def bare():
    """A listing that states almost nothing."""
    return candidate(
        title="Personel",
        provinces=(),
        districts=(),
        details=PositionDetails(),
        text="",
        number=9,
        count=None,
        job_type=None,
        institution_type=None,
        application_methods=[],
        published=None,
        closes_at=None,
        status=None,
        source=SourceName.kariyer_kapisi,
        text_status="missing",
    )


def flt(field, *values, op="in", **kwargs):
    return Filter(field=field, op=op, values=list(values), **kwargs)


# field -> (op, matching value, not matching value, can be unknown)
CASES = {
    "province": ("in", "Ankara", "Konya", True),
    "district": ("in", "Çankaya", "Keçiören", True),
    "institution": ("contains", "büyükşehir", "üniversite", False),
    "institution_type": ("in", "belediye", "universite", True),
    "occupation": ("in", "temizlik", "güvenlik", True),
    "department": ("in", "Muhasebe ve Vergi Uygulamaları", "Hukuk", True),
    "education": ("in", "onlisans", "lisans", True),
    "job_type": ("in", "surekli_isci", "memur", True),
    "kpss_type": ("in", "P93", "P3", True),
    "kpss_min": ("lte", "75", "60", True),
    "kpss_required": ("is", "evet", "hayir", True),
    "count": ("gte", "2", "5", True),
    "published": ("gte", "2026-12-01", "2026-12-22", True),
    "deadline": ("lte", "2027-01-31", "2027-01-01", True),
    "application_method": ("in", "iskur", "posta", True),
    "residence": ("in", "Ankara", "Konya", True),
    "age": ("is", "30", "40", True),
    "gender": ("in", "female", "male", True),
    "licence": ("in", "B", "E", True),
    "experience": ("lte", "3", "1", True),
    "language": ("lte", "60", "40", True),
    "ales": ("is", "evet", "hayir", True),
    "military": ("is", "evet", "hayir", True),
    "duration": ("in", "daimi", "gecici", True),
    "quota_type": ("in", "engelli", "eski_hukumlu", True),
    "status": ("in", "maybe", "eligible", True),
    "source": ("in", "kamu_ik", "sbb", False),
    "text": ("contains", "lojman", "servis", True),
}


def test_every_field_is_covered():
    assert set(FIELDS) == set(CASES) | {
        "code",
        "osym_code",
        "faculty",
    }  # see below and test_faculty


def _kept(c, f):
    return bool(apply_filters(Goal(name="g", filters=[f]), [c]).kept)


@pytest.mark.parametrize("field", sorted(CASES))
def test_field_match_and_no_match(field):
    op, yes, no, _ = CASES[field]
    assert _kept(candidate(), flt(field, yes, op=op))
    assert not _kept(candidate(), flt(field, no, op=op))


@pytest.mark.parametrize("field", sorted(k for k, v in CASES.items() if v[3]))
def test_field_unknown_is_not_silently_dropped(field):
    op, yes, _, _ = CASES[field]
    c = bare()
    f = flt(field, yes, op=op)
    if field != "status":
        assert match_filter(f, c.job, c.position) == "unknown"
    result = apply_filters(Goal(name="g", filters=[f]), [c])
    assert not result.kept
    if field == "province":
        assert result.unknown_place == [c]
    else:
        assert result.unknown_counts == {field: 1}
    assert _kept(c, f.model_copy(update={"include_unknown": True}))


def test_values_are_or_and_filters_are_and():
    c = candidate()
    assert _kept(c, flt("province", "Konya", "Ankara"))
    both = Goal(name="g", filters=[flt("province", "Ankara"), flt("licence", "E")])
    assert not apply_filters(both, [c]).kept


def test_prefer_never_removes_and_counts_hits():
    c = candidate()
    other = candidate(provinces=("Konya",), number=2)
    result = apply_filters(
        Goal(name="g", filters=[flt("province", "Ankara", effect="prefer")]), [c, other]
    )
    assert result.kept == [c, other]
    assert result.prefer_hits == {c.position.id: 1}


def test_exclude_removes_only_known_matches():
    f = flt("job_type", "gecici_isci", effect="exclude")
    temporary = candidate(job_type=JobType.gecici_isci)
    assert not _kept(temporary, f)
    assert _kept(candidate(), f)
    assert _kept(bare(), f)


def test_excluding_one_province_keeps_a_position_open_elsewhere():
    f = flt("province", "Ankara", effect="exclude")
    assert not _kept(candidate(), f)
    assert _kept(candidate(provinces=("Ankara", "Konya")), f)


def test_inactive_filter_has_no_effect():
    assert _kept(candidate(), flt("province", "Konya", active=False))


def test_unsupported_field_is_reported_and_removes_nothing():
    c = candidate()
    result = apply_filters(Goal(name="g", filters=[flt("weather", "sunny")]), [c])
    assert result.kept == [c]
    assert result.unknown_counts == {"weather": 1}


def test_nationwide_positions_are_listed_apart():
    c = candidate(provinces=(), nationwide=True)
    result = apply_filters(Goal(name="g", filters=[flt("province", "Ankara")]), [c])
    assert result.nationwide == [c]
    assert not result.kept
    assert not result.removed_by_filter


def test_a_filter_can_be_patched_or_removed_without_changing_others():
    province, licence = flt("province", "Ankara"), flt("licence", "E")
    goal = Goal(name="g", filters=[province, licence])
    assert not apply_filters(goal, [candidate()]).kept
    patched = goal.model_copy(
        update={"filters": [province, licence.model_copy(update={"values": ["B"]})]}
    )
    assert apply_filters(patched, [candidate()]).kept
    removed = goal.model_copy(update={"filters": [province]})
    assert apply_filters(removed, [candidate()]).kept
    assert goal.filters[1].values == ["E"]


def test_two_goals_do_not_leak_filters():
    items = [candidate()]
    strict = Goal(name="a", filters=[flt("province", "Konya")])
    open_ = Goal(name="b")
    assert not apply_filters(strict, items).kept
    assert apply_filters(open_, items).kept == items


@pytest.mark.parametrize(
    "title",
    [
        "Temizlik Görevlisi",
        "TEMİZLİK İŞÇİSİ",
        "Temizlik Personeli",
        "Destek Personeli (Temizlik)",
    ],
)
@pytest.mark.parametrize("wanted", ["temizlik", "temizlik işi", "temizlik görevlisi"])
def test_cleaning_matches_its_job_names(title, wanted):
    c = candidate(title=title, text="")
    assert match_filter(flt("occupation", wanted), c.job, c.position) == "match"


def test_wide_title_needs_the_word_in_its_description():
    f = flt("occupation", "temizlik")
    named = candidate(title="Destek Personeli", text="Temizlik işlerinde çalıştırılacaktır.")
    silent = candidate(title="Destek Personeli", text="Görev yapacaktır.")
    specific = candidate(title="Mimar", text="Temizliğe dikkat edecektir.")
    assert match_filter(f, named.job, named.position) == "match"
    assert match_filter(f, silent.job, silent.position) == "unknown"
    assert match_filter(f, specific.job, specific.position) == "no_match"


def test_filters_read_the_announcement_text_when_the_source_states_nothing():
    c = candidate(details=PositionDetails(), source=SourceName.kariyer_kapisi)
    c.job.text_status = "missing"
    text = "B sınıfı sürücü belgesine sahip olmak."
    from_text = candidate(details=PositionDetails(), source=SourceName.kariyer_kapisi)
    from kamu_ilan_mcp.text import split_clauses

    from_text.position.clauses = split_clauses(text, prefix="p1c")
    assert match_filter(flt("licence", "B"), from_text.job, from_text.position) == "match"
    assert match_filter(flt("licence", "B"), c.job, c.position) == "unknown"


def test_kpss_free_jobs():
    c = candidate(details=PositionDetails(kpss_requirement="girmeyen_puani_sayilir"))
    assert _kept(c, flt("kpss_required", "hayir", op="is"))
    assert not _kept(c, flt("kpss_type", "P93"))


def test_zero_result_names_what_each_filter_alone_removes():
    province, licence = flt("province", "Konya"), flt("licence", "B")
    items = [candidate(number=n) for n in (1, 2)]
    items.append(candidate(number=3, details=PositionDetails(licences=["E"])))
    result = apply_filters(Goal(name="g", filters=[province, licence]), items)
    assert not result.kept
    assert result.removed_by_filter == {province.id: 2}


def test_filter_options_counts_open_values_and_suggests_for_typos():
    items = [candidate(number=1), candidate(number=2)]
    other = candidate(number=3, details=PositionDetails(departments=["Büro Yönetimi"]))
    cancelled = candidate(number=4, cancelled=True)
    jobs = [c.job for c in (*items, other, cancelled)]
    found = filter_options("department", None, jobs)
    assert [(x.value, x.count) for x in found] == [
        ("Muhasebe ve Vergi Uygulamaları", 2),
        ("Büro Yönetimi", 1),
    ]
    assert filter_options("department", "muhasebe ve verg", jobs)[0].value == (
        "Muhasebe ve Vergi Uygulamaları"
    )
    assert filter_options("province", "ankra", jobs)[0].value == "Ankara"
    assert filter_options("text", None, jobs) == []


def test_sbb_positions_are_read_from_the_announcement_text():
    from kamu_ilan_mcp.text import split_clauses

    c = candidate(
        title="5 Sözleşmeli Personel Alacak",
        details=PositionDetails(),
        text="",
        source=SourceName.sbb,
    )
    c.job.text = "Temizlik görevlisi alınacaktır. Arşiv uzmanlığı programından mezun olmak."
    c.job.clauses = split_clauses(c.job.text)
    assert match_filter(flt("occupation", "temizlik"), c.job, c.position) == "match"
    assert match_filter(flt("department", "arşiv uzmanlığı"), c.job, c.position) == "match"


# --- Stated / not mentioned / unclear ----------------------------------------

# field -> (operator, the "no requirement" or open answer, a specific requirement, topic word)
SILENT = {
    "kpss_required": ("is", "hayır", "evet", "KPSS puanı"),
    "experience": ("is", "hayır", "evet", "Mesleki deneyim"),
    "language": ("is", "yok", "evet", "Yabancı dil"),
    "ales": ("is", "gerekmez", "evet", "ALES belgesi"),
    "military": ("is", "hayır", "evet", "Askerlik durumu"),
    "licence": ("in", "yok", "B", "Sürücü belgesi"),
    "residence": ("in", "yok", "Ankara", "İkamet durumu"),
    "quota_type": ("in", "yok", "engelli", "Engelli adaylar"),
}


def silent_row(title="Personel", **kwargs):
    """A Kamu İK row that states none of the conditions."""
    return candidate(title=title, details=PositionDetails(), text="", **kwargs)


def official(text="Başvurular şahsen yapılır.", title="Personel", position_text="", **kwargs):
    c = candidate(
        title=title,
        details=PositionDetails(),
        text=position_text,
        source=SourceName.kariyer_kapisi,
        **kwargs,
    )
    c.job.text = text
    return c


def outcome(c, field, value, op="in", **kwargs):
    return match_filter(flt(field, value, op=op, **kwargs), c.job, c.position)


@pytest.mark.parametrize("field", sorted(SILENT))
@pytest.mark.parametrize("make", [silent_row, official])
def test_not_mentioned_means_no_requirement(field, make):
    op, none, wanted, _ = SILENT[field]
    assert outcome(make(), field, none, op) == "match"
    assert outcome(make(), field, wanted, op) == "no_match"


@pytest.mark.parametrize("field", sorted(SILENT))
def test_an_unread_topic_word_keeps_the_field_unclear(field):
    op, none, wanted, word = SILENT[field]
    for c in (official(f"{word} ayrıca değerlendirilir."), official(position_text=word)):
        assert outcome(c, field, none, op) == "unknown"
        assert outcome(c, field, wanted, op) == "unknown"


@pytest.mark.parametrize("status", ["missing", "unreadable"])
def test_a_text_that_was_not_read_is_unclear(status):
    c = official(text_status=status)
    assert outcome(c, "kpss_required", "hayır", "is") == "unknown"


def test_a_short_notice_pointing_elsewhere_is_unclear():
    c = official("Şartlar için www.kurum.gov.tr adresindeki kılavuza bakınız.")
    assert outcome(c, "gender", "kadın") == "unknown"


def test_kamu_ik_belirsiz_is_unclear_and_belirtilmemis_is_not_mentioned():
    for stated, expected in (("belirsiz", "unknown"), ("belirtilmemis", "match")):
        c = candidate(details=PositionDetails(kpss_requirement=stated), text="")
        assert outcome(c, "kpss_required", "hayır", "is") == expected


def test_gender_means_open_to_that_gender():
    for wanted in ("kadın", "Bayan", "female"):
        assert outcome(silent_row(), "gender", wanted) == "match"
    men = candidate(details=PositionDetails(gender="male"), text="")
    assert outcome(men, "gender", "kadın") == "no_match"
    assert outcome(men, "gender", "erkek") == "match"


@pytest.mark.parametrize(
    "title",
    [
        "Koruma ve Güvenlik Görevlisi (Erkek)",
        "KORUMA VE GÜVENLİK GÖREVLİSİ (ERKEK- SİLAHLI)",
        "Koruma ve Güvenlik Görevlisi (Silahlı) - Erkek",
    ],
)
def test_a_gender_marked_title_is_stated(title):
    assert outcome(silent_row(title), "gender", "kadın") == "no_match"
    assert outcome(silent_row(title), "gender", "erkek") == "match"


def test_a_gender_word_that_is_part_of_the_job_name_is_unclear():
    c = silent_row("Kadın Konukevi Görevlisi")
    assert outcome(c, "gender", "erkek") == "unknown"


def test_military_duty_of_male_applicants_does_not_close_a_post_to_women():
    c = official("Erkek adaylar için askerlikle ilişiği bulunmamak.")
    assert outcome(c, "gender", "kadın") == "match"


def test_excluding_men_only_posts_keeps_posts_without_a_gender():
    f = flt("gender", "erkek", effect="exclude")
    assert _kept(silent_row(), f)
    assert not _kept(candidate(details=PositionDetails(gender="male"), text=""), f)


def test_age_without_a_stated_limit_is_open():
    assert outcome(silent_row(), "age", "30", "is") == "match"
    assert outcome(official(), "age", "30", "is") == "match"
    assert outcome(official("18 yaşını doldurmuş adaylar."), "age", "30", "is") == "unknown"
    lower = candidate(details=PositionDetails(age_min=18), text="")
    assert outcome(lower, "age", "30", "is") == "match"
    assert outcome(lower, "age", "17", "is") == "no_match"


@pytest.mark.parametrize("field", ["experience", "language", "ales"])
def test_not_mentioned_numbers_count_as_no_requirement(field):
    assert outcome(silent_row(), field, "3", "lte") == "match"
    assert outcome(silent_row(), field, "3", "gte") == "no_match"


def test_notes_say_which_match_rests_on_silence():
    f = flt("kpss_required", "hayır", op="is")
    row, read = silent_row(), official()
    assert filter_notes(f, read.job, read.position) == ["İlanda KPSS şartı yazmıyor."]
    assert filter_notes(f, row.job, row.position) == [
        "Kamu İK kaydında KPSS şartı yazmıyor; resmî ilandan kontrol edin."
    ]
    stated = candidate(details=PositionDetails(kpss_requirement="gerekmez"), text="")
    assert filter_notes(f, stated.job, stated.position) == []
    assert filter_notes(flt("province", "Ankara"), row.job, row.position) == []


# --- Occupations -------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "Siber Güvenlik Uzmanı",
        "SİBER GÜVENLİK UZMANI (1 KİŞİ)",
        "Bilgi Güvenliği Uzmanı (Sızma Testi)",
        "A Sınıfı İş Güvenlik Uzmanı",
        "İş Sağlığı ve Güvenliği Uzmanı",
        "Gıda Güvenliği Personeli",
        "Ağ ve Güvenlik Uzmanı",
    ],
)
def test_guard_search_skips_other_kinds_of_security(title):
    c = silent_row(title)
    for wanted in ("güvenlik", "güvenlik görevlisi"):
        assert outcome(c, "occupation", wanted) != "match"


def test_an_asked_for_security_phrase_still_matches():
    c = silent_row("Siber Güvenlik Uzmanı")
    assert outcome(c, "occupation", "siber güvenlik") == "match"
    assert outcome(silent_row("Güvenlik Görevlisi"), "occupation", "güvenlik") == "match"


@pytest.mark.parametrize(
    ("wanted", "body"),
    [
        ("güvenlik", "Güvenlik soruşturması ve arşiv araştırması yapılacaktır."),
        ("güvenlik", "Sosyal güvenlik kurumundan emekli olmamak."),
        ("memur", "657 sayılı Devlet Memurları Kanununa göre çalıştırılacaktır."),
        ("sürücü", "B sınıfı sürücü belgesine sahip olmak."),
    ],
)
def test_boilerplate_does_not_name_an_occupation(wanted, body):
    c = candidate(title="Destek Personeli", details=PositionDetails(), text=body)
    assert outcome(c, "occupation", wanted) != "match"


def test_driver_has_two_names():
    assert outcome(silent_row("Sürücü"), "occupation", "şoför") == "match"
    assert outcome(silent_row("Şoför (B Sınıfı)"), "occupation", "sürücü") == "match"


# --- Rows attached to an official job ----------------------------------------


def attached():
    c = official("Temizlik görevlisi alınacaktır. KPSS şartı aranır.", title="Aşçı")
    c.job.source = SourceName.sbb
    c.position.id = "kamu_ik:abc#1"
    c.job.title = "5 Sözleşmeli Personel Alacak"
    return c


def test_an_attached_row_is_filtered_by_its_own_data():
    c = attached()
    assert outcome(c, "occupation", "temizlik") == "no_match"
    assert outcome(c, "occupation", "aşçı") == "match"
    assert outcome(c, "kpss_required", "hayır", "is") == "match"


def test_work_outside_an_occupation_does_not_name_it():
    text = "Şoförlük dışındaki her türlü taşıma ve temizlik hizmetleri yapılacaktır."
    c = candidate(title="Destek Personeli", details=PositionDetails(), text=text)
    assert outcome(c, "occupation", "şoför") != "match"
    assert outcome(c, "occupation", "temizlik") == "match"


# --- Departments from Kamu İK ------------------------------------------------


def listed(text, departments=("İşletme",), status="ok"):
    c = attached()
    c.position.structured = PositionDetails(departments=list(departments))
    c.job.text = text
    c.job.text_status = status
    return c


def test_the_official_text_overrides_a_kamu_ik_department_list():
    c = listed("Muhasebe ve Vergi Uygulamaları bölümünden mezun olmak.")
    f = flt("department", "Muhasebe ve Vergi Uygulamaları")
    assert match_filter(f, c.job, c.position) == "match"
    assert filter_notes(f, c.job, c.position) == [
        "Bu bölüm resmî ilanda geçiyor; Kamu İK listesinde yok."
    ]


def test_a_kamu_ik_list_alone_cannot_rule_out_a_department_of_a_readable_job():
    assert outcome(listed("Şartlar kadro tablosundadır."), "department", "muhasebe") == "unknown"
    assert outcome(listed("Şartlar.", departments=()), "department", "muhasebe") == "unknown"
    # Without a list, one row of a long announcement may be the only one it speaks of.
    assert outcome(listed("Muhasebe.", departments=()), "department", "muhasebe") == "unknown"
    assert outcome(listed("Şartlar."), "department", "işletme") == "match"


@pytest.mark.parametrize(("text", "status"), [("", "ok"), ("Muhasebe.", "missing")])
def test_without_a_readable_official_text_the_list_decides(text, status):
    assert outcome(listed(text, status=status), "department", "muhasebe") == "no_match"


# --- A job with one position and no wording of its own -----------------------


def test_a_single_position_reads_the_job_text():
    c = official("Bilgisayar Mühendisliği mezunu olmak.")
    assert outcome(c, "department", "bilgisayar mühendisliği") == "match"


@pytest.mark.parametrize("written", ["KPSS P93", "P-93", "p 93", "KPSSP93"])
def test_kpss_type_filter_compares_however_it_is_written(written):
    c = candidate(details=PositionDetails(kpss_types=["P93"]))
    assert outcome(c, "kpss_type", written) == "match"
    d = candidate(details=PositionDetails(kpss_types=[written]))
    assert outcome(d, "kpss_type", "P93") == "match"


def test_a_refusal_does_not_answer_that_kpss_is_not_required():
    c = official("KPSS puanı olmayanların başvuruları kabul edilmeyecektir.")
    assert outcome(c, "kpss_required", "hayır", "is") != "match"


def test_an_impossible_age_limit_is_ignored_by_the_filter():
    c = candidate(details=PositionDetails(age_max=5), text="")
    assert outcome(c, "age", "30", "is") != "no_match"


@pytest.mark.parametrize(
    ("name", "asked"),
    [
        ("ADIYAMAN BELEDİYE BAŞKANLIĞI", "Adıyaman Belediyesi"),
        ("Adıyaman Belediyesi", "Adıyaman Belediye Başkanlığı"),
    ],
)
def test_a_municipality_is_found_by_either_form_of_its_name(name, asked):
    job = Job(
        id="sbb:1",
        source=SourceName.sbb,
        source_key="1",
        institution=name,
        title="Alım",
        official_url="https://example.test",
        positions=[Position(id="sbb:1#1", title="Mimar")],
    )
    wanted = Filter(field="institution", values=[asked])
    assert match_filter(wanted, job, job.positions[0]) == "match"
    other = Filter(field="institution", values=["Adıyaman Üniversitesi"])
    assert match_filter(other, job, job.positions[0]) == "no_match"
    assert [o.value for o in filter_options("institution", asked, [job])] == [name]


# --- ÖSYM codes and free combinations ----------------------------------------


def coded(codes, title="Mühendis", osym_code="302010136", province="Ardahan", ident="1"):
    position = Position(
        id=f"osym:1#{ident}",
        title=title,
        codes=codes,
        osym_code=osym_code,
        places=PlaceSet(provinces={province}),
    )
    job = Job(
        id="osym:1",
        source=SourceName.osym,
        source_key="1",
        institution="AFAD",
        title="KPSS-2026/2",
        official_url="https://example.test",
        code_round="KPSS-2026/2",
        positions=[position],
    )
    return Candidate(job=job, position=position, sources=[SourceName.osym], status=None)


def code(c, values, op="in", book=None):
    wanted = Filter(field="code", op=op, values=values)
    return match_filter(wanted, c.job, c.position, book)


@pytest.mark.parametrize("written", [["6506", "7257"], ["6506,7257"], ["kod 6506, kod 7257"]])
def test_codes_are_accepted_however_they_are_written(written):
    c = coded(["4689", "7257"])
    assert code(c, written) == "match"
    assert code(c, written, "all") == "no_match"
    assert code(coded(["6506", "7257", "4689"]), written, "all") == "match"


@pytest.mark.parametrize(
    ("row", "given", "result"),
    [
        (["4685", "4689", "7257"], ["4689", "7257"], "match"),  # education codes are alternatives
        (["4689", "7257"], ["4689"], "no_match"),
        (["4689", "7257", "6506"], ["4689", "7257"], "no_match"),
        (["4685", "7257"], ["4689", "7257"], "no_match"),
        (["7257"], ["4689", "7257"], "match"),
    ],
)
def test_only_means_the_row_asks_nothing_outside_the_given_codes(row, given, result):
    assert code(coded(row), given, "only") == result


def test_a_row_is_found_by_its_own_code():
    c = coded(["4689"])
    wanted = Filter(field="osym_code", values=["302010136"])
    assert match_filter(wanted, c.job, c.position) == "match"
    other = Filter(field="osym_code", values=["302010143"])
    assert match_filter(other, c.job, c.position) == "no_match"


def test_unreadable_code_input_is_kept_and_explained():
    c = coded(["4689"])
    wanted = Filter(field="code", values=["ehliyet"])
    assert match_filter(wanted, c.job, c.position) == "unknown"
    assert any("ehliyet" in note for note in filter_notes(wanted, c.job, c.position))


def test_a_code_missing_from_the_book_is_reported():
    c = coded(["4689"])
    book = CodeBook(round="KPSS-2026/2", codes={})
    wanted = Filter(field="code", values=["9999"])
    assert match_filter(wanted, c.job, c.position, book) == "no_match"
    assert any("9999" in note for note in filter_notes(wanted, c.job, c.position, book))


def test_codes_written_in_an_announcement_are_read():
    c = official("Nitelik kodu 4689, 6506 olanlar başvurabilir.")
    assert code(c, ["4689"]) == "match"
    assert code(c, ["6506", "4689"], "all") == "match"
    assert code(c, ["4001"]) == "unknown"
    assert code(c, ["4689", "6506"], "only") == "unknown"


def test_an_equivalent_requirement_answers_for_a_code():
    book = CodeBook(
        round="KPSS-2026/2",
        codes={
            "6506": QualificationCode(
                code="6506", text="B Sınıfı Sürücü Belgesi sahibi olmak.", level="ozel"
            )
        },
    )
    c = official("B sınıfı sürücü belgesi sahibi olmak.")
    c.job.clauses = [Clause(id="c1", text=c.job.text)]
    assert code(c, ["6506"], book=book) == "match"
    wanted = Filter(field="code", values=["6506"])
    assert any("6506" in note for note in filter_notes(wanted, c.job, c.position, book))
    silent = official("En az lise mezunu olmak.")
    assert code(silent, ["6506"], book=book) == "unknown"
    assert code(silent, ["6506"]) == "unknown"


def test_exclude_works_with_codes():
    rows = [coded(["4689"], ident="1"), coded(["4689", "6506"], ident="2")]
    goal = Goal(name="g", filters=[Filter(field="code", values=["6506"], effect="exclude")])
    assert [c.position.id for c in apply_filters(goal, rows).kept] == ["osym:1#1"]


def test_filters_of_one_group_are_alternatives():
    rows = [
        coded(["4689"], province="Ankara", ident="1"),
        coded(["4001"], province="İzmir", ident="2"),
        coded(["4001"], province="Van", ident="3"),
        coded(["6506"], province="İzmir", ident="4"),
    ]
    goal = Goal(
        name="g",
        filters=[
            Filter(field="province", values=["İzmir"], group="where"),
            Filter(field="province", values=["Ankara"], group="where"),
            Filter(field="code", values=["4001", "4689"]),
        ],
    )
    kept = [c.position.id for c in apply_filters(goal, rows).kept]
    assert kept == ["osym:1#1", "osym:1#2"]


def test_all_asks_for_every_value_of_a_multi_value_field():
    c = official("Gece vardiyasında güvenlik ve temizlik işlerinde çalışmak.")
    both = Filter(field="text", op="all", values=["güvenlik", "temizlik"])
    assert match_filter(both, c.job, c.position) == "match"
    missing = Filter(field="text", op="all", values=["güvenlik", "aşçı"])
    assert match_filter(missing, c.job, c.position) == "no_match"
    unclear = Filter(field="source", op="all", values=["osym", "sbb"])
    assert match_filter(unclear, c.job, c.position) == "unknown"


def test_a_row_with_codes_is_not_silent_about_a_licence():
    c = coded(["6506"])
    wanted = Filter(field="licence", values=["yok"])
    assert match_filter(wanted, c.job, c.position) != "match"


@pytest.mark.parametrize(
    ("clause", "result"),
    [
        ("Nitelik kodu 7302: Bakınız: Başvurma Özel Şartları - Şoför", "unknown"),
        ("Nitelik kodu 7302: Bakınız: Temizlik işlerini yapmak.", "match"),
        ("Nitelik kodu 7302: Bakınız: En az E sınıfı sürücü belgesi.", "unknown"),
    ],
)
def test_a_row_is_silent_only_when_every_code_text_was_read(clause, result):
    c = coded(["7302"])
    c.position.clauses = [Clause(id="k7302", text=clause)]
    assert match_filter(Filter(field="licence", values=["yok"]), c.job, c.position) == result


def test_code_options_are_found_by_an_everyday_word():
    book = CodeBook(
        round="KPSS-2026/2",
        codes={
            "6506": QualificationCode(
                code="6506", text="B Sınıfı Sürücü Belgesi sahibi olmak.", level="ozel"
            ),
            "6225": QualificationCode(
                code="6225", text="MEB onaylı Bilgisayar Sertifikası.", level="ozel"
            ),
        },
    )
    found = filter_options("code", "ehliyet", [coded(["6506", "6225"]).job], book)
    assert [o.value for o in found] == ["6506"]
    assert filter_options("code", "6225", [coded(["6506", "6225"]).job])[0].value == "6225"


def test_an_osym_row_has_its_own_employment_type():
    rows = [
        coded(["4001"], ident="1"),
        coded(["4001"], ident="2"),
        coded(["4001"], ident="3"),
    ]
    stated = ("MEMUR", "SÖZLEŞMELİ PERSONEL", "KİT SÖZLEŞMELİ PERSONEL")
    for c, kind in zip(rows, stated, strict=True):
        c.position.text = f"İstihdam şekli: {kind}\nTeşkilat: MERKEZ"
    job = rows[0].job
    job.positions = [c.position for c in rows]  # mixed types: the job states none
    for c in rows:
        c.job = job

    def kept(value):
        goal = Goal(name="g", filters=[Filter(field="job_type", values=[value])])
        return [c.position.id for c in apply_filters(goal, rows).kept]

    assert kept("memur") == ["osym:1#1"]
    assert kept("sozlesmeli") == ["osym:1#2", "osym:1#3"]
    assert kept("isci") == []
    assert (
        apply_filters(
            Goal(name="g", filters=[Filter(field="job_type", values=["memur"])]), rows
        ).unknown_counts
        == {}
    )
    found = {o.value: o.count for o in filter_options("job_type", None, [job])}
    assert found == {"memur": 1, "sozlesmeli": 1}


def test_a_borrowed_job_type_serves_the_job_type_filter_only() -> None:
    official = Job(
        id="sbb:a",
        source=SourceName.sbb,
        source_key="a",
        institution="ANKARA ÜNİVERSİTESİ",
        title="Personel Alımı",
        official_url="https://example.invalid/a",
    )
    row = Position(id="sbb:a#1", title="İşçi", borrowed_job_type=JobType.surekli_isci)
    workers = Filter(field="job_type", values=["isci"])
    assert match_filter(workers, official, row) == "match"
    # An official type wins, and nothing else reads the borrowed one.
    stated = official.model_copy(update={"job_type": JobType.memur})
    assert match_filter(workers, stated, row) == "no_match"
    assert match_filter(Filter(field="duration", values=["daimi"]), official, row) == "unknown"
    listed = filter_options("job_type", None, [official.model_copy(update={"positions": [row]})])
    assert [o.value for o in listed] == ["surekli_isci"]


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("Bu kadro/pozisyonda vardiya sistemi uygulanmaktadır.", "match"),
        ("Seyahate engeli olmamak.", "no_match"),
    ],
)
def test_only_does_not_count_a_code_that_is_information(text, result):
    c = coded(["4689", "7300"])
    c.position.clauses = [Clause(id="k7300", text=f"Nitelik kodu 7300: {text}")]
    assert code(c, ["4689"], "only") == result
    assert code(c, ["4689", "7300"], "all") == "match"
    goal = Goal(name="g", filters=[Filter(field="code", values=["7300"], effect="exclude")])
    assert not apply_filters(goal, [c]).kept


# --- A job asked for by its everyday name, a programme by another spelling -------

_LAB = ("Sağlık Laboratuvarı", "Tıbbi Laboratuvar", "Tıbbi Laboratuar Teknikleri")


def row(title, departments=(), codes=()):
    """A table row that states its programmes in a list or in its education codes."""
    c = candidate(title=title, details=PositionDetails(departments=list(departments)), text="")
    if codes:
        c.position.codes = [code for code, _ in codes]
        c.position.clauses = [Clause(id=f"k{code}", text=text) for code, text in codes]
    return c


def _code(names, code="3023"):
    return (code, f"Nitelik kodu {code}: {names} önlisans programlarının birinden mezun olmak.")


@pytest.mark.parametrize("wanted", ["Tıbbi Laboratuvar Teknikeri", "tıbbi laboratuvar teknisyeni"])
def test_a_job_name_is_found_in_the_programmes_of_the_row(wanted):
    for c in (
        row("SAĞLIK TEKNİKERİ", codes=[_code(", ".join(_LAB))]),
        row("SAĞLIK TEKNİKERİ", ["Tıbbi Laboratuvar Teknikleri"]),
        row("Laborant", ["Tıbbi Laboratuvar"]),
    ):
        f = flt("occupation", wanted)
        assert match_filter(f, c.job, c.position) == "match"
        (note,) = filter_notes(f, c.job, c.position)
        assert note.startswith(f"Kadro adı {c.position.title};")
        assert "Tıbbi Laboratuvar" in note and note.endswith("mezunu arıyor.")


@pytest.mark.parametrize(
    ("wanted", "title", "programmes"),
    [
        ("Laboratuvar Teknikeri", "SAĞLIK TEKNİKERİ", ["Tarımsal Laboratuvar"]),
        ("Tıbbi Laboratuvar Teknikeri", "SAĞLIK TEKNİKERİ", ["Patoloji Laboratuvar Teknikleri"]),
        ("Tıbbi Laboratuvar Teknikeri", "MEMUR", ["Tıbbi Laboratuvar"]),
        ("Elektrik Mühendisi", "Tekniker", ["Elektrik"]),
        ("Elektrik Teknikeri", "Mühendis", ["Elektrik Mühendisliği"]),
        ("Elektrik Teknikeri", "PERSONEL", ["Elektrik"]),
    ],
)
def test_a_job_name_does_not_reach_another_programme_or_title_family(wanted, title, programmes):
    c = row(title, programmes)
    assert outcome(c, "occupation", wanted) != "match"


def test_an_engineer_is_found_in_the_engineering_programme():
    c = row("Mühendis", ["Harita Mühendisliği"])
    assert outcome(c, "occupation", "Harita Mühendisi") == "match"


@pytest.mark.parametrize(
    "wanted",
    ["Tıbbi Laboratuvar Teknikerliği", "Tıbbi Laboratuvar Teknolojisi", "Tıbbi Laboratuvar"],
)
def test_an_ending_does_not_hide_the_same_programme(wanted):
    for c in (
        row("SAĞLIK TEKNİKERİ", codes=[_code("Tıbbi Laboratuvar Teknikleri")]),
        row("SAĞLIK TEKNİKERİ", ["Tıbbi Laboratuar Teknikleri"]),
    ):
        assert outcome(c, "department", wanted) == "match"


@pytest.mark.parametrize(
    "other",
    [
        "Laborant ve Veteriner Sağlık",
        "Patoloji Laboratuvar Teknikleri",
        "Tarımsal Laboratuvar",
    ],
)
def test_other_programmes_are_not_merged(other):
    c = row("SAĞLIK TEKNİKERİ", codes=[_code(other)])
    assert outcome(c, "department", "Tıbbi Laboratuvar Teknikerliği") == "no_match"


def test_a_code_with_a_single_programme_names_it():
    text = "Nitelik kodu 3249: Elektrik önlisans programından mezun olmak."
    c = row("TEKNİSYEN", codes=[("3249", text)])
    assert outcome(c, "occupation", "Elektrik Teknikeri") == "match"


# --- "Any programme" is only what the ad says --------------------------------


def _any_book() -> CodeBook:
    rows = {
        "2001": ("Ortaöğretim Kurumlarının herhangi bir alanından mezun olmak.", "ortaogretim"),
        "3001": ("Herhangi bir önlisans programından mezun olmak.", "onlisans"),
        "4001": ("Herhangi bir lisans programından mezun olmak.", "lisans"),
    }
    return CodeBook(
        round="KPSS-2026/2",
        codes={c: QualificationCode(code=c, text=t, level=v) for c, (t, v) in rows.items()},
    )


def _listing(text: str, level: str) -> Candidate:
    return candidate(details=PositionDetails(education=EducationLevel(level)), text=text)


@pytest.mark.parametrize(
    "wanted, level, text",
    [
        ("3001", "onlisans", "a) Herhangi bir ön lisans programından mezun olmak,"),
        ("3001", "onlisans", "-Herhangi bir ön lisans programlarının birinden\nmezun olmak"),
        ("4001", "lisans", "Herhangi bir lisans programından mezun olmak."),
        (
            "2001",
            "lise",
            "Ortaöğretim kurumlarının (lise ve dengi) herhangi bir alanından mezun olmak.",
        ),
    ],
)
def test_the_ads_own_any_programme_sentence_answers_the_code(wanted, level, text):
    c = _listing(text, level)
    assert code(c, [wanted], book=_any_book()) == "match"


@pytest.mark.parametrize(
    "level, text",
    [
        ("onlisans", ""),
        ("onlisans", "KPSS P93 puanı en az 70 olmak."),
        ("onlisans", "Güvenlik ve Koruma ön lisans programlarının birinden mezun olmak."),
        ("onlisans", "Özel Güvenlik ve Koruma ön lisans programından mezun olmak."),
        (
            "onlisans",
            "Herhangi bir ön lisans programından mezun olmak. Büro Yönetimi programından "
            "mezun olmak.",
        ),
        ("onlisans", "Herhangi bir lisans programından mezun olmak."),
        ("onlisans", "Herhangi bir sebeple görevden çıkarılmamış olmak; lise mezunu olmak."),
    ],
)
def test_knowing_only_the_level_is_not_any_programme(level, text):
    c = _listing(text, level)
    assert code(c, ["3001"], book=_any_book()) == "unknown"
