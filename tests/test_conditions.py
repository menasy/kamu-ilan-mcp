from datetime import date, datetime

import pytest

from kamu_ilan_mcp.conditions import UNCLEAR, analyse, check, extract
from kamu_ilan_mcp.models import (
    ISTANBUL,
    AlesScore,
    ConditionKind,
    Education,
    EducationLevel,
    Experience,
    Job,
    Kpss,
    Language,
    PlaceSet,
    Position,
    PositionDetails,
    Profile,
    SourceName,
    Verdict,
)
from kamu_ilan_mcp.text import split_clauses

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)
DEADLINE = datetime(2027, 1, 7, 23, 59, tzinfo=ISTANBUL)


def make(
    text="",
    *,
    job_text="",
    source=SourceName.kariyer_kapisi,
    structured=None,
    closes_at=DEADLINE,
    positions=1,
):
    items = [
        Position(
            id=f"{source.value}:1#{n}",
            title="Büro Personeli",
            text=text,
            clauses=split_clauses(text, prefix=f"p{n}c"),
            places=PlaceSet(provinces={"Ankara"}),
            structured=structured or PositionDetails(),
        )
        for n in range(1, positions + 1)
    ]
    job = Job(
        id=f"{source.value}:1",
        source=source,
        source_key="1",
        institution="Kurum",
        title="Personel Alımı",
        official_url="https://example.test",
        closes_at=closes_at,
        text=job_text,
        clauses=split_clauses(job_text),
        positions=items,
    )
    return job, items[0]


def decided(job, position):
    """The conditions that were understood; "unclear" ones only hold a verdict open."""
    return [c for c in extract(job, position) if c.value.options != [UNCLEAR]]


def verdicts(text, profile, **kwargs):
    job, position = make(text, **kwargs)
    return {c.condition.kind.value: c.verdict for c in check(extract(job, position), profile, NOW)}


def overall(text, profile, **kwargs):
    found = verdicts(text, profile, **kwargs).values()
    if not found:
        return None
    if Verdict.not_met in found:
        return Verdict.not_met
    return Verdict.unknown if Verdict.unknown in found else Verdict.met


def edu(*levels, department=None):
    return [Education(level=EducationLevel(x), department=department) for x in levels]


def born(value):
    return Profile(birth_date=date.fromisoformat(value))


def kpss(kind, score, year=None):
    return Profile(kpss=[Kpss(type=kind, score=score, year=year)])


CONFIRMED = Profile(general_conditions_confirmed_on=date(2026, 12, 1))
EXAM_2027 = (
    "1- Sınavın yapılacağı yılın Ocak ayının birinci günü itibarıyla otuz beş yaşını "
    "doldurmamış olmak.\n2- 2027 yılında yapılacak giriş sınavına başvurmak."
)


@pytest.mark.parametrize(
    ("text", "profile", "expected"),
    [
        ("En az lise mezunu olmak.", Profile(educations=edu("lisans")), Verdict.met),
        ("Lise mezunu olmak.", Profile(educations=edu("lisans")), Verdict.unknown),
        (
            "1- Lise mezunu olmak.\n2- Herhangi bir önlisans mezuniyeti bulunmamak.",
            Profile(educations=edu("onlisans")),
            Verdict.not_met,
        ),
        ("KPSS P93 en az 70", kpss("P93", 74), Verdict.met),
        ("KPSS P93 en az 70", kpss("P3", 85), Verdict.not_met),
        ("35 yaşını doldurmamış olmak.", born("1992-01-07"), Verdict.unknown),
        ("35 yaşını doldurmamış olmak.", born("1992-01-06"), Verdict.not_met),
        ("01.01.1992 ve daha sonra doğanlar", born("1991-12-31"), Verdict.not_met),
        ("01.01.1992 ve daha sonra doğanlar", born("1992-01-01"), Verdict.met),
        (EXAM_2027, born("1992-01-01"), Verdict.met),
        (EXAM_2027, born("1991-12-31"), Verdict.not_met),
        (
            "2026 yılı KPSS (B) grubu P3 puan türünden en az 70 puan almış olmak.",
            kpss("P3", 80, 2024),
            Verdict.not_met,
        ),
        ("KPSS P3 en az 70", kpss("P3", 80, 2022), Verdict.unknown),
        ("Kamu haklarından mahrum bulunmamak.", CONFIRMED, Verdict.met),
        ("Kamu haklarından mahrum bulunmamak.", Profile(), Verdict.unknown),
        ("B sınıfı sürücü belgesine sahip olmak.", Profile(), Verdict.unknown),
        ("B veya E sınıfı", Profile(driving_licences=["E"]), Verdict.met),
        ("Kadın adaylar", Profile(), Verdict.unknown),
        (
            "Ankara ilinde ikamet ediyor olmak.",
            Profile(residence_province="Konya"),
            Verdict.not_met,
        ),
        ("Tercihen İngilizce bilmek.", Profile(), None),
    ],
)
def test_plan_outcomes(text, profile, expected):
    assert overall(text, profile) == expected


