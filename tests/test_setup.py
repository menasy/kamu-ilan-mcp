"""kamu_setup: the short first-use form, and the chat list where a form cannot show."""

# ruff: noqa: F811  (the ctx fixture is shared with the server tests)

import json
import os
import subprocess
import sys

import anyio
import pytest
from mcp import Client
from mcp_types import ElicitationCapability, ElicitResult, InputRequiredResult

from kamu_ilan_mcp.first_setup import GENERAL_CONDITIONS
from kamu_ilan_mcp.models import (
    Clause,
    CodeBook,
    PlaceSet,
    Position,
    QualificationCode,
    SourceName,
    job_id,
)
from kamu_ilan_mcp.server import create_server

from .test_server import FakeSync, call, ctx, text_of  # noqa: F401

pytestmark = pytest.mark.anyio

PROTOCOLS = ["legacy", "2026-07-28"]
FIELDS = [
    "education_level",
    "department",
    "faculty",
    "kpss_type",
    "kpss_score",
    "birth_date",
    "gender_military",
    "provinces",
    "job",
    "general_conditions",
    "notes",
]
ALL = {
    "education_level": "onlisans",
    "department": "Bilgisayar Programcılığı",
    "kpss_type": "P93",
    "kpss_score": 78,
    "birth_date": "1998-05-04",
    "gender_military": "male_exempt",
    "provinces": "Ankara, Eskişehir",
    "job": "büro personeli",
    "general_conditions": True,
}
CHAT = "1. Öğrenim düzeyiniz"


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Person:
    """The client's side of the form: what it was shown and what it answers."""

    def __init__(self, action: str = "accept", content: dict | None = None) -> None:
        self.action, self.content = action, content
        self.shown: list = []

    async def __call__(self, context, params) -> ElicitResult:
        self.shown.append(params)
        content = self.content if self.action == "accept" else None
        return ElicitResult(action=self.action, content=content)


def client_of(ctx, mode: str, person: Person | None) -> Client:
    return Client(ctx.server, mode=mode, elicitation_callback=person)


async def setup(ctx, mode: str, person: Person | None):
    async with client_of(ctx, mode, person) as client:
        return await call(client, "kamu_setup")


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_a_full_form_is_saved_and_shown(ctx, mode):
    person = Person(content=ALL)
    result = await setup(ctx, mode, person)
    profile = ctx.store.get_profile()
    (goal,) = ctx.store.list_goals()
    assert profile.educations[0].department == "Bilgisayar Programcılığı"
    assert (profile.kpss[0].type, profile.kpss[0].score) == ("P93", 78)
    assert str(profile.birth_date) == "1998-05-04"
    assert (profile.gender, profile.military_status) == ("male", "exempt")
    assert profile.general_conditions_confirmed_on
    assert {f.field: f.values for f in goal.filters} == {
        "occupation": ["büro personeli"],
        "province": ["Ankara", "Eskişehir"],
    }
    text = text_of(result)
    assert result.structured_content["form"] == "saved"
    assert "Bilgisayar Programcılığı" in text and "büro personeli" in text
    schema = person.shown[0].requested_schema
    assert list(schema["properties"]) == FIELDS
    assert "required" not in schema
    assert "T.C. vatandaşıyım" in schema["properties"]["general_conditions"]["description"]


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_a_few_fields_save_only_those_and_name_the_missing_half(ctx, mode):
    result = await setup(ctx, mode, Person(content={"kpss_type": "P93", "provinces": "Konya"}))
    profile = ctx.store.get_profile()
    (goal,) = ctx.store.list_goals()
    assert profile.kpss == [] and not profile.kpss_none
    assert profile.facts == {"KPSS puan türü": "P93"}
    assert [f.values for f in goal.filters] == [["Konya"]]
    assert "KPSS puanınızı" in text_of(result)
    assert profile.general_conditions_confirmed_on is None

    score = {"kpss_type": "P93", "kpss_score": "71,5"}
    await setup(ctx, mode, Person(content=score))
    profile = ctx.store.get_profile()
    assert profile.kpss[0].score == 71.5 and profile.facts == {}


