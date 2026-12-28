"""Several people on one device, through the real tools."""

import asyncio
import json
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import pytest
from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp_types import ElicitResult

from kamu_ilan_mcp.models import Goal, Profile, SourceName, TrackState
from kamu_ilan_mcp.server import create_server
from kamu_ilan_mcp.store import Store
from tests.test_server import NOW, Ctx, FakeSync, call, error, text_of

pytestmark = pytest.mark.anyio

SHARED = {"kamu_list_filter_options", "kamu_source_status"}  # no personal data
MARKS = ("Mehmet", "İzmir-gizli", "MehmetSertifikasi", "MehmetHedefi", "mehmet-notu")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def ctx(tmp_path):
    found = Ctx(tmp_path)
    yield found
    found.store.close()


def _tool_names() -> list[str]:
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / "kamu.sqlite3")
        try:
            server = create_server(store, FakeSync(store), lambda: NOW)
            return sorted(t.name for t in asyncio.run(server.list_tools()))
        finally:
            store.close()


TOOL_NAMES = _tool_names()


def view(ctx, name: str) -> Store:
    person = next(p for p in ctx.store.people() if p.name == name)
    return ctx.store.for_person(person.id)


def dump(ctx, name: str) -> dict[str, list[tuple[object, ...]]]:
    person = view(ctx, name).person
    with closing(sqlite3.connect(ctx.store_path)) as db:
        found = {"people": db.execute("SELECT * FROM people WHERE id=?", (person,)).fetchall()}
        for table in ("profile", "goals", "tracking", "seen", "reviews"):
            column = "id" if table == "profile" else "person"
            sql = f"SELECT * FROM {table} WHERE {column}=? ORDER BY rowid"  # noqa: S608
            found[table] = db.execute(sql, (person,)).fetchall()
    return found


@pytest.fixture
def pair(ctx, tmp_path):
    """Yusuf (ön lisans, Ankara) and Mehmet (YBS lisans, İzmir), each with records."""
    ctx.store_path = tmp_path / "kamu.sqlite3"
    ankara = ctx.add("ankara", "1. Ön lisans mezunu olmak.")
    izmir = ctx.add(
        "izmir",
        "1. Yönetim Bilişim Sistemleri lisans mezunu olmak.",
        institution="İzmir-gizli Belediyesi",
    )
    izmir.positions[0].places.provinces = {"İzmir"}
    ctx.store.upsert_jobs(SourceName.kariyer_kapisi, [izmir], False, NOW)
    for name, level, department, province in (
        ("Yusuf", "onlisans", "Bilgisayar Programcılığı", "Ankara"),
        ("Mehmet", "lisans", "Yönetim Bilişim Sistemleri", "İzmir"),
    ):
        person = ctx.store.add_person(name)
        mine = ctx.store.for_person(person.id)
        mine.save_profile(
            Profile.model_validate(
                {
                    "educations": [{"level": level, "department": department}],
                    "residence_province": province,
                    "certificates": [f"{name}Sertifikasi"],
                }
            )
        )
        mine.save_goal(
            Goal.model_validate(
                {
                    "id": f"hedef-{name.lower()}",
                    "name": f"{name}Hedefi",
                    "filters": [{"field": "province", "values": [province]}],
                }
            )
        )
        job = ankara if name == "Yusuf" else izmir
        mine.set_tracking(job.id, TrackState.saved, f"{name.lower()}-notu", NOW)
        mine.mark_seen([job.id], NOW)
    ctx.ankara, ctx.izmir = ankara, izmir
    return ctx