def test_structured_girmeyen_puani_sayilir_needs_no_kpss():
    details = PositionDetails(kpss_requirement="girmeyen_puani_sayilir", kpss_min=70)
    assert overall("", Profile(), source=SourceName.kamu_ik, structured=details) == Verdict.met


def test_structured_quota_is_unknown_without_disability_information():
    details = PositionDetails(quota_type="engelli")
    assert overall("", Profile(), source=SourceName.kamu_ik, structured=details) == Verdict.unknown


def test_structured_not_met_says_it_comes_from_kamu_ik():
    details = PositionDetails(gender="female")
    job, position = make(source=SourceName.kamu_ik, structured=details)
    (result,) = check(extract(job, position), Profile(gender="male"), NOW)
    assert result.verdict == Verdict.not_met
    assert result.condition.source == "structured"
    assert "Kamu İK" in result.reason
    assert "resmî ilan" in result.reason


@pytest.mark.parametrize("code", ["tamam", "tecil"])
@pytest.mark.parametrize("status", ["completed", "exempt", "postponed", "not_completed", None])
def test_kamu_ik_military_codes_are_never_decisive(code, status):
    details = PositionDetails(military=code)
    profile = Profile(gender="male", military_status=status)
    assert overall("", profile, source=SourceName.kamu_ik, structured=details) == Verdict.unknown


def test_not_stated_structured_fields_give_no_condition():
    job, position = make(source=SourceName.kamu_ik)
    assert decided(job, position) == []


def test_compound_clause_is_checked_but_not_complete():
    text = "En az lise mezunu olmak ve 5188 sayılı Kanuna göre güvenlik kartına sahip olmak."
    found = analyse(text)
    assert [c.kind for c in found.conditions] == [ConditionKind.education]
    assert not found.complete
    assert overall(text, Profile(educations=edu("ilkokul"))) == Verdict.not_met


def test_compound_of_two_known_conditions_is_complete():
    found = analyse("En az lise mezunu olmak ve Türkiye Cumhuriyeti vatandaşı olmak.")
    assert {c.kind for c in found.conditions} == {
        ConditionKind.education,
        ConditionKind.citizenship,
    }
    assert found.complete


@pytest.mark.parametrize(
    "text",
    [
        "Lise mezunu olmak veya 5 yıl deneyime sahip olmak.",
        "En az lise mezunu olmak ve güvenlik kartı almak veya askerliğini güvenlikte yapmak.",
        "Daha önce kamuda çalışanlar hariç 35 yaşını doldurmamış olmak.",
        "Lise mezunu olmamak.",
        "B sınıfı sürücü belgesine sahip olmak tercih sebebidir.",
        "35 yaşından gün almamış olmak.",
    ],
)
def test_unclear_sentences_stay_for_review(text):
    found = analyse(text)
    assert not found.complete


@pytest.mark.parametrize(
    "text",
    [
        "Tercih Sebebi Nitelikler\n\n• En az lisans mezunu olmak.",
        "Aşağıdaki şartlardan birine sahip olmak:\na) En az lisans mezunu olmak.\nb) Usta olmak.",
        "a) En az lisans mezunu olmak veya\nb) En az lise mezunu olmak.",
        "Kadın adaylar için;\na) En az lisans mezunu olmak.",
        "Kadın adaylar:",
    ],
)
def test_preferences_and_alternatives_never_reject(text):
    profile = Profile(educations=edu("ortaokul"), gender="male")
    assert overall(text, profile) in (None, Verdict.unknown)


def test_exception_elsewhere_drops_the_condition():
    text = "1- 35 yaşını doldurmamış olmak.\n2- Kamuda çalışmakta olanlar için yaş şartı aranmaz."
    assert overall(text, born("1970-01-01")) in (None, Verdict.unknown)


def test_conflicting_values_drop_the_kind():
    text = "1- En az lisans mezunu olmak.\n2- En az lise mezunu olmak."
    assert overall(text, Profile(educations=edu("ilkokul"))) in (None, Verdict.unknown)


SBB_TWO_ROWS = """GENEL ŞARTLAR
a) Türkiye Cumhuriyeti vatandaşı olmak.
UZMAN İÇİN ÖZEL ŞARTLAR
a) En az lisans mezunu olmak.
b) B sınıfı sürücü belgesine sahip olmak.
DESTEK PERSONELİ İÇİN ÖZEL ŞARTLAR
a) En az ön lisans mezunu olmak.
"""