@pytest.mark.parametrize("mode", PROTOCOLS)
@pytest.mark.parametrize("content", [{}, {"department": "", "general_conditions": False}])
async def test_an_empty_form_saves_nothing(ctx, mode, content):
    result = await setup(ctx, mode, Person(content=content))
    assert ctx.store.get_profile() == type(ctx.store.get_profile())()
    assert ctx.store.list_goals() == []
    assert "hiçbir şey kaydedilmedi" in text_of(result)


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_a_declined_form_is_not_shown_again_but_the_questions_can_be_had(ctx, mode):
    person = Person("decline")
    async with client_of(ctx, mode, person) as client:
        first = await call(client, "kamu_setup")
        second = await call(client, "kamu_setup")
    assert len(person.shown) == 1
    assert first.structured_content["form"] == "declined"
    assert CHAT not in text_of(first)
    # Called again only because the user asked: they get the list, never the form.
    assert second.structured_content["form"] == "chat"
    assert CHAT in text_of(second)
    assert ctx.store.list_goals() == []


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_a_cancelled_form_falls_back_to_the_list_and_stays_closed(ctx, mode):
    person = Person("cancel")
    async with client_of(ctx, mode, person) as client:
        first = await call(client, "kamu_setup")
        second = await call(client, "kamu_setup")
    assert len(person.shown) == 1
    assert CHAT in text_of(first) and CHAT in text_of(second)
    assert first.structured_content["form"] == "chat"


async def test_a_form_nobody_answers_times_out_into_the_list(ctx):
    async def silent(context, params):
        await anyio.sleep(5)
        return ElicitResult(action="cancel")

    server = create_server(ctx.store, FakeSync(ctx.store), lambda: ctx.now, form_wait=0.1)
    async with Client(server, mode="legacy", elicitation_callback=silent) as client:
        with anyio.fail_after(3):
            result = await call(client, "kamu_setup")
    assert CHAT in text_of(result)


async def test_a_form_never_sent_back_saves_nothing(ctx):
    async with client_of(ctx, "2026-07-28", Person(content=ALL)) as client:
        first = await client.session.call_tool("kamu_setup", {}, allow_input_required=True)
    assert isinstance(first, InputRequiredResult)
    assert ctx.store.list_goals() == []


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_without_form_support_the_questions_come_as_one_list(ctx, mode):
    result = await setup(ctx, mode, None)
    text = text_of(result)
    assert [n for n in range(1, 11) if f"\n{n}. " in text] == list(range(1, 11))
    assert "kamu_update_profile" in text and "T.C. vatandaşıyım" in text
    assert result.structured_content["form"] == "chat"
    assert ctx.store.list_goals() == []


async def test_a_client_that_only_opens_links_gets_the_list(ctx):
    person = Person(content=ALL)
    only_links = ElicitationCapability.model_validate({"url": {}})
    async with Client(
        ctx.server, elicitation_callback=person, elicitation_capabilities=only_links
    ) as client:
        result = await call(client, "kamu_setup")
    assert person.shown == [] and CHAT in text_of(result)


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_bad_values_are_named_and_the_rest_is_saved(ctx, mode):
    content = ALL | {"provinces": "Ankara, Gotham", "birth_date": "2031-02-31"}
    result = await setup(ctx, mode, Person(content=content))
    profile = ctx.store.get_profile()
    (goal,) = ctx.store.list_goals()
    text = text_of(result)
    assert profile.birth_date is None and profile.kpss[0].score == 78
    assert {f.field: f.values for f in goal.filters}["province"] == ["Ankara"]
    assert "Gotham" in text and "Doğum tarihi" in text


async def test_an_identity_number_is_never_stored(ctx):
    content = {"department": "10000000146", "education_level": "lise", "job": "10000000146"}
    result = await setup(ctx, "legacy", Person(content=content))
    assert "10000000146" not in ctx.store.get_profile().model_dump_json()
    assert "10000000146" not in text_of(result)
    assert ctx.store.list_goals() == []


