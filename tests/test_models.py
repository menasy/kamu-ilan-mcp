from datetime import date, datetime

import pytest
from pydantic import ValidationError

from kamu_ilan_mcp.models import (
    ISTANBUL,
    Clause,
    ClauseReview,
    EducationLevel,
    Filter,
    Goal,
    Job,
    MergedJob,
    Position,
    PositionDetails,
    Profile,
    ReviewGroup,
    SourceName,
    Status,
    Verdict,
)
from kamu_ilan_mcp.sources.base import JobRef, SourceError


def test_enum_values_are_stable() -> None:
    assert [s.value for s in SourceName] == ["sbb", "kariyer_kapisi", "kamu_ik"]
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
        "100000001460",  # twelve digits
        "100  00000146",  # double space
    ],
)
def test_other_numbers_stay_allowed(value: str) -> None:
    assert Profile(facts={"telefon": value}).facts == {"telefon": value}


def test_merged_job_warning_lists_default_to_empty() -> None:
    fields = MergedJob.model_fields
    assert fields["possible_duplicates"].get_default(call_default_factory=True) == []
    assert fields["related_notices"].get_default(call_default_factory=True) == []