@pytest.mark.parametrize("level", ["lise", "onlisans"])
def test_announcement_with_several_positions_is_never_rejected_by_one_row(level):
    profile = Profile(educations=edu(level), driving_licences=["M"])
    result = verdicts(SBB_TWO_ROWS, profile, source=SourceName.sbb)
    assert Verdict.not_met not in result.values()


def test_sbb_general_section_still_counts():
    text = "GENEL ŞARTLAR\na) 35 yaşını doldurmamış olmak."
    assert overall(text, born("1980-01-01"), source=SourceName.sbb) == Verdict.not_met


def test_sbb_general_condition_with_a_different_row_is_dropped():
    text = (
        "GENEL ŞARTLAR\na) 35 yaşını doldurmamış olmak.\n"
        "ÖZEL ŞARTLAR\na) Uzman için 30 yaşından büyük olmamak, yaş şartı aranmaz."
    )
    assert overall(text, born("1980-01-01"), source=SourceName.sbb) in (None, Verdict.unknown)


def test_parent_text_of_a_multi_position_job_is_read_strictly():
    parent = "Büro için:\na) En az lisans mezunu olmak."
    job, position = make("", job_text=parent, positions=2)
    assert decided(job, position) == []


def test_each_diploma_is_checked_with_its_own_department():
    text = "Üniversitelerin lisans düzeyinde Mimarlık bölümünden mezun olmak."
    profile = Profile(
        educations=[
            Education(level=EducationLevel.lisans, department="İşletme"),
            Education(level=EducationLevel.onlisans, department="Mimarlık"),
        ]
    )
    assert overall(text, profile) == Verdict.unknown
    profile.educations[0].department = "Mimarlık"
    assert overall(text, profile) == Verdict.met


def test_kpss_type_follows_the_diploma():
    text = "KPSS P3, P93 veya P94 puan türünden en az 70 puan almış olmak."
    profile = Profile(educations=edu("lisans"), kpss=[Kpss(type="P94", score=90)])
    assert overall(text, profile) == Verdict.not_met
    profile.educations.append(Education(level=EducationLevel.lise))
    assert overall(text, profile) == Verdict.met


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (
            "Türk Ceza Kanununun 53 üncü maddesinde belirtilen süreler geçmiş olsa bile; "
            "kasten işlenen bir suçtan dolayı bir yıl veya daha fazla süreyle hapis cezasına "
            "mahkûm olmamak.",
            ConditionKind.conviction,
        ),
        (
            "Sosyal Güvenlik Kurumundan emeklilik, yaşlılık veya malullük aylığı almamak "
            "(dul ve yetim aylığı hariç).",
            ConditionKind.pension,
        ),
        ("2) Kamu haklarından mahrum olmamak,", ConditionKind.public_rights),
        ("a) Türk vatandaşı olmak,", ConditionKind.citizenship),
        (
            "Erkek adaylar için askerlikle ilişiği bulunmamak (yapmış olmak, tecilli olmak "
            "veya muaf olmak).",
            ConditionKind.military,
        ),
        (
            "Son başvuru tarihi itibarıyla 35 (otuz beş) yaşını doldurmamış olmak.",
            ConditionKind.age,
        ),
        (
            "2026 yılı KPSS P94 puanı türünden en az 60 (altmış) puan almış olmak.",
            ConditionKind.kpss,
        ),
        ("B veya E sınıfı sürücü belgesine sahip olmak.", ConditionKind.licence),
        ("Ortaöğretim (lise ve dengi) kurumlarından mezun olmak.", ConditionKind.education),
        ("Cinsiyeti erkek olmak.", ConditionKind.gender),
        ("En az 2 (iki) yıl deneyime sahip olmak.", ConditionKind.experience),
        ("ALES'ten en az 70 puan almış olmak.", ConditionKind.ales),
        ("YDS'den en az 50 puan almış olmak.", ConditionKind.language),
    ],
)
def test_common_sentences_are_complete(text, kind):
    found = analyse(text)
    assert [c.kind for c in found.conditions] == [kind]
    assert found.complete


@pytest.mark.parametrize(
    ("text", "profile", "expected"),
    [
        ("En az 2 yıl deneyime sahip olmak.", Profile(), Verdict.unknown),
        (
            "En az 2 yıl deneyime sahip olmak.",
            Profile(experience=[Experience(field="x", years=1)]),
            Verdict.unknown,
        ),
        (
            "ALES'ten en az 70 puan almış olmak.",
            Profile(ales=[AlesScore(score=60, year=2025)]),
            Verdict.not_met,
        ),
        (
            "YDS'den en az 50 puan almış olmak.",
            Profile(languages=[Language(name="İngilizce", exam="YDS", score=60)]),
            Verdict.met,
        ),
        (
            "Askerliğini yapmış veya muaf olmak.",
            Profile(gender="male", military_status="postponed"),
            Verdict.not_met,
        ),
        ("Askerliğini yapmış veya muaf olmak.", Profile(gender="female"), Verdict.met),
        (
            "B sınıfı sürücü belgesine sahip olmak.",
            Profile(driving_licences=["C"]),
            Verdict.unknown,
        ),
        (
            "B sınıfı sürücü belgesine sahip olmak.",
            Profile(driving_licences=["A2"]),
            Verdict.not_met,
        ),
    ],
)
def test_checks(text, profile, expected):
    assert overall(text, profile) == expected