async def test_a_saved_profile_and_goal_are_kept(ctx):
    async with Client(ctx.server) as client:
        await call(
            client,
            "kamu_update_profile",
            changes={
                "educations": [{"level": "lise"}, {"level": "lisans", "department": "Harita"}],
                "kpss": [{"type": "P3", "score": 70, "year": 2024}],
                "birth_date": "1990-01-01",
                "certificates": ["Bilgisayar"],
            },
        )
        await call(
            client,
            "kamu_save_goal",
            name="Eski",
            add_filters=[{"field": "province", "values": ["İzmir"]}],
        )
    person = Person(content={"kpss_type": "yok", "provinces": "Ankara", "department": ""})
    result = await setup(ctx, "legacy", person)
    profile = ctx.store.get_profile()
    assert [e.level for e in profile.educations] == ["lise", "lisans"]
    assert profile.kpss[0].score == 70 and not profile.kpss_none
    assert str(profile.birth_date) == "1990-01-01" and profile.certificates == ["Bilgisayar"]
    assert [g.name for g in ctx.store.list_goals()] == ["Eski"]
    assert "Kayıtlı KPSS puanınız duruyor" in text_of(result)
    schema = person.shown[0].requested_schema["properties"]
    assert schema["education_level"]["default"] == "lisans"
    assert schema["department"]["default"] == "Harita"
    assert schema["birth_date"]["default"] == "1990-01-01"

    await setup(ctx, "legacy", Person(content={"education_level": "onlisans", "department": "X"}))
    assert [e.level for e in ctx.store.get_profile().educations] == ["lise", "lisans", "onlisans"]


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_having_no_kpss_score_is_saved(ctx, mode):
    result = await setup(ctx, mode, Person(content={"kpss_type": "yok"}))
    assert ctx.store.get_profile().kpss_none
    assert "puanı yok" in text_of(result)


async def test_a_department_close_to_a_programme_name_is_asked_about(ctx):
    meaning = (
        "Bilgisayar Programcılığı, Bilgisayar Programlama önlisans programlarının birinden "
        "mezun olmak."
    )
    code = QualificationCode(code="3249", text=meaning, level="onlisans")
    ctx.store.save_code_book(CodeBook(round="KPSS-2026/2", codes={"3249": code}))
    typed = {"education_level": "onlisans", "department": "Bilgisayar Programcılık"}
    result = await setup(ctx, "legacy", Person(content=typed))
    assert ctx.store.get_profile().educations[0].department == "Bilgisayar Programcılık"
    assert "Bilgisayar Programcılığı" in text_of(result) and "?" in text_of(result)


async def test_an_empty_profile_points_to_the_setup(ctx):
    async with Client(ctx.server) as client:
        profile = await call(client, "kamu_get_profile")
        prompt = await client.get_prompt("ilk_kurulum")
        instructions = client.instructions
    for text in (text_of(profile), prompt.messages[0].content.text, instructions):
        assert "kamu_setup" in text


