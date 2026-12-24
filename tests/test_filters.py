from datetime import date, datetime

import pytest

from kamu_ilan_mcp.filters import FIELDS, apply_filters, filter_options, match_filter
from kamu_ilan_mcp.models import (
    ISTANBUL,
    AlesRequirement,
    ApplicationMethod,
    Candidate,
    EducationLevel,
    Filter,
    Goal,
    InstitutionType,
    Job,
    JobType,
    PlaceSet,
    Position,
    PositionDetails,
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
    assert set(FIELDS) == set(CASES)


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
    c.position.clauses = []
    c.job.clauses = []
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