async def _arguments(client: Client, ctx, tool: str) -> list[dict[str, object]]:
    """The calls made for Yusuf, one tool at a time. A new tool has to be added here."""
    row = ctx.ankara.positions[0].id
    if tool == "kamu_save_review":
        found = await call(client, "kamu_get_job", position_ids=[row], person="Yusuf")
        version = found.structured_content["jobs"][0]["positions"][0]["text_version"]
        return [{"position_id": row, "text_version": version, "answers": []}]
    if tool == "kamu_delete_my_data":
        asked = await call(client, tool, person="Yusuf")
        return [{"confirm": True, "code": asked.structured_content["code"]}]
    return {
        "kamu_get_profile": [{}],
        "kamu_update_profile": [{"changes": {"residence_district": "Çankaya"}}],
        "kamu_save_goal": [{"name": "Yeni"}, {"goal_id": "hedef-yusuf", "active": False}],
        "kamu_delete_goal": [{"goal_id": "hedef-yusuf"}],
        "kamu_search_jobs": [{}, {"ignore_saved_goals": True}, {"only_new": True}],
        "kamu_get_job": [{"position_ids": [row]}],
        "kamu_track_job": [{"job_id": ctx.ankara.id, "state": "applied"}],
        "kamu_list_tracked": [{}],
        "kamu_mark_seen": [{"ids": [ctx.ankara.id]}],
        "kamu_explain_codes": [{"codes": ["4001"]}],
        "kamu_setup": [{}],
    }[tool]


@pytest.mark.parametrize("tool", [t for t in TOOL_NAMES if t not in SHARED])
async def test_a_call_for_one_person_leaves_the_other_alone(pair, tool):
    before = dump(pair, "Mehmet")
    async with Client(pair.server) as client:
        for arguments in await _arguments(client, pair, tool):
            result = await call(client, tool, person="Yusuf", **arguments)
            data = result.structured_content
            assert data["person"] == "Yusuf"
            if tool == "kamu_setup":
                assert data["message"].startswith("Kişi: Yusuf\n")
            assert text_of(result).startswith("Kişi: Yusuf\n")
            said = text_of(result) + json.dumps(data, ensure_ascii=False)
            # "İzmir" jobs are public: a search without goals may show them.
            marks = [m for m in MARKS if "ignore_saved_goals" not in arguments or "İzmir" not in m]
            assert not [m for m in marks if m in said], said
    if tool != "kamu_delete_my_data":
        assert [p.name for p in pair.store.people()] == ["Yusuf", "Mehmet"]
    assert dump(pair, "Mehmet") == before


async def test_only_the_tools_without_personal_data_take_no_person(ctx):
    async with Client(ctx.server) as client:
        tools = (await client.list_tools()).tools
    without = {t.name for t in tools if "person" not in t.input_schema.get("properties", {})}
    assert without == SHARED


@pytest.mark.parametrize("tool", [t for t in TOOL_NAMES if t not in SHARED])
async def test_without_a_name_nothing_is_read_or_written(pair, tool):
    before = [dump(pair, name) for name in ("Yusuf", "Mehmet")]
    row = pair.ankara.positions[0].id
    needed = {
        "kamu_update_profile": {"changes": {"residence_district": "Çankaya"}},
        "kamu_delete_goal": {"goal_id": "hedef-yusuf"},
        "kamu_get_job": {"position_ids": [row]},
        "kamu_save_review": {"position_id": row, "text_version": "v", "answers": []},
        "kamu_track_job": {"job_id": pair.ankara.id, "state": "applied"},
        "kamu_mark_seen": {"ids": [pair.ankara.id]},
        "kamu_explain_codes": {"codes": ["4001"]},
    }
    async with Client(pair.server) as client:
        said = await error(client, tool, **needed.get(tool, {}))
    assert "Kimin için?" in said and "Mehmet, Yusuf" not in said
    assert "Yusuf, Mehmet" in said
    assert not re.search(r"Sertifikasi|Hedefi|-notu", said)
    assert [dump(pair, name) for name in ("Yusuf", "Mehmet")] == before


@pytest.mark.parametrize("written", ["yusuf", "  YUSUF  ", "Yusuf"])
async def test_the_name_is_matched_without_case_or_outer_spaces(pair, written):
    async with Client(pair.server) as client:
        result = await call(client, "kamu_get_profile", person=written)
    assert text_of(result).startswith("Kişi: Yusuf\n")


@pytest.mark.parametrize("written", ["Yusf", "Yusuff", "Ayşe"])
async def test_an_unknown_name_is_never_guessed_or_created(pair, written):
    async with Client(pair.server) as client:
        said = await error(
            client, "kamu_update_profile", person=written, changes={"disability": True}
        )
    assert ("Şunu mu demek istediniz: Yusuf?" in said) == written.startswith("Yus")
    assert "Yusuf, Mehmet" in said and "new_person" in said
    assert [p.name for p in pair.store.people()] == ["Yusuf", "Mehmet"]
    assert view(pair, "Yusuf").get_profile().disability is None