def test_age_without_deadline_is_unknown():
    assert overall("35 yaşını doldurmamış olmak.", born("1960-01-01"), closes_at=None) == (
        Verdict.unknown
    )


def test_reasons_are_turkish_and_present():
    job, position = make("En az lise mezunu olmak.")
    (result,) = check(extract(job, position), Profile(), NOW)
    assert result.reason
    assert result.condition.clause_id == "p1c1"


RANKED_KPSS = (
    "b) Ölçme, Seçme ve Yerleştirme Merkezi (ÖSYM) tarafından 2026 yılında yapılan, Kamu "
    "Personeli Seçme Sınavının KPSS (B) Grubu için KPSSP94 puan türünden asgari 60 (altmış) ve "
    "daha yukarı puan almak kaydıyla, müracaat edenlerin en yüksek puandan başlanarak "
    "sıralanması neticesinde alınacak personel sayısının 3 katı aday arasına girmek."
)


def test_ranked_kpss_sentence_gives_the_floor_but_stays_for_review():
    found = analyse(RANKED_KPSS)
    (condition,) = found.conditions
    assert condition.value.options == ["P94"]
    assert condition.value.minimum == 60
    assert condition.value.exam_years == [2026]
    assert not found.complete


@pytest.mark.parametrize(
    ("text", "level"),
    [
        (
            "Üniversitelerin ön lisans düzeyinde eğitim veren Büro Yönetimi bölümü ile bu bölüme "
            "denkliği Yükseköğretim Kurulu tarafından kabul edilmiş bölümlerden mezun olmak.",
            "onlisans",
        ),
        ("Herhangi bir ön lisans programından mezun olmak.", "onlisans"),
        (
            "Hukuk lisans programından ya da buna denkliği Yükseköğretim Kurulu tarafından "
            "onaylanmış programlardan mezun olmak.",
            "lisans",
        ),
        (
            "Ortaöğretim kurumlarının Ahşap Teknolojisi Alanı ve Dallarının herhangi birinden "
            "mezun olmak.",
            "lise",
        ),
    ],
)
def test_programme_sentences_give_the_level_and_stay_for_review(text, level):
    found = analyse(text)
    assert [c.value.levels for c in found.conditions] == [[EducationLevel(level)]]
    assert not found.complete


@pytest.mark.parametrize(
    "text",
    [
        "Lisans veya ön lisans programlarından mezun olmak.",
        "Tarih lisans programından ya da lise mezunu olup kurs bitirmiş olmak.",
        "Mimarlık yüksek lisans programından mezun olmak.",
        "Ortaöğretim kurumlarının aşçılık bölümünden mezun olmak ya da ustalık belgesi almak.",
    ],
)
def test_programme_sentences_with_other_levels_give_nothing(text):
    assert analyse(text).conditions == []


def test_licence_class_in_parentheses():
    profile = Profile(driving_licences=["B"])
    assert overall("En az (B) sınıfı sürücü belgesine sahip olmak.", profile) == Verdict.met


def test_position_text_is_not_judged_strictly_because_the_parent_has_text():
    job, position = make(
        "1- En az lise mezunu olmak.\n2- Mezuniyet belgesi sunulacaktır.",
        job_text="Duyurulur.",
        positions=2,
    )
    assert [c.kind for c in extract(job, position)] == [ConditionKind.education]


def test_position_heading_for_its_own_role_does_not_hide_its_conditions():
    text = "B- Özel Şartlar Teknisyen pozisyonu için:\n1) Cinsiyeti erkek olmak."
    assert overall(text, Profile(gender="female")) == Verdict.not_met


def test_other_rows_in_the_parent_do_not_cancel_a_positions_own_condition():
    job, position = make(
        "1- 35 yaşını doldurmamış olmak.",
        job_text="Uzman için yaş sınırı 40 olarak uygulanır.",
        positions=2,
    )
    assert [c.kind for c in decided(job, position)] == [ConditionKind.age]


def test_an_exception_in_the_parent_still_cancels():
    job, position = make(
        "1- 35 yaşını doldurmamış olmak.",
        job_text="Uzman adaylar için yaş şartı aranmaz.",
        positions=2,
    )
    assert decided(job, position) == []


