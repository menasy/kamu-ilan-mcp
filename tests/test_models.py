import time
from datetime import date, datetime

import pytest
from pydantic import BaseModel, ValidationError

from kamu_ilan_mcp.models import (
    ISTANBUL,
    STORED,
    Clause,
    ClauseReview,
    CodeBook,
    EducationLevel,
    Filter,
    Goal,
    Job,
    MergedJob,
    Position,
    PositionDetails,
    Profile,
    QualificationCode,
    ReviewGroup,
    SourceName,
    Status,
    TrackedJob,
    Verdict,
    refuse_national_id,
)
from kamu_ilan_mcp.sources.base import JobRef, SourceError


def test_enum_values_are_stable() -> None:
    assert [s.value for s in SourceName] == ["sbb", "kariyer_kapisi", "kamu_ik", "osym"]
    assert [v.value for v in Verdict] == ["met", "not_met", "unknown", "not_a_condition"]
    assert [s.value for s in Status] == ["eligible", "maybe", "not_eligible"]
    assert [e.value for e in EducationLevel] == [
        "okur_yazar",
        "ilkokul",
        "ortaokul",
        "lise",
        "onlisans",
        "lisans",
        "yuksek_lisans",
        "doktora",
    ]


def test_every_profile_field_is_optional() -> None:
    profile = Profile()
    assert profile.educations == []
    assert profile.general_conditions_confirmed_on is None
    assert profile.disability is None


@pytest.mark.parametrize(
    "key",
    ["TC Kimlik No", "T.C. kimlik numarası", "tckn", "e-Devlet şifresi", "Parola", "password"],
)
def test_profile_rejects_identity_numbers_and_passwords_in_facts(key: str) -> None:
    with pytest.raises(ValidationError) as error:
        Profile(facts={key: "12345678901"})
    assert "12345678901" not in str(error.value)


def test_profile_rejects_unknown_keys_such_as_identity_number() -> None:
    with pytest.raises(ValidationError) as error:
        Profile.model_validate({"tc_kimlik_no": "12345678901"})
    assert "12345678901" not in str(error.value)


def test_profile_keeps_reusable_answers() -> None:
    assert Profile(facts={"5188 kartı": "yok"}).facts == {"5188 kartı": "yok"}


@pytest.mark.parametrize("verdict", [Verdict.not_met, Verdict.unknown])
def test_negative_answers_need_a_reason(verdict: Verdict) -> None:
    with pytest.raises(ValidationError):
        ReviewGroup(verdict=verdict, clause_ids=["c1"])
    with pytest.raises(ValidationError):
        ClauseReview(clause_id="c1", verdict=verdict, reason="  ")


def test_positive_answers_need_no_reason() -> None:
    assert ReviewGroup(verdict=Verdict.met, clause_ids=["c1"]).reason == ""


def test_job_survives_json_round_trip() -> None:
    job = Job(
        id="kamu_ik:abc",
        source=SourceName.kamu_ik,
        source_key="abc",
        institution="Kurum",
        title="İlan",
        closes_at=datetime(2026, 12, 28, 17, 0, tzinfo=ISTANBUL),
        published=date(2026, 12, 22),
        official_url="https://www.kamuik.com/x",
        positions=[
            Position(
                id="kamu_ik:abc:1",
                title="Mimar",
                clauses=[Clause(id="p1c1", text="x")],
                structured=PositionDetails(education=EducationLevel.lisans, kpss_types=["P3"]),
            )
        ],
    )
    assert Job.model_validate_json(job.model_dump_json()) == job


def test_times_must_carry_a_zone() -> None:
    with pytest.raises(ValidationError):
        Job(
            id="sbb:1",
            source=SourceName.sbb,
            source_key="1",
            institution="K",
            title="İ",
            official_url="https://kamuilan.sbb.gov.tr/",
            closes_at=datetime(2026, 1, 1, 0, 0),
        )