async def test_an_identity_number_as_a_name_is_not_echoed(pair):
    async with Client(pair.server) as client:
        said = await error(client, "kamu_get_profile", person="10000000146")
    assert "10000000146" not in said


async def test_an_id_of_another_person_is_refused_without_saying_whose(pair):
    before = dump(pair, "Mehmet")
    row = pair.ankara.positions[0].id
    async with Client(pair.server) as client:
        for tool, arguments in (
            ("kamu_delete_goal", {"goal_id": "hedef-mehmet"}),
            ("kamu_save_goal", {"goal_id": "hedef-mehmet", "active": False}),
            ("kamu_search_jobs", {"goal_ids": ["hedef-mehmet"]}),
            ("kamu_get_job", {"position_ids": [row], "goal_id": "hedef-mehmet"}),
        ):
            said = await error(client, tool, person="Yusuf", **arguments)
            assert "Hedef bulunamadı" in said and "Mehmet" not in said, tool
    assert dump(pair, "Mehmet") == before


async def test_a_delete_code_belongs_to_the_person_it_was_given_for(pair):
    async with Client(pair.server) as client:
        asked = await call(client, "kamu_delete_my_data", person="Yusuf")
        other = await call(client, "kamu_delete_my_data", person="Mehmet")
        code = asked.structured_content["code"]
        said = await error(client, "kamu_delete_my_data", person="Mehmet", confirm=True, code=code)
        assert "Hiçbir şey silinmedi" in said
        # Asking for Mehmet did not cancel the code given for Yusuf.
        done = await call(client, "kamu_delete_my_data", person="Yusuf", confirm=True, code=code)
        assert "Yusuf" in done.structured_content["message"]
        assert other.structured_content["code"] != code
        left = await call(client, "kamu_get_profile")
    assert [p.name for p in pair.store.people()] == ["Mehmet"]
    assert "Kişi:" not in text_of(left)


async def test_identical_profiles_still_have_their_own_reviews_seen_and_tracking(ctx, tmp_path):
    ctx.store_path = tmp_path / "kamu.sqlite3"
    job = ctx.add("ayni", "1. Lise mezunu olmak.\n2. Takım çalışmasına yatkın olmak.")
    row = job.positions[0].id
    same = Profile.model_validate({"educations": [{"level": "lise"}]})
    for name in ("Yusuf", "Mehmet"):
        ctx.store.for_person(ctx.store.add_person(name).id).save_profile(same)
    async with Client(ctx.server) as client:
        found = await call(client, "kamu_get_job", position_ids=[row], person="Yusuf")
        (shown,) = found.structured_content["jobs"][0]["positions"]
        answers = [{"clause_ids": [shown["answer_ids"]], "verdict": "met"}]
        await call(
            client,
            "kamu_save_review",
            person="Yusuf",
            position_id=row,
            text_version=shown["text_version"],
            answers=answers,
        )
        await call(client, "kamu_mark_seen", ids=[job.id], person="Yusuf")
        await call(client, "kamu_track_job", job_id=job.id, state="saved", person="Yusuf")
        mine = await call(client, "kamu_search_jobs", person="Yusuf")
        other = await call(client, "kamu_search_jobs", person="Mehmet")
        fresh = await call(client, "kamu_search_jobs", person="Mehmet", only_new=True)
        tracked = await call(client, "kamu_list_tracked", person="Mehmet")
    assert mine.structured_content["needs_review"] == []
    assert other.structured_content["needs_review"] == [row]
    assert row in text_of(fresh)
    assert tracked.structured_content["jobs"] == []


async def test_the_same_search_gives_each_only_what_fits(pair):
    async with Client(pair.server) as client:
        yusuf = text_of(await call(client, "kamu_search_jobs", person="Yusuf"))
        mehmet = text_of(await call(client, "kamu_search_jobs", person="Mehmet"))
    assert pair.ankara.positions[0].id in yusuf and pair.izmir.positions[0].id not in yusuf
    assert pair.izmir.positions[0].id in mehmet and pair.ankara.positions[0].id not in mehmet


