"""The faculty of a diploma: saving, asking, and no military questions for women."""

# ruff: noqa: F811  (the ctx fixture is shared with the server tests)

import json

import pytest
from mcp import Client
from pydantic import ValidationError

from kamu_ilan_mcp.conditions import check, extract
from kamu_ilan_mcp.eligibility import (
    clauses_to_review,
    faculty_apart,
    final_status,
    profile_hash,
    text_version_of,
)
from kamu_ilan_mcp.faculty import normalise
from kamu_ilan_mcp.filters import Candidate, apply_filters
from kamu_ilan_mcp.merge import job_view
from kamu_ilan_mcp.models import (
    ClauseReview,
    Education,
    EducationLevel,
    Filter,
    Goal,
    MergedJob,
    PositionDetails,
    Profile,
    Review,
    SourceName,
    Status,
    Verdict,
)
from kamu_ilan_mcp.store import Store
from kamu_ilan_mcp.text import split_clauses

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


FACULTIES = (
    "İktisat, Siyasal Bilgiler, İşletme, İktisadi ve İdari Bilimler fakültelerinden mezun olmak."
)
EQUIVALENT = (
    "İktisadi ve idarî bilimler, siyasal bilgiler, iktisat, işletme, hukuk fakültelerinden ya da "
    "bunlara denkliği yetkili makamlarca kabul edilen dört yıllık fakültelerden birini bitirmiş "
    "olmak."
)


def faculty_checks(text, *educations, **kwargs):
    job, position = make(text, **kwargs)
    checks = check(extract(job, position), Profile(educations=list(educations)), NOW)
    return [c for c in checks if c.condition.kind.value == "faculty"]


def faculty_verdict(text, *educations, **kwargs):
    found = [c.verdict for c in faculty_checks(text, *educations, **kwargs)]
    if Verdict.not_met in found:
        return Verdict.not_met
    if found:
        return Verdict.unknown if Verdict.unknown in found else Verdict.met
    return None


@pytest.mark.parametrize(
    ("faculty", "expected"),
    [
        ("İİBF", Verdict.met),
        ("İşletme", Verdict.met),
        ("Uygulamalı Bilimler", Verdict.not_met),
        # Close names are not the same faculty.
        ("İşletme ve Yönetim Bilimleri", Verdict.not_met),
        ("Yönetim Bilimleri", Verdict.not_met),
        (None, Verdict.unknown),
    ],
)
def test_a_list_of_faculties(faculty, expected):
    assert faculty_verdict(FACULTIES, diploma(faculty)) == expected


def test_the_reason_names_both_faculties():
    (found,) = faculty_checks(FACULTIES, diploma("Uygulamalı Bilimler"))
    assert "Uygulamalı Bilimler" in found.reason and "Siyasal Bilgiler" in found.reason


def test_accepted_equivalents_never_refuse():
    (found,) = faculty_checks(EQUIVALENT, diploma("Uygulamalı Bilimler"))
    assert found.verdict == Verdict.unknown and "denkliğiniz varsa kuruma sorun" in found.reason
    assert faculty_verdict(EQUIVALENT, diploma("İİBF")) == Verdict.met


@pytest.mark.parametrize(
    "text",
    [
        "Fakültelerin bilgisayar mühendisliği bölümünden mezun olmak.",
        "En az dört yıllık fakülte veya yüksekokul mezunu olmak.",
        "Fakülte mezunu olmak.",
        "Tıp Fakültesi Hastanesinde çalıştırılmak üzere personel alınacaktır.",
        "Yazılı sınav İktisadi ve İdari Bilimler Fakültesi C Blok adresinde yapılacaktır.",
        "Hukuk fakültesi mezunları 7.2.1. maddesinde belirlenen sınav konularından sorumlu "
        "olacaktır.",
        "Meslek yüksekokulu mezunu olmak.",
    ],
)
def test_wording_that_limits_no_faculty(text):
    assert faculty_checks(text, diploma("Uygulamalı Bilimler")) == []


@pytest.mark.parametrize(
    "text",
    [
        # Departments beside faculties that are not one of the accepted forms.
        "Fen-edebiyat, eğitim ve eğitim bilimleri fakültelerinin bilgisayar üzerine eğitim veren "
        "bölümleri ile istatistik bölümlerinden mezun olmak.",
        "Mühendislik fakültelerinin makine bölümlerinden veya teknik eğitim veren okulların "
        "ilgili bölümlerinden mezun olmak.",
    ],
)
def test_a_limit_that_cannot_be_read_stays_open(text):
    assert faculty_verdict(text, diploma("Uygulamalı Bilimler")) == Verdict.unknown