@pytest.mark.parametrize("capable", [True, False])
def test_the_setup_works_over_real_stdio(tmp_path, capable):
    env = os.environ | {
        "KAMU_ILAN_DATA_DIR": str(tmp_path),
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "NO_PROXY": "",
        "no_proxy": "",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "kamu_ilan_mcp.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )

    def send(message: dict) -> None:
        process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        process.stdin.flush()

    def read() -> dict:
        reply = json.loads(process.stdout.readline())
        assert reply["jsonrpc"] == "2.0"
        return reply

    def read_until(wanted) -> dict:
        while not wanted(reply := read()):
            pass
        return reply

    try:
        hello = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"elicitation": {}} if capable else {},
            "clientInfo": {"name": "test", "version": "1"},
        }
        send({"id": 1, "method": "initialize", "params": hello})
        read_until(lambda m: m.get("id") == 1)
        send({"method": "notifications/initialized"})
        send({"id": 2, "method": "tools/call", "params": {"name": "kamu_setup"}})
        if capable:
            asked = read_until(lambda m: m.get("method") == "elicitation/create")
            assert list(asked["params"]["requestedSchema"]["properties"]) == FIELDS
            answer = {"action": "accept", "content": {"education_level": "lise"}}
            send({"id": asked["id"], "result": answer})
        result = read_until(lambda m: m.get("id") == 2 and "method" not in m)["result"]
        assert result["isError"] is False
        assert result["structuredContent"]["form"] == ("saved" if capable else "chat")
        process.stdin.close()
        process.stdout.read()
        assert process.wait(timeout=20) == 0
    finally:
        process.kill()
        process.stdout.close()
        process.stderr.close()


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_the_free_text_is_returned_to_the_assistant_and_not_interpreted(ctx, mode):
    words = "B sınıfı ehliyetim var, İngilizce biliyorum, güvenlik işi istemiyorum."
    result = await setup(ctx, mode, Person(content={"education_level": "lise", "notes": words}))
    profile = ctx.store.get_profile()
    assert profile.driving_licences == [] and profile.languages == [] and profile.facts == {}
    assert ctx.store.list_goals() == []
    assert result.structured_content["notes_text"] == words
    text = text_of(result)
    assert words in text
    for step in ("kamu_update_profile", "kamu_save_goal", "facts", "onay", "sorun"):
        assert step in text


@pytest.mark.parametrize("words", ["", "   "])
async def test_an_empty_free_text_adds_nothing(ctx, words):
    content = {"education_level": "lise", "notes": words}
    result = await setup(ctx, "legacy", Person(content=content))
    assert result.structured_content["notes_text"] == ""
    assert "Eklemek istedikleriniz" not in text_of(result)


async def test_only_free_text_saves_nothing_but_returns_it(ctx):
    result = await setup(ctx, "legacy", Person(content={"notes": "B ehliyetim var"}))
    assert result.structured_content["form"] == "saved"
    assert "B ehliyetim var" in text_of(result)


async def test_an_identity_number_in_the_free_text_is_not_passed_on(ctx):
    content = {"education_level": "lise", "notes": "Kimliğim 10000000146"}
    result = await setup(ctx, "legacy", Person(content=content))
    assert result.structured_content["notes_text"] == ""
    assert "10000000146" not in text_of(result)
    assert "10000000146" not in json.dumps(result.structured_content)
    assert ctx.store.get_profile().educations[0].level == "lise"


async def test_a_free_text_that_contradicts_a_field_overwrites_nothing(ctx):
    words = "Aslında ön lisans mezunuyum."
    result = await setup(ctx, "legacy", Person(content={"education_level": "lise", "notes": words}))
    assert [e.level for e in ctx.store.get_profile().educations] == ["lise"]
    assert "çelişiyorsa" in text_of(result)


async def test_a_too_long_free_text_is_named_and_the_rest_kept(ctx):
    content = {"education_level": "lise", "notes": "a " * 600}
    result = await setup(ctx, "legacy", Person(content=content))
    assert result.structured_content["notes_text"] == ""
    assert "1.000 karakter" in text_of(result)
    assert ctx.store.get_profile().educations[0].level == "lise"


async def test_a_free_text_of_the_full_length_is_passed_on(ctx):
    words = ("B ehliyetim var. " * 60)[:999].strip()
    result = await setup(ctx, "legacy", Person(content={"notes": words}))
    assert result.structured_content["notes_text"] == words


# --- The general conditions are never left to the assistant ---------------------


async def test_an_empty_profile_still_shows_the_exact_general_conditions(ctx):
    async with Client(ctx.server) as client:
        result = await call(client, "kamu_get_profile")
    text = text_of(result)
    assert "\n".join(f"- {x}" for x in GENERAL_CONDITIONS) in text
    assert "tam olarak" in text
    assert result.structured_content["general_conditions"] == GENERAL_CONDITIONS


# --- The list for someone who already has a profile ------------------------------