async def test_one_person_works_and_reads_as_before(ctx):
    ctx.add("tek")
    async with Client(ctx.server) as client:
        saved = await call(client, "kamu_update_profile", changes={"residence_province": "Konya"})
        results = [
            saved,
            await call(client, "kamu_get_profile"),
            await call(client, "kamu_search_jobs"),
            await call(client, "kamu_list_tracked"),
        ]
    for result in results:
        assert "Kişi:" not in text_of(result)
        assert "person" not in result.structured_content


async def test_the_first_user_names_themself_and_adds_a_second(ctx):
    async with Client(ctx.server) as client:
        await call(client, "kamu_update_profile", changes={"residence_province": "Konya"})
        refused = await error(
            client,
            "kamu_update_profile",
            person="Mehmet",
            new_person=True,
            changes={"residence_province": "İzmir"},
        )
        assert "Kayıtlı ilk kişinin adı yok" in refused
        named = await call(client, "kamu_update_profile", rename_to="Yusuf")
        assert "Ad: Yusuf" in text_of(named)
        added = await call(
            client,
            "kamu_update_profile",
            person="Mehmet",
            new_person=True,
            changes={"residence_province": "İzmir"},
        )
        assert text_of(added).startswith("Kişi: Mehmet\n")
        assert "Yeni kişi eklendi: Mehmet" in text_of(added)
        renamed = await call(client, "kamu_update_profile", person="mehmet", rename_to="Mehmet A.")
        assert "Ad: Mehmet → Mehmet A." in text_of(renamed)
        assert renamed.structured_content["person"] == "Mehmet A."
        taken = await error(client, "kamu_update_profile", person="Yusuf", rename_to="mehmet a.")
        assert "ayırt" in taken.lower()
    assert view(ctx, "Yusuf").get_profile().residence_province == "Konya"
    assert view(ctx, "Mehmet A.").get_profile().residence_province == "İzmir"


@pytest.mark.parametrize(
    "arguments",
    [
        {"new_person": True, "changes": {"disability": True}},  # no name
        {"person": "a" * 41, "new_person": True, "changes": {}},
        {"person": "Ali", "new_person": True, "changes": {"birth_date": "1800-01-01"}},
        {"person": "yusuf", "new_person": True, "changes": {"disability": True}},
        {"person": "Yusuf"},  # nothing to do
    ],
)
async def test_a_refused_new_person_leaves_nobody_behind(pair, arguments):
    async with Client(pair.server) as client:
        await error(client, "kamu_update_profile", **arguments)
    assert [p.name for p in pair.store.people()] == ["Yusuf", "Mehmet"]


async def test_the_setup_questions_for_a_new_person_create_nothing_yet(pair):
    async with Client(pair.server) as client:
        result = await call(client, "kamu_setup", person="Ali", new_person=True)
    assert text_of(result).startswith("Kişi: Ali\n")
    assert "new_person=true" in text_of(result)
    assert "kayıtlı:" not in text_of(result)
    assert [p.name for p in pair.store.people()] == ["Yusuf", "Mehmet"]


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_the_setup_form_of_a_new_person_saves_only_for_them(pair, mode):
    before = [dump(pair, name) for name in ("Yusuf", "Mehmet")]
    asked = []

    async def fill(context, params):
        asked.append(params.message)
        return ElicitResult(
            action="accept", content={"education_level": "lise", "provinces": "Konya"}
        )

    async with Client(pair.server, mode=mode, elicitation_callback=fill) as client:
        result = await call(client, "kamu_setup", person="Ali", new_person=True)
    assert asked[0].startswith("Kişi: Ali")
    assert text_of(result).startswith("Kişi: Ali\n")
    ali = view(pair, "Ali")
    assert ali.get_profile().educations[0].level.value == "lise"
    assert [f.values for g in ali.list_goals() for f in g.filters] == [["Konya"]]
    assert [dump(pair, name) for name in ("Yusuf", "Mehmet")] == before