@pytest.mark.parametrize(
    ("faculty", "expected"),
    [("Mühendislik", Verdict.unknown), ("Uygulamalı Bilimler", Verdict.not_met)],
)
def test_departments_of_a_faculty_need_both(faculty, expected):
    text = "Mühendislik fakültelerinin belirtilen bölümlerinden mezun olmak."
    (*found,) = faculty_checks(text, diploma(faculty, department="Endüstri Mühendisliği"))
    verdicts = {c.verdict for c in found}
    # The faculty may be right and the department is still to be read.
    assert verdicts == ({Verdict.met} if expected == Verdict.unknown else {Verdict.not_met})


def test_faculties_or_departments_do_not_refuse_the_other_group():
    text = (
        "Hukuk, iktisat fakülteleri ile endüstri mühendisliği, makine mühendisliği "
        "bölümlerinden mezun olmak."
    )
    assert faculty_verdict(text, diploma("Hukuk")) == Verdict.met
    assert faculty_verdict(text, diploma("Mühendislik")) == Verdict.unknown


def test_a_title_limits_its_own_row():
    job, position = make(EQUIVALENT)
    position.title = "Müfettiş Yardımcılığı (Hukuk Fakültesi - 15 Kontenjan)"
    checks = check(extract(job, position), Profile(educations=[diploma("İİBF")]), NOW)
    found = [c for c in checks if c.condition.kind.value == "faculty"]
    assert {c.verdict for c in found} == {Verdict.met, Verdict.unknown}


def test_one_diploma_is_judged_as_a_whole():
    degree = diploma("Uygulamalı Bilimler")
    short = diploma("İİBF", level="onlisans", department="Büro Yönetimi")
    # The faculty of another diploma does not count for this one.
    assert faculty_verdict(FACULTIES, degree, short) == Verdict.not_met
    assert faculty_verdict(FACULTIES, degree, diploma("İİBF")) == Verdict.met


def test_a_review_cannot_refuse_an_unlisted_faculty_with_equivalents():
    job, position = make(EQUIVALENT)
    profile = Profile(educations=[diploma("Uygulamalı Bilimler")])
    checks = check(extract(job, position), profile, NOW)
    needed = clauses_to_review(job, position, checks).review
    for verdict in (Verdict.met, Verdict.not_met):
        answers = [ClauseReview(clause_id=c.id, verdict=verdict, reason="x") for c in needed]
        review = Review(
            position_id=position.id,
            profile_hash=profile_hash(profile),
            text_version=text_version_of(job, position),
            answers=answers,
            saved_at=NOW,
        )
        found = final_status(job, position, profile, checks, review)
        assert found.status == Status.maybe
        assert any("denkliğiniz varsa kuruma sorun" in r for r in found.reasons)


def test_an_ad_that_limits_the_faculty_asks_for_it():
    job, position = make(EQUIVALENT)
    profile = Profile(educations=[diploma()])
    checks = check(extract(job, position), profile, NOW)
    found = final_status(job, position, profile, checks, None)
    assert "faculty" in found.missing_profile_fields


async def search_text(client, **arguments):
    return text_of(await call(client, "kamu_search_jobs", **arguments))


async def test_search_sets_an_unlisted_faculty_apart_and_says_why(ctx):
    ctx.add("fakulte", EQUIVALENT)
    ctx.add("lisans", "1. Lisans mezunu olmak.")
    ctx.store.save_profile(Profile(educations=[diploma("Uygulamalı Bilimler")]))
    async with Client(ctx.server) as client:
        text = await search_text(client)
        assert "fakulte Belediyesi" not in text and "lisans Belediyesi" in text
        assert (
            "1 ilanda fakülteniz (Uygulamalı Bilimler Fakültesi) sayılmıyor" in text
            and "Denkliğiniz varsa kuruma sorun" in text
        )
        await call(client, "kamu_save_goal", name="Hepsi", show_not_eligible=True)
        assert "fakulte Belediyesi" in await search_text(client)


async def test_search_lists_a_listed_or_unsaid_faculty(ctx):
    ctx.add("fakulte", EQUIVALENT)
    async with Client(ctx.server) as client:
        for faculty in ("İİBF", None):
            ctx.store.save_profile(Profile(educations=[diploma(faculty)]))
            assert "fakulte Belediyesi" in await search_text(client)