def test_a_shared_mention_does_not_cancel_the_positions_own_statement():
    job, position = make(
        "1- 35 yaşını doldurmamış olmak.",
        job_text="GENEL ŞARTLAR\n1- 18 yaşını tamamlamış olmak.\n2- Yaş sınırı tabloda.",
        positions=2,
    )
    assert [c.clause_id for c in decided(job, position)] == ["p1c1"]


def test_tie_break_by_birth_date_is_not_an_age_rule():
    text = (
        "1- 35 yaşını doldurmamış olmak.\n"
        "2- Puan eşitliğinde doğum tarihi daha önce olana öncelik verilir."
    )
    assert overall(text, born("1970-01-01"), source=SourceName.sbb) == Verdict.not_met
    general = "GENEL ŞARTLAR\n" + text
    assert overall(general, born("1970-01-01"), source=SourceName.sbb) == Verdict.not_met


@pytest.mark.parametrize(
    "text",
    [
        "Askerlikle ilgisi bulunmamak, askerlik çağına gelmişse muvazzaf askerlik hizmetini "
        "yapmış yahut ertelenmiş veya yedek sınıfa geçirilmiş olmak.",
        "35 yaşını doldurmamış olmak, kamuda çalışanlar hariç.",
        "En az lise mezunu olmak, meslek lisesi mezunları ve üst öğrenim mezunu adaylar.",
    ],
)
def test_a_later_part_that_qualifies_the_first_cancels_it(text):
    assert analyse(text).conditions == []


def test_bare_military_wording_never_rejects_someone_not_yet_called_up():
    profile = Profile(gender="male", military_status="not_completed")
    assert overall("Askerlikle ilişiği bulunmamak.", profile) == Verdict.unknown


def test_a_kamu_ik_row_attached_to_an_official_job_keeps_its_structured_data():
    parent = "Büro için:\na) En az lisans mezunu olmak."
    details = PositionDetails(gender="female")
    job, position = make("", job_text=parent, source=SourceName.sbb, structured=details)
    position.id = "kamu_ik:abc#1"
    found = check(extract(job, position), Profile(gender="male"), NOW)
    (result,) = [c for c in found if c.condition.value.options != [UNCLEAR]]
    assert result.condition.source == "structured"
    assert "Kamu İK" in result.reason


def test_cached_extraction_follows_the_content():
    first, position = make("Kadın olmak.")
    second, other = make("Erkek olmak.")
    assert [c.value.options for c in extract(first, position)] == [["female"]]
    assert [c.value.options for c in extract(second, other)] == [["male"]]
    extract(first, position).clear()
    assert extract(first, position)


@pytest.mark.parametrize("source", [SourceName.sbb, SourceName.kariyer_kapisi])
def test_announcement_text_never_rejects_an_attached_row(source):
    job, position = make("", job_text="En az lisans mezunu olmak.", source=source)
    position.id = "kamu_ik:abc#1"
    assert decided(job, position) == []


# --- Whole-announcement text -------------------------------------------------

TABLE_JOB = """MÜNHAL KADROLARA AİT BİLGİLER
Merkez Teşkilatı Muhasebeci Muhasebe ve Finans Yönetimi, Maliye 3
I. BAŞVURU ŞARTLARI
1. Üniversitelerin lisans düzeyinde eğitim veren tabloda belirtilen bölümlerden mezun olmak,
2. 2026 yılında yapılan Kamu Personel Seçme Sınavı'nın KPSSP3 puan türünden \
en az 60 (altmış) puan almış olmak.
II. BAŞVURU ŞEKLİ
1. Adaylar KPSS sonuçlarına göre en yüksek puandan başlanarak sözlü sınava çağrılacaktır.
2. Puanların eşit olması halinde mezuniyet tarihi önce olana öncelik verilecektir."""

ROWS_JOB = """Kadro tablosu
-Herhangi bir ön lisans programlarının birinden mezun olmak.
Erkek P93 70 2 Zabıta Memuru
-Lisans düzeyinde eğitim veren fakültelerin işletme programlarının birinden mezun olmak,
Kadın P3 70
1. BAŞVURU GENEL ŞARTLARI:
a) Türk vatandaşı olmak,
2. BAŞVURU ÖZEL ŞARTLARI:
a) 2026 yılı KPSS sınavına girmiş olmak ve tabloda belirtilen asgari KPSS puanını almış olmak,
b) Sınavın yapıldığı tarihte 30 yaşını doldurmamış olmak,"""


def kinds_by_verdict(text, profile, **kwargs):
    job, position = make("", job_text=text, source=SourceName.sbb, **kwargs)
    found = {}
    for result in check(extract(job, position), profile, NOW):
        found.setdefault(result.condition.kind.value, set()).add(result.verdict)
    return found