def test_goal_and_filter_defaults() -> None:
    goal = Goal(name="Temizlik")
    other = Goal(name="Temizlik")
    assert goal.id != other.id
    assert (goal.active, goal.sort, goal.limit, goal.show_not_eligible) == (True, "best", 10, False)
    f = Filter(field="province", values=["Ankara"])
    assert (f.op, f.effect, f.active, f.include_unknown) == ("in", "must", True, False)
    assert Filter(field="made_up_later", values=["x"]).field == "made_up_later"


def test_source_types() -> None:
    ref = JobRef(key="k", title="t", url="https://x.example", published=None, fingerprint="f")
    assert ref.key == "k"
    error = SourceError("blocked", "403")
    assert (error.kind, str(error)) == ("blocked", "403")


VALID_ID = "10000000146"


@pytest.mark.parametrize(
    "value",
    [VALID_ID, "100 000 001 46", "1 0 0 0 0 0 0 0 1 4 6", f"TC:{VALID_ID}.", f"sira 12 {VALID_ID}"],
)
@pytest.mark.parametrize("field", ["facts", "certificates"])
def test_profile_rejects_a_national_id_in_values(field: str, value: str) -> None:
    data = {"facts": {"not": value}} if field == "facts" else {"certificates": [value]}
    with pytest.raises(ValidationError) as error:
        Profile.model_validate(data)
    assert "T.C. kimlik numarası ve şifre kaydedilmez." in str(error.value)
    assert value not in str(error.value)


@pytest.mark.parametrize(
    "value",
    [
        "05321234567",  # phone: starts with 0
        "+90 532 123 45 67",
        "10000000147",  # wrong last check digit
        "10000000156",  # wrong tenth digit
        "0090 532 123 45 67",
        "0 532 123 45 67",
        "(0532) 123-45-67",
        "12.03.1995 - 14.05.2000",
        "kariyer_kapisi:12345678-1000-0000-0146-123456789012#2",
        "sbb:0123456789abcdef",
        "kamu_ik:1000000014#1",
        "Kriptoloji ve şifreleme eğitimi",
        "Parola yönetimi sertifikası aldım",
        "şifre bilimi",
    ],
)
def test_other_numbers_stay_allowed(value: str) -> None:
    assert Profile(facts={"telefon": value}).facts == {"telefon": value}


def test_merged_job_warning_lists_default_to_empty() -> None:
    fields = MergedJob.model_fields
    assert fields["possible_duplicates"].get_default(call_default_factory=True) == []
    assert fields["related_notices"].get_default(call_default_factory=True) == []


@pytest.mark.parametrize(
    "value",
    [
        "100  000 001 46",
        "100-000-001-46",
        "100.000.001.46",
        "100\n00000146",
        "100\t00000146",
        "1000\u200b0000146",
        "100000001460",  # one digit too many
        "010000000146",
        VALID_ID.translate({ord(c): ord(c) + 0xFEE0 for c in "0123456789"}),  # full width
    ],
)
def test_a_national_id_is_refused_however_it_is_written(value: str) -> None:
    with pytest.raises(ValueError, match="kaydedilmez"):
        refuse_national_id(value)


def test_a_phone_number_with_the_country_code_is_never_taken_for_an_id() -> None:
    start = "905321234"
    digits = [int(c) for c in start]
    tenth = (sum(digits[0:9:2]) * 7 - sum(digits[1:8:2])) % 10
    looks_valid = f"{start}{tenth}{(sum(digits) + tenth) % 10}"  # an ID by its digits
    refuse_national_id(f"+{looks_valid}7")


@pytest.mark.parametrize(
    "value",
    [
        "şifrem: Abc123!",
        "parola = 1234",
        "e-devlet şifresi: xyz",
        "Password: hunter2",
        "şifrem abc123",
        "my password is hunter2",
    ],
)
def test_password_like_text_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="kaydedilmez"):
        refuse_national_id(value)