# --- the filter ---------------------------------------------------------------


def filtered(text, value, *, effect="must", title=None, **filter_fields):
    job, position = make(text)
    if title:
        position.title = title
    f = Filter(field="faculty", values=[value], effect=effect, **filter_fields)
    found = apply_filters(
        Goal(name="g", filters=[f]), [Candidate(job=job, position=position, status=Status.maybe)]
    )
    return bool(found.kept)


HUKUK = "Müfettiş Yardımcılığı (Hukuk Fakültesi - 15 Kontenjan)"


def test_filter_by_the_faculty_an_ad_asks_for():
    assert filtered(FACULTIES, "İİBF")
    assert not filtered(FACULTIES, "Uygulamalı Bilimler")
    assert not filtered(FACULTIES, "iktisadi idari", effect="exclude")
    assert filtered(FACULTIES, "Uygulamalı Bilimler", effect="exclude")
    # A row named for one faculty asks only for that one.
    assert not filtered(EQUIVALENT, "İİBF", title=HUKUK)
    assert filtered(EQUIVALENT, "Hukuk", title=HUKUK)


def test_a_row_without_a_faculty_limit_is_never_hidden_and_never_named():
    text = "Lisans mezunu olmak."
    assert filtered(text, "İİBF", effect="exclude")
    assert not filtered(text, "İİBF")
    assert not filtered(text, "İİBF", include_unknown=True)


def test_an_unreadable_limit_is_unknown_to_the_filter():
    text = (
        "Mühendislik fakültelerinin makine bölümlerinden veya teknik eğitim veren okulların "
        "ilgili bölümlerinden mezun olmak."
    )
    assert not filtered(text, "Mühendislik")
    assert filtered(text, "Mühendislik", include_unknown=True)
    assert filtered(text, "Mühendislik", effect="exclude")


async def test_asking_for_a_faculty_shows_the_ads_set_apart(ctx):
    ctx.add("fakulte", EQUIVALENT)
    ctx.store.save_profile(Profile(educations=[diploma("Uygulamalı Bilimler")]))
    async with Client(ctx.server) as client:
        wanted = [{"field": "faculty", "values": ["İİBF"]}]
        assert "fakulte Belediyesi" in await search_text(client, filters=wanted)


@pytest.mark.parametrize("faculty", ["Uygulamalı Bilimler", None])
async def test_the_review_view_shows_the_saved_faculty(ctx, faculty):
    job = ctx.add(
        "fakulte",
        "Mühendislik fakültelerinin makine bölümlerinden veya teknik eğitim veren okulların "
        "ilgili bölümlerinden mezun olmak.",
    )
    ctx.store.save_profile(Profile(educations=[diploma(faculty)]))
    async with Client(ctx.server) as client:
        text = text_of(await call(client, "kamu_get_job", position_ids=[job.positions[0].id]))
    assert ("Kayıtlı fakülte: Uygulamalı Bilimler Fakültesi" in text) == bool(faculty)


@pytest.mark.parametrize("end", [",", ";", ", 1.3"])
def test_the_end_of_a_listed_sentence_does_not_matter(end):
    text = FACULTIES.rstrip(".") + end
    assert faculty_verdict(text, diploma("Uygulamalı Bilimler")) == Verdict.not_met


def test_a_listing_title_alone_never_refuses_a_faculty():
    # Kamu İK's row carries no ad text: we cannot know whether equivalents are accepted.
    job, position = make()
    job.source = SourceName.kamu_ik
    position.title = "Vergi Müfettiş Yardımcısı (hukuk, iktisat, işletme fakülteleri mezunları)"
    profile = Profile(educations=[diploma("Uygulamalı Bilimler")])
    found = [
        c for c in check(extract(job, position), profile, NOW) if c.condition.kind == "faculty"
    ]
    assert [c.verdict for c in found] == [Verdict.unknown]


# --- a listing row attached to the announcement ---------------------------------

SOLE = "Müfettiş Yardımcısı"
TWO_LISTS = f"{FACULTIES}\nMühendislik fakültelerinden mezun olmak."