def test_a_condition_every_row_shares_is_read_from_the_announcement():
    profile = Profile(educations=edu("lise"), kpss=kpss("P94", 90, 2026).kpss)
    found = kinds_by_verdict(TABLE_JOB, profile)
    assert found["education"] == {Verdict.not_met}
    assert found["kpss"] == {Verdict.not_met}


def test_rows_with_different_conditions_are_unknown_never_not_met():
    profile = Profile(educations=edu("lise"), birth_date=date(1980, 1, 1), gender="female")
    found = kinds_by_verdict(ROWS_JOB, profile)
    for kind in ("education", "kpss", "age", "gender"):
        assert found[kind] == {Verdict.unknown}, kind


def test_an_unread_requirement_is_unknown_and_named():
    job, position = make("Yaş şartı: 35 yaşından gün almamış bulunmak.")
    (result,) = check(extract(job, position), born("2000-01-01"), NOW)
    assert result.verdict == Verdict.unknown
    assert result.condition.clause_id == "p1c1"
    assert "yaş" in result.reason


@pytest.mark.parametrize(
    "text",
    [
        "Diploma veya mezuniyet belgesinin aslı veya onaylı örneği.",
        "KPSS sonuç belgesinin bilgisayar çıktısı.",
        "Adaylar KPSS puanlarına göre en yüksek puandan başlanarak sıralanacaktır.",
        "Askerlik durum belgesi.",
        "Lise mezunu olmak tercih sebebidir.",
    ],
)
def test_wording_that_requires_nothing_adds_no_condition(text):
    job, position = make(text)
    assert decided(job, position) == []


def test_an_unread_military_clause_does_not_hold_back_women():
    job, position = make("Askerlik hizmetini falanca şekilde yapmış olmak gerekir ama.")
    (result,) = check(extract(job, position), Profile(gender="female"), NOW)
    assert result.verdict == Verdict.met


def test_the_civil_service_military_wording_is_read():
    text = (
        "Erkek adaylar için askerlik durumu itibariyle; askerlikle ilgisi bulunmamak veya "
        "askerlik çağına gelmemiş bulunmak ya da askerlik çağına gelmiş ise muvazzaf askerlik "
        "hizmetini yapmış yahut ertelenmiş veya yedek sınıfa geçirilmiş olmak,"
    )
    done = Profile(gender="male", military_status="completed")
    assert verdicts(text, done) == {"military": Verdict.met}
    assert analyse(text).complete
    open_ = Profile(gender="male", military_status="not_completed")
    assert verdicts(text, open_) == {"military": Verdict.unknown}


def test_level_names_are_capitalised_in_turkish():
    job, position = make("İlkokul mezunu olmak.")
    (result,) = check(extract(job, position), Profile(educations=edu("ilkokul")), NOW)
    assert result.reason.startswith("İlkokul")


ROW = """B- Özel Şartlar Büro pozisyonu için:
1) Üniversitelerin ön lisans düzeyinde eğitim veren büro yönetimi bölümünden mezun olmak.
2) 2026 yılı KPSS P93 puanı türünden en az 70 puan almış olmak."""
LISTING = f"""A- Genel Şartlar
1) Türkiye Cumhuriyeti vatandaşı olmak.
B- Özel Şartlar Şoför pozisyonu için:
1) Cinsiyeti erkek olmak.
{ROW}
3) Belirtilen öğrenim düzeyinden mezun olmak."""


def test_a_row_with_its_own_wording_is_not_held_back_by_the_other_rows():
    job, position = make(ROW, job_text=LISTING, positions=2)
    unclear = [c for c in extract(job, position) if c.value.options == [UNCLEAR]]
    assert unclear == []


def test_a_reference_alone_stays_unclear():
    job, position = make("1) Belirtilen öğrenim düzeyinden mezun olmak.")
    (result,) = check(extract(job, position), Profile(educations=edu("lise")), NOW)
    assert result.verdict == Verdict.unknown


def test_a_score_that_grants_no_right_is_not_a_requirement():
    job, position = make("KPSS'de yüksek puan almak, yerleştirmede tek başına hak kazandırmaz.")
    assert extract(job, position) == []


def test_an_unsectioned_announcement_is_not_taken_for_a_list_of_rows():
    shared = (
        "1) Yazılı sınav günü itibarıyla 35 yaşını doldurmamış olmak.\n"
        "2) Belirtilen öğrenim düzeyinden mezun olmak."
    )
    job, position = make(
        "1) Belirtilen öğrenim düzeyinden mezun olmak.", job_text=shared, positions=2
    )
    assert "age" in {c.kind.value for c in extract(job, position)}


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Sınava KPSSP3 puan türünden 60 ve daha yukarı puan alanlar başvurabilecektir.", "kpss"),
        ("Kanunun 40’ıncı maddesindeki yaş şartlarını taşımak,", "age"),
        ("Yerleştirme doğrudan KPSS puan sıralamasına göre yapılacaktır.", "kpss"),
    ],
)
def test_more_requirement_wordings_are_not_passed_over(text, kind):
    job, position = make(text)
    (result,) = check(extract(job, position), Profile(), NOW)
    assert (result.condition.kind.value, result.verdict) == (kind, Verdict.unknown)