async def test_an_empty_form_adds_nobody(pair):
    async def fill(context, params):
        return ElicitResult(action="accept", content={})

    async with Client(pair.server, mode="legacy", elicitation_callback=fill) as client:
        await call(client, "kamu_setup", person="Ali", new_person=True)
    assert [p.name for p in pair.store.people()] == ["Yusuf", "Mehmet"]


async def test_two_server_processes_write_for_two_people_at_once(tmp_path):
    store = Store(tmp_path / "kamu.sqlite3")
    for name in ("Yusuf", "Mehmet"):
        store.add_person(name)
    env = os.environ | {
        "KAMU_ILAN_DATA_DIR": str(tmp_path),
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "NO_PROXY": "",
        "no_proxy": "",
    }
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "kamu_ilan_mcp.server"], env=env
    )

    async def work(name: str) -> None:
        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            for n in range(15):
                result = await session.call_tool(
                    "kamu_save_goal", {"person": name, "name": f"{name}-{n}"}
                )
                assert not result.is_error
                assert result.content[0].text.startswith(f"Kişi: {name}\n")

    await asyncio.gather(work("Yusuf"), work("Mehmet"))
    for person in store.people():
        names = [g.name for g in store.for_person(person.id).list_goals()]
        assert names == [f"{person.name}-{n}" for n in range(15)]
    store.close()


async def test_the_instructions_say_how_to_pass_a_name(ctx):
    async with Client(ctx.server) as client:
        instructions = client.instructions
    assert "Kimin için?" in instructions and "new_person=true" in instructions
    assert "rename_to" in instructions and "this very request" in instructions
    assert "secret" not in instructions and "private" not in instructions
    assert len(instructions) < 2500


async def test_a_first_save_with_a_name_names_the_first_person(ctx):
    async with Client(ctx.server) as client:
        await call(client, "kamu_update_profile", person="Mehmet", changes={"gender": "male"})
    assert [p.name for p in ctx.store.people()] == ["Mehmet"]


async def test_a_second_person_is_added_with_the_first_ones_name_in_one_call(ctx):
    async with Client(ctx.server) as client:
        await call(client, "kamu_update_profile", changes={"gender": "male"})
        asked = await error(
            client, "kamu_update_profile", person="Yusuf", new_person=True, changes={}
        )
        same = await error(
            client,
            "kamu_update_profile",
            person="Yusuf",
            new_person=True,
            rename_to="yusuf",
            changes={},
        )
        assert [p.name for p in ctx.store.people()] == [None]
        said = text_of(
            await call(
                client,
                "kamu_update_profile",
                person="Yusuf",
                new_person=True,
                rename_to="Mehmet",
                changes={"gender": "female"},
            )
        )
    assert "rename_to" in asked and "yusuf" in same.lower()
    assert [p.name for p in ctx.store.people()] == ["Mehmet", "Yusuf"]
    assert "Mehmet" in said and "Yusuf" in said
    assert ctx.store.for_person(ctx.store.people()[0].id).get_profile().gender == "male"


async def test_the_one_named_person_is_shown_and_their_name_repeated_quietly(ctx):
    async with Client(ctx.server) as client:
        await call(client, "kamu_update_profile", person="Mehmet", changes={"gender": "male"})
        shown = await call(client, "kamu_get_profile")
        same = await call(client, "kamu_update_profile", rename_to="mehmet", changes={})
        await call(
            client,
            "kamu_update_profile",
            person="Yusuf",
            new_person=True,
            rename_to="Mehmet",
            changes={},
        )
    assert "Ad: Mehmet" in text_of(shown)
    assert "→" not in text_of(same)
    assert [p.name for p in ctx.store.people()] == ["Mehmet", "Yusuf"]


async def test_another_persons_delete_code_is_refused_as_theirs(pair):
    async with Client(pair.server) as client:
        counted = await call(client, "kamu_delete_my_data", person="Yusuf")
        said = await error(
            client,
            "kamu_delete_my_data",
            person="Mehmet",
            confirm=True,
            code=counted.structured_content["code"],
        )
    assert "başka bir kişi" in said and "Hiçbir şey silinmedi" in said
