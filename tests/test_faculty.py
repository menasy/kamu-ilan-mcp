"""The faculty of a diploma: saving, asking, and no military questions for women."""

# ruff: noqa: F811  (the ctx fixture is shared with the server tests)

import json

import pytest
from mcp import Client
from pydantic import ValidationError

from kamu_ilan_mcp.conditions import check, extract
from kamu_ilan_mcp.eligibility import clauses_to_review
from kamu_ilan_mcp.faculty import normalise
from kamu_ilan_mcp.models import (
    Education,
    EducationLevel,
    PositionDetails,
    Profile,
    SourceName,
    Verdict,
)
from kamu_ilan_mcp.store import Store

from .test_conditions import NOW, make
from .test_server import call, ctx, error, text_of  # noqa: F401
from .test_setup import Person, setup

pytestmark = pytest.mark.anyio

YBS = "Yönetim Bilişim Sistemleri"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def diploma(faculty=None, department=YBS, level="lisans"):
    return Education(level=EducationLevel(level), department=department, faculty=faculty)


@pytest.mark.parametrize(
    ("written", "name"),
    [
        ("İİBF", "İktisadi ve İdari Bilimler"),
        ("i.i.b.f.", "İktisadi ve İdari Bilimler"),
        ("iktisadi idari", "İktisadi ve İdari Bilimler"),
        ("İktisadi ve İdari Bilimler Fakültesi", "İktisadi ve İdari Bilimler"),
        ("uygulamalı bilimler fak.", "Uygulamalı Bilimler"),
        ("SBF", "Siyasal Bilgiler"),
        ("İşletme Fakültesi", "İşletme"),
        ("İşletme ve Yönetim Bilimleri", "İşletme ve Yönetim Bilimleri"),
        ("Denizcilik Fakültesi", "Denizcilik"),
        # A faculty the list does not hold is kept when it is named as one.
        ("Balıkçılık Teknolojisi Fakültesi", "Balıkçılık Teknolojisi"),
    ],
)
def test_ordinary_spellings_are_understood(written, name):
    assert normalise(written) == name


@pytest.mark.parametrize("written", ["İF", "bilimler", "fakülte", "uygulamalı", "?", "İİ"])
def test_an_unclear_name_is_asked_back(written):
    assert normalise(written) is None
    with pytest.raises(ValidationError, match="Fakülte"):
        diploma(faculty=written)


def test_an_older_version_still_reads_a_profile_with_a_faculty(tmp_path):
    path = tmp_path / "kamu.sqlite3"
    store = Store(path)
    store.save_profile(Profile(educations=[diploma("İİBF")], facts={"Ehliyet": "B"}))
    raw = json.loads(str(store._rows("SELECT data FROM profile WHERE id=1")[0][0]))
    loaded = store.get_profile()
    store.close()
    # v0.2.0 refuses unknown keys in an education: none is written.
    assert set(raw["educations"][0]) == {"level", "department", "graduated_on"}
    assert raw["facts"][f"Fakülte (lisans: {YBS})"] == "İktisadi ve İdari Bilimler"
    assert loaded.educations[0].faculty == "İktisadi ve İdari Bilimler"
    assert loaded.facts == {"Ehliyet": "B"}


def test_two_diplomas_keep_their_own_faculty_and_a_cleared_one_is_gone(tmp_path):
    store = Store(tmp_path / "kamu.sqlite3")
    two = [diploma("İİBF"), diploma("Uygulamalı Bilimler")]
    store.save_profile(Profile(educations=two))
    assert [e.faculty for e in store.get_profile().educations] == [e.faculty for e in two]
    store.save_profile(Profile(educations=[diploma()]))
    assert store.get_profile() == Profile(educations=[diploma()])
    store.close()


def test_a_profile_without_faculty_is_written_as_before(tmp_path):
    profile = Profile(educations=[diploma()])
    assert "faculty" not in profile.model_dump_json()


def military(profile, *, structured=None, text=""):
    source = SourceName.kamu_ik if structured else SourceName.kariyer_kapisi
    job, position = make(text, structured=structured, source=source)
    checks = check(extract(job, position), profile, NOW)
    return job, position, checks