@pytest.mark.parametrize(
    "text",
    [
        "Dört yıllık bir fakülte diplomasına sahip olmak.",
        "Meslek yüksekokulu eğitimini tamamlamış olmak.",
        "Lisans öğrenimini bitirmiş olmak ve deneyimli olmak gerekir.",
    ],
)
def test_a_degree_worded_without_graduation_is_still_a_requirement(text):
    job, position = make(text)
    found = check(extract(job, position), Profile(educations=edu("lise")), NOW)
    assert found and all(r.verdict != Verdict.met for r in found if r.condition.kind == "education")
    assert "education" in {r.condition.kind.value for r in found}


# --- Extreme values ----------------------------------------------------------


@pytest.mark.parametrize("age", [1, 13, 81, 99999])
def test_an_age_limit_outside_working_life_is_ignored(age):
    job, position = make(
        "",
        source=SourceName.kamu_ik,
        structured=PositionDetails(age_max=age, age_min=age),
    )
    assert check(extract(job, position), born("2000-01-01"), NOW) == []


@pytest.mark.parametrize("born_on", ["0001-01-01", "9990-12-31"])
def test_any_birth_year_is_compared_without_error(born_on):
    job, position = make("18 yaşını doldurmuş olmak ve 35 yaşını doldurmamış olmak.")
    check(extract(job, position), born(born_on), NOW)


def test_a_sentence_too_long_to_analyse_stays_unclear():
    text = "En az lise mezunu olmak " + "ve çalışkan olmak " * 200
    job, position = make(text)
    (result,) = check(extract(job, position), Profile(educations=edu("lise")), NOW)
    assert result.verdict == Verdict.unknown


# --- Wordings that must never reject -----------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Aşağıdaki durumlarda başvuru yapılamaz:\na) Kadın aday olmak.\nb) Erkek aday olmak.",
        "BAŞVURU YAPAMAYACAK OLANLAR\n- Kadın adaylar\n- Erkek adaylar",
        "Aşağıdaki niteliklere sahip olanlara öncelik verilecektir.\na) En az lisans mezunu olmak.",
        "ÖNCELİK SEBEPLERİ\n- Kadın adaylar\n- En az lisans mezunu olmak.",
        "TERCİH SEBEBİ\n- En az lisans mezunu olmak.\n- Erkek aday olmak.",
        "a) En az lisans mezunu olmak,\nb) veya en az 5 yıl deneyim sahibi olmak.",
        "a) KPSS P93 puan türünden en az 70 puan almak,\nb) veya en az 5 yıl deneyimli olmak.",
        "ERKEK ADAYLAR\na) Askerlikle ilişiği bulunmamak.",
    ],
)
@pytest.mark.parametrize("source", [SourceName.kariyer_kapisi, SourceName.sbb])
def test_negated_preferred_and_alternative_wording_never_rejects(text, source):
    profile = Profile(educations=edu("lise"), gender="female", kpss=kpss("P93", 40, 2026).kpss)
    job, position = make(text, source=source)
    found = check(extract(job, position), profile, NOW)
    assert all(r.verdict != Verdict.not_met for r in found), found


def test_a_military_item_still_binds_the_men_it_is_about():
    text = "ERKEK ADAYLAR\na) Askerlik hizmetini yapmış olmak."
    profile = Profile(gender="male", military_status="not_completed")
    assert verdicts(text, profile)["military"] == Verdict.not_met


@pytest.mark.parametrize(
    "text",
    [
        "KPSS puanı olmayanların başvuruları kabul edilmeyecektir.",
        "KPSS sınavına girmemiş olanlar değerlendirilmeyecektir.",
        "KPSS puanı olmayanlar sayılmaz.",
        "KPSS puanı olmayan adayların başvurusu kabul edilmez.",
        "KPSS puanı olmayan adayların başvurusu geçersiz sayılacaktır.",
        "KPSS sınavına girmemiş olanların başvuruları yapılmamış sayılacaktır.",
        "KPSS puanı olmayanların başvuruları reddedilmiş sayılacaktır.",
        "KPSS puanı olmayan adaylar başarısız sayılacaktır.",
        "KPSS puanı 70 puandan az veya KPSS puanı olmayanlar elenmiş sayılır.",
    ],
)
def test_a_refusal_never_reads_as_kpss_not_mandatory(text):
    job, position = make(text)
    found = extract(job, position)
    assert not any(c.value.not_mandatory for c in found)
    (result,) = check(found, Profile(), NOW)
    assert (result.condition.kind, result.verdict) == (ConditionKind.kpss, Verdict.unknown)