async def test_the_list_shows_saved_answers_and_marks_the_missing_ones(ctx):
    async with Client(ctx.server) as client:
        await call(
            client,
            "kamu_update_profile",
            changes={
                "educations": [{"level": "onlisans", "department": "Harita"}],
                "kpss": [{"type": "P93", "score": 78}],
                "driving_licences": ["B"],
            },
        )
        await call(
            client,
            "kamu_save_goal",
            name="Harita",
            add_filters=[{"field": "province", "values": ["Konya"]}],
        )
        result = await call(client, "kamu_setup")
    lines = {x.split(".")[0]: x for x in text_of(result).split("\n") if x[:1].isdigit()}
    for number, saved in [("1", "Ön lisans"), ("2", "Harita"), ("4", "P93"), ("5", "78")]:
        assert f"kayıtlı: {saved}" in lines[number]
    assert "kayıtlı: Konya" in lines["8"]
    assert "Ehliyet: B" in lines["11"]
    assert lines["3"].endswith("yeniden sormayın")
    for number in ("6", "7", "9", "10"):
        assert lines[number].endswith("(eksik)")
    assert "Yalnız eksik" in text_of(result)


async def test_the_list_for_an_empty_profile_has_no_marks(ctx):
    result = await setup(ctx, "legacy", None)
    assert "eksik" not in text_of(result) and "kayıtlı:" not in text_of(result)


async def test_a_goal_from_the_form_that_finds_nothing_says_so(ctx):
    ctx.add("a", "1. Lise mezunu olmak.")
    result = await setup(ctx, "legacy", Person(content={"job": "röntgen teknikeri"}))
    assert "“röntgen teknikeri” adıyla kadro yok" in text_of(result)


def _lab_row(ctx) -> None:
    text = (
        "Nitelik kodu 3037: Tıbbi Görüntüleme Teknikleri önlisans programlarının birinden "
        "mezun olmak."
    )
    ctx.add(
        "a",
        "1. Ön lisans mezunu olmak.",
        positions=[
            Position(
                id=f"{job_id(SourceName.kariyer_kapisi, 'a')}#1",
                title="Sağlık Teknikeri",
                places=PlaceSet(provinces={"İzmir"}),
                codes=["3037"],
                clauses=[Clause(id="k3037", text=text)],
            )
        ],
    )


RADIOLOGY = {
    "education_level": "onlisans",
    "department": "Tıbbi Görüntüleme",
    "job": "röntgen teknikeri",
    "provinces": "İzmir",
}


@pytest.mark.parametrize("mode", PROTOCOLS)
async def test_a_job_nothing_is_called_is_saved_as_job_or_department(ctx, mode):
    _lab_row(ctx)
    async with client_of(ctx, mode, Person(content=RADIOLOGY)) as client:
        saved = await call(client, "kamu_setup")
        found = await call(client, "kamu_search_jobs")
    (goal,) = ctx.store.list_goals()
    by_field = {f.field: f for f in goal.filters}
    assert by_field["department"].values == ["Tıbbi Görüntüleme"]
    assert (
        by_field["occupation"].group
        and by_field["occupation"].group == by_field["department"].group
    )
    assert by_field["province"].group is None
    assert text_of(saved).count("VEYA bölümünüz") == 1
    assert "adıyla kadro yok" not in text_of(found)
    assert "Sağlık Teknikeri" in text_of(found)


async def test_a_job_that_is_found_is_saved_as_it_was_written(ctx):
    _lab_row(ctx)
    await setup(ctx, "legacy", Person(content=RADIOLOGY | {"job": "sağlık teknikeri"}))
    (goal,) = ctx.store.list_goals()
    assert [f.field for f in goal.filters] == ["occupation", "province"]


async def test_the_hint_for_a_goal_offers_job_or_department(ctx):
    _lab_row(ctx)
    async with Client(ctx.server) as client:
        await call(
            client,
            "kamu_update_profile",
            changes={"educations": [{"level": "onlisans", "department": "Tıbbi Görüntüleme"}]},
        )
        saved = await call(
            client,
            "kamu_save_goal",
            name="Röntgen",
            add_filters=[{"field": "occupation", "values": ["röntgen teknikeri"]}],
        )
    assert "meslek VEYA bölüm" in text_of(saved) and "group" in text_of(saved)