@pytest.mark.parametrize(
    "data",
    [
        {"facts": {"not": "şifrem: Abc123"}},
        {"facts": {VALID_ID: "x"}},
        {"certificates": ["parola: abc"]},
        {"educations": [{"level": "lisans", "department": VALID_ID}]},
        {"experience": [{"field": "şifrem: 12", "years": 1}]},
        {"languages": [{"name": VALID_ID}]},
    ],
)
def test_every_profile_text_is_checked(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="kaydedilmez") as error:
        Profile.model_validate(data)
    assert VALID_ID not in str(error.value) and "Abc123" not in str(error.value)


def test_goal_texts_are_checked() -> None:
    for data in (
        {"name": VALID_ID},
        {"name": "a", "filters": [{"field": "x", "values": [VALID_ID]}]},
    ):
        with pytest.raises(ValidationError, match="kaydedilmez") as error:
            Goal.model_validate(data)
        assert VALID_ID not in str(error.value)


def _tracked(note: str) -> dict[str, object]:
    return {"job_id": "sbb:1", "state": "saved", "note": note, "updated_at": "2026-12-24T12:00:00Z"}


@pytest.mark.parametrize(
    ("model", "data", "message"),
    [
        (Profile, {"facts": {str(n): "x" for n in range(201)}}, "en fazla 200 öğe"),
        (Profile, {"certificates": ["x"] * 201}, "en fazla 200 öğe"),
        (Profile, {"facts": {"a": "x" * 2001}}, "en fazla 2000 karakter"),
        (Profile, {"facts": {"a" * 201: "x"}}, "en fazla 200 karakter"),
        (Goal, {"name": "x" * 201}, "en fazla 200 karakter"),
        (Goal, {"name": "a", "filters": [{"field": "x", "values": []}] * 51}, "en fazla 50"),
        (Goal, {"name": "a", "filters": [{"field": "x", "values": ["y"] * 201}]}, "en fazla 200"),
        (TrackedJob, _tracked("x" * 2001), "en fazla 2000 karakter"),
    ],
)
def test_user_data_has_upper_bounds(
    model: type[BaseModel], data: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message) as error:
        model.model_validate(data)
    assert "xxxxxxxxxx" not in str(error.value)
    model.model_validate(data, context=STORED)  # what is already saved still loads


def test_hostile_text_is_checked_quickly() -> None:
    for text in ("1" * 200_000, "1 " * 100_000, "1.-" * 60_000, "sifre " * 30_000, "a" * 200_000):
        started = time.process_time()
        refuse_national_id(text)
        assert time.process_time() - started < 1.0, text[:10]


# --- qualification codes -----------------------------------------------------


def test_a_code_book_keeps_the_meaning_of_each_code_per_round() -> None:
    code = QualificationCode(
        code="7302", text="Bakınız: Başvurma Özel Şartları - Şoför", level="ozel"
    )
    book = CodeBook(round="KPSS-2026/2", codes={code.code: code})
    assert CodeBook.model_validate_json(book.model_dump_json()) == book
    assert code.programs == [] and code.detail == ""


def test_positions_jobs_and_profiles_carry_codes() -> None:
    position = Position(id="osym:x#1", title="Teknisyen")
    assert position.codes == [] and position.osym_code is None
    job = Job(
        id="sbb:x",
        source=SourceName.sbb,
        source_key="x",
        institution="A",
        title="B",
        official_url="https://osym.gov.tr/x",
    )
    assert job.code_round is None
    profile = Profile(codes=[" 4001 ", "6506", ""], codes_not_met=["7225"])
    assert profile.codes == ["4001", "6506"] and profile.codes_not_met == ["7225"]
    with pytest.raises(ValidationError):
        Profile(codes=["1"] * 201)


def test_filters_accept_the_new_operators_and_a_group() -> None:
    for op in ("all", "only"):
        assert Filter(field="code", op=op, values=["6506"], group="a").group == "a"
    stored = Filter.model_validate({"field": "province", "values": ["Ankara"]})
    assert stored.group is None