@pytest.mark.parametrize(
    "text",
    [
        "KPSS puanı olmayan adayların KPSS puanı 70 (yetmiş) olarak değerlendirilir.",
        "KPSS puanı olmayan adayların puanı 70 olarak kabul edilecektir.",
        "KPSS puanı olmayan adayın KPSS puanı 70 olarak dikkate alınacaktır.",
        "KPSS sınavına girmemiş olanlar 60 puan almış sayılacaktır.",
        "KPSS puanı olmayan adayların başvuruları da kabul edilecektir.",
    ],
)
def test_a_score_or_an_application_given_to_those_without_one_means_not_mandatory(text):
    job, position = make(text)
    (found,) = extract(job, position)
    assert found.value.not_mandatory


@pytest.mark.parametrize("written", ["KPSS P93", "P-93", "p 93", "KPSSP93", "P93"])
def test_kpss_types_compare_however_they_are_written(written):
    job, position = make(
        "", source=SourceName.kamu_ik, structured=PositionDetails(kpss_types=[written], kpss_min=60)
    )
    for held in ("P93", written):
        (result,) = check(extract(job, position), kpss(held, 70, 2026), NOW)
        assert result.verdict == Verdict.met, (written, held)


def test_a_dashed_kpss_type_is_read_from_the_text():
    text = "2026 KPSS P-93 puan türünden en az 60 puan almış olmak."
    assert verdicts(text, kpss("P93", 70, 2026)) == {"kpss": Verdict.met}


@pytest.mark.parametrize(
    ("held", "wanted", "verdict"),
    [
        ("D", "E", Verdict.met),
        ("DE", "E", Verdict.met),
        ("CE", "E", Verdict.unknown),
        ("CE", "D", Verdict.unknown),
        ("E", "D", Verdict.unknown),
        ("B", "E", Verdict.not_met),
    ],
)
def test_old_and_new_licence_classes(held, wanted, verdict):
    job, position = make(f"{wanted} sınıfı sürücü belgesine sahip olmak.")
    (result,) = check(extract(job, position), Profile(driving_licences=[held]), NOW)
    assert result.verdict == verdict


# --- A Kamu İK row beside a readable announcement ----------------------------


def attached_row(text, structured, status="ok"):
    job, position = make("", job_text=text, source=SourceName.sbb, structured=structured)
    job.text_status = status
    return job, position.model_copy(update={"id": "kamu_ik:abc#1", "text": "", "clauses": []})


def test_a_kamu_ik_field_never_overrides_what_the_announcement_mentions():
    text = "35 yaşını doldurmamış olmak. Daha önce çalışanlarda yaş şartı aranmaz."
    details = PositionDetails(age_max=35, gender="male")
    job, position = attached_row(text, details)
    found = check(extract(job, position), born("1970-01-01"), NOW)
    assert all(r.condition.source != "structured" for r in found if r.condition.kind == "age")
    assert all(r.verdict != Verdict.not_met for r in found)
    # The announcement says nothing about gender, so the row's field still counts.
    assert any(r.condition.kind == "gender" and r.condition.source == "structured" for r in found)


def test_a_kamu_ik_field_counts_when_the_announcement_was_not_read():
    job, position = attached_row("Yaş şartı vardır.", PositionDetails(age_max=35), "missing")
    assert any(c.source == "structured" for c in extract(job, position))


# --- Judging one chosen diploma ----------------------------------------------


def test_the_judgement_can_be_narrowed_to_chosen_diplomas():
    profile = Profile(educations=[*edu("lise"), *edu("onlisans")])
    job, position = make("Ön lisans mezunu olmak.")
    conditions = extract(job, position)
    assert check(conditions, profile, NOW)[0].verdict == Verdict.met
    assert check(conditions, profile, NOW, education_indexes=[0])[0].verdict == Verdict.not_met
    assert check(conditions, profile, NOW, education_indexes=[1])[0].verdict == Verdict.met
    assert check(conditions, profile, NOW, education_indexes=[])[0].verdict == Verdict.unknown


def test_narrowing_never_hides_a_higher_diploma_from_an_exclusion():
    profile = Profile(educations=[*edu("lise"), *edu("lisans")])
    for text in ("Lisans mezuniyeti bulunmamak.", "Yalnız lise mezunu olmak."):
        job, position = make(text)
        found = check(extract(job, position), profile, NOW, education_indexes=[0])
        assert Verdict.not_met in [r.verdict for r in found], text