WOMAN = Profile(gender="female")


@pytest.mark.parametrize(
    ("text", "structured"),
    [
        ("Askerliğini yapmış veya muaf olmak.", None),
        ("Askerlikle ilişiği bulunmadığını belgelemiş olmak şarttır.", None),
        ("", PositionDetails(military="tamam")),
    ],
)
def test_no_military_condition_stays_open_for_a_woman(text, structured):
    _, _, checks = military(WOMAN, text=text, structured=structured)
    found = [c for c in checks if c.condition.kind.value == "military"]
    assert found and all(c.verdict == Verdict.met for c in found)


@pytest.mark.parametrize(
    "text",
    [
        "Erkek adayların askerlik durumunu gösterir belgeyi sisteme yüklemesi gerekir.",
        "Askerlik durumu bakımından ayrıca kuruma başvurmak şartı aranır.",
    ],
)
def test_a_military_clause_is_not_handed_to_the_ai_for_a_woman(text):
    job, position, checks = military(WOMAN, text=text)
    assert [c.text for c in clauses_to_review(job, position, checks, female=True).review] == []
    man = Profile(gender="male")
    job, position, checks = military(man, text=text)
    assert clauses_to_review(job, position, checks).review


def test_a_woman_is_still_refused_from_a_post_for_men():
    _, _, checks = military(WOMAN, structured=PositionDetails(gender="male"))
    assert any(c.condition.kind.value == "gender" and c.verdict == Verdict.not_met for c in checks)


async def test_changing_to_female_says_that_a_military_status_is_kept(ctx):
    async with Client(ctx.server) as client:
        await call(
            client,
            "kamu_update_profile",
            changes={"gender": "male", "military_status": "completed"},
        )
        result = await call(client, "kamu_update_profile", changes={"gender": "female"})
    assert "askerlik" in text_of(result).lower() and "dikkate alınmaz" in text_of(result)
    assert ctx.store.get_profile().military_status == "completed"


async def test_an_unclear_faculty_is_asked_back(ctx):
    async with Client(ctx.server) as client:
        message = await error(
            client,
            "kamu_update_profile",
            changes={"educations": [{"level": "lisans", "faculty": "bilimler"}]},
        )
    assert "Fakülte" in message and ctx.store.get_profile() == Profile()


async def test_the_question_follows_the_department_in_form_and_list(ctx):
    person = Person(content={"education_level": "lisans", "department": YBS, "faculty": "İİBF"})
    await setup(ctx, "legacy", person)
    fields = list(person.shown[0].requested_schema["properties"])
    assert fields[fields.index("department") + 1] == "faculty"
    assert ctx.store.get_profile().educations[0].faculty == "İktisadi ve İdari Bilimler"


async def test_the_chat_list_has_eleven_questions(ctx):
    text = text_of(await setup(ctx, "legacy", None))
    assert "3. Fakülteniz (isteğe bağlı" in text and "\n11. " in text and "\n12. " not in text
    assert "Cinsiyetiniz; erkekseniz askerlik durumunuz" in text


async def test_a_blank_faculty_is_not_asked_again(ctx):
    await setup(ctx, "legacy", Person(content={"education_level": "lisans", "department": YBS}))
    async with Client(ctx.server) as client:
        text = text_of(await call(client, "kamu_setup"))
    line = next(x for x in text.split("\n") if x.startswith("3. "))
    assert "(eksik)" not in line and "sormayın" in line


async def test_the_form_adds_the_faculty_to_the_saved_diploma(ctx):
    await setup(ctx, "legacy", Person(content={"education_level": "lisans", "department": YBS}))
    async with Client(ctx.server) as client:
        await call(
            client,
            "kamu_update_profile",
            changes={"educations": [{"level": "lisans", "department": YBS, "faculty": "SBF"}]},
        )
    (saved,) = ctx.store.get_profile().educations
    assert saved.faculty == "Siyasal Bilgiler"