def attached(text, *titles, faculty="Uygulamalı Bilimler", position_texts=()):
    """An SBB announcement with Kamu İK rows attached, as a search judges them."""
    official, _ = make(job_text=text, source=SourceName.sbb)
    official.text_status = "ok"
    extras = []
    for n, title in enumerate(titles or (SOLE,)):
        extra, row = make(source=SourceName.kamu_ik)
        row.id = f"kamu_ik:{n}#1"
        row.title = title
        extras.append(extra.model_copy(update={"id": f"kamu_ik:{n}", "positions": [row]}))
    merged = MergedJob(id=official.id, primary=official, sources=[official, *extras])
    view = job_view(merged)
    profile = Profile(educations=[diploma(faculty)])
    found = []
    for row in view.positions:
        checks = check(extract(view.job, row), profile, NOW)
        verdicts = [c.verdict for c in checks if c.condition.kind.value == "faculty"]
        status = final_status(view.job, row, profile, checks, None)
        found.append((verdicts, faculty_apart(checks), status.status))
    return found


@pytest.mark.parametrize("text", [FACULTIES, EQUIVALENT])
def test_the_one_post_of_an_announcement_takes_its_faculty_limit(text):
    ((verdicts, apart, status),) = attached(text)
    assert verdicts == [Verdict.unknown] and apart and status == Status.maybe
    ((verdicts, apart, _),) = attached(text, faculty="İİBF")
    assert verdicts == [Verdict.met] and not apart
    ((verdicts, apart, _),) = attached(text, faculty=None)
    assert verdicts == [Verdict.unknown] and not apart


def test_rows_of_one_post_all_take_the_limit():
    found = attached(EQUIVALENT, SOLE, SOLE)
    assert [apart for _, apart, _ in found] == [True, True]


@pytest.mark.parametrize(
    ("text", "titles"),
    [
        (FACULTIES, (SOLE, "Mühendis")),  # two posts
        (TWO_LISTS, (SOLE,)),
        (
            "Hukuk fakülteleri ile endüstri mühendisliği bölümlerinden mezun olmak.",
            (SOLE,),
        ),
        (f"{FACULTIES}\nİslami İlimler Fakültesinden mezun olmak.", (SOLE,)),
        ("1) Avukat pozisyonu için:\na) Hukuk fakültesinden mezun olmak.", (SOLE,)),
    ],
)
def test_otherwise_the_announcement_limits_no_attached_row(text, titles):
    for _, apart, status in attached(text, *titles):
        assert not apart and status != Status.not_eligible


def test_an_attached_row_refused_for_another_reason_stays_refused():
    text = f"{FACULTIES}\nYalnız erkek adaylar alınacaktır."
    official, _ = make(job_text=text, source=SourceName.sbb)
    official.text_status = "ok"
    extra, row = make(source=SourceName.kamu_ik)
    row.id = "kamu_ik:1#1"
    row.title = f"{SOLE} (Erkek)"
    extra = extra.model_copy(update={"id": "kamu_ik:1", "positions": [row]})
    view = job_view(MergedJob(id=official.id, primary=official, sources=[official, extra]))
    profile = Profile(gender="female", educations=[diploma("Uygulamalı Bilimler")])
    checks = check(extract(view.job, view.positions[0]), profile, NOW)
    assert not faculty_apart(checks)
    assert final_status(view.job, view.positions[0], profile, checks, None).status == (
        Status.not_eligible
    )


HUKUK_ROW = "Müfettiş (Hukuk Fakültesi)"


async def test_a_row_left_out_of_a_listed_ad_is_said(ctx):
    job = ctx.add("iki", "1. Lise mezunu olmak.")
    first, second = job.positions[0], job.positions[0].model_copy(deep=True)
    second.id = f"{job.id}#2"
    second.title = HUKUK_ROW
    second.clauses = split_clauses(EQUIVALENT, prefix="p2c")
    ctx.store.upsert_jobs(
        job.source,
        [job.model_copy(update={"positions": [first, second], "fingerprint": "iki2"})],
        False,
        NOW,
    )
    ctx.store.save_profile(Profile(educations=[diploma("Uygulamalı Bilimler")]))
    async with Client(ctx.server) as client:
        text = await search_text(client)
        assert "1 kadro gösterilmedi: fakülteniz sayılmıyor" in text
        assert "Listelenen ilanlardaki 1 kadro" in text
        assert "iki#2" not in text
        wanted = [{"field": "faculty", "values": ["İİBF"], "effect": "prefer"}]
        text = await search_text(client, filters=wanted)
        assert "gösterilmedi: fakülteniz" not in text
