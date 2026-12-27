from datetime import date, datetime, time, timedelta

import pytest

from kamu_ilan_mcp import search as search_module
from kamu_ilan_mcp.eligibility import load_review, profile_hash, save_review, text_version_of
from kamu_ilan_mcp.models import (
    ISTANBUL,
    Clause,
    ClauseReview,
    Education,
    EducationLevel,
    Filter,
    Goal,
    Job,
    Kpss,
    PlaceSet,
    Position,
    PositionDetails,
    Profile,
    SourceName,
    SourceStatus,
    TrackState,
    Verdict,
    job_id,
    position_id,
)
from kamu_ilan_mcp.render import ASSISTANT_ONLY, render_search, search_output
from kamu_ilan_mcp.search import _filter_warnings, evaluate, search, tracked_changes
from kamu_ilan_mcp.store import Store
from kamu_ilan_mcp.text import split_clauses

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)


def _end(day: date) -> datetime:
    return datetime.combine(day, time(23, 59, 59), ISTANBUL)


def make(
    key: str,
    *,
    institution: str = "",
    title: str = "Temizlik görevlisi",
    province: str | None = "Ankara",
    closes: date | None = date(2027, 1, 7),
    text: str = "1. Lise mezunu olmak.",
    source: SourceName = SourceName.kariyer_kapisi,
    **extra: object,
) -> Job:
    ident = job_id(source, key)
    places = PlaceSet(provinces={province}) if province else PlaceSet(unknown=True)
    return Job(
        id=ident,
        source=source,
        source_key=key,
        institution=institution or f"{key} Belediyesi",
        title=title,
        closes_at=None if closes is None else _end(closes),
        official_url=f"https://kariyerkapisi.gov.tr/IlanDetay?i={key}",
        text=text,
        clauses=split_clauses(text),
        positions=[Position(id=position_id(ident, 1), title=title, places=places, text=text)],
        fingerprint=key,
    ).model_copy(update=extra)


@pytest.fixture
def store(tmp_path):
    found = Store(tmp_path / "kamu.sqlite3")
    yield found
    found.close()


def save(store: Store, *jobs: Job) -> None:
    for job in jobs:
        store.upsert_jobs(job.source, [job], False, NOW)


def keys(result) -> list[str]:
    return [item.job.primary.source_key for group in result.groups for item in group.items]


ALL = Goal(name="Hepsi")


def test_expired_is_absent_and_today_without_time_stays_until_midnight(store):
    save(
        store,
        make("dun", closes=date(2026, 12, 23)),
        make("bugun", closes=date(2026, 12, 24)),
        make("saatli", closes=None).model_copy(
            update={"closes_at": NOW - timedelta(minutes=1), "close_time_known": True}
        ),
    )
    assert keys(search(store, [ALL], NOW)) == ["bugun"]
    late = NOW.replace(hour=23, minute=59)
    assert keys(search(store, [ALL], late)) == ["bugun"]
    assert keys(search(store, [ALL], NOW + timedelta(days=1))) == []


def test_cancelled_is_absent(store):
    save(store, make("iptal", cancelled=True), make("acik"))
    assert keys(search(store, [ALL], NOW)) == ["acik"]


def test_unknown_deadline_is_counted_and_listed_apart(store):
    save(store, make("tarihsiz", closes=None), make("acik"))
    result = search(store, [ALL], NOW)
    assert keys(result) == ["acik"]
    assert result.unknown_deadline_count == 1
    assert keys(search(store, [ALL], NOW, section="unknown_deadline")) == ["tarihsiz"]


def test_one_job_in_two_goals_is_listed_once_with_both_names(store):
    save(store, make("a"))
    first = Goal(name="Temizlik", filters=[Filter(field="occupation", values=["temizlik"])])
    second = Goal(name="Ankara", filters=[Filter(field="province", values=["Ankara"])])
    result = search(store, [first, second], NOW)
    assert result.total == 1
    assert keys(result) == ["a"]
    assert result.groups[0].items[0].goal_names == ["Temizlik", "Ankara"]


def test_temporary_filter_replaces_the_same_field_and_is_not_saved(store):
    save(store, make("ankara"), make("izmir", province="İzmir"))
    goal = Goal(name="Ankara", filters=[Filter(field="province", values=["Ankara"])])
    store.save_goal(goal)
    extra = [Filter(field="province", values=["İzmir"])]
    assert keys(search(store, store.list_goals(), NOW, temporary_filters=extra)) == ["izmir"]
    assert store.list_goals() == [goal]
    cleared = [Filter(field="province", values=[])]
    assert search(store, [goal], NOW, temporary_filters=cleared).total == 2


def test_pages_have_no_repeats_or_gaps(store):
    save(store, *[make(f"k{n:02}", closes=date(2027, 1, 1 + n % 3)) for n in range(25)])
    seen: list[str] = []
    offset = 0
    while True:
        result = search(store, [ALL], NOW, offset=offset)
        seen += keys(result)
        if not result.has_more:
            break
        offset = result.next_offset
    assert result.total == 25
    assert len(seen) == len(set(seen)) == 25


def test_only_new_keeps_the_unshown_eleventh_job(store):
    save(store, *[make(f"k{n:02}") for n in range(11)])
    ten = ALL.model_copy(update={"limit": 10})
    first = search(store, [ten], NOW)
    assert len(keys(first)) == 10
    store.mark_seen([item.job.id for item in first.groups[0].items], NOW)
    again = search(store, [ALL], NOW, only_new=True)
    assert keys(again) == ["k10"]


def test_ignored_job_disappears(store):
    save(store, make("a"), make("b"))
    store.set_tracking(job_id(SourceName.kariyer_kapisi, "a"), TrackState.ignored, "", NOW)
    assert keys(search(store, [ALL], NOW)) == ["b"]


def test_empty_profile_gives_conditions_and_no_status(store):
    save(store, make("a"))
    position = search(store, [ALL], NOW).groups[0].items[0].positions[0]
    assert position.eligibility is None
    assert position.conditions


def test_not_eligible_is_hidden_unless_asked(store):
    save(store, make("a", text="1. En az lisans mezunu olmak."), make("b"))
    store.save_profile(Profile(educations=[Education(level=EducationLevel.lise)]))
    result = search(store, [ALL], NOW)
    assert keys(result) == ["b"]
    assert result.not_eligible_hidden == 1
    shown = Goal(name="Hepsi", show_not_eligible=True)
    assert set(keys(search(store, [shown], NOW))) == {"a", "b"}
    asked = Goal(name="x", filters=[Filter(field="status", values=["Uygun değil"])])
    assert keys(search(store, [asked], NOW)) == ["a"]


def test_first_sync_is_reported_with_progress(store):
    status = SourceStatus(name=SourceName.sbb, refreshing=True, unread=30, total=10)
    result = search(store, [ALL], NOW, sources=[status])
    assert result.first_sync_running
    assert "İlanlar ilk kez indiriliyor" in result.message
    assert "30" in result.message


def test_department_goal_lists_open_to_all_apart(store):
    department = "Muhasebe ve Vergi Uygulamaları"
    save(
        store,
        make("bolum", text=f"1. {department} programından mezun olmak."),
        make("herkes", text="1. Herhangi bir ön lisans programından mezun olmak."),
    )
    store.save_profile(
        Profile(educations=[Education(level=EducationLevel.onlisans, department=department)])
    )
    goal = Goal(name="Bölüm", filters=[Filter(field="department", values=[department])])
    result = search(store, [goal], NOW)
    assert keys(result) == ["bolum"]
    assert result.open_to_all_departments_count == 1
    assert keys(search(store, [goal], NOW, section="open_to_all")) == ["herkes"]


def test_nationwide_and_unknown_place_are_listed_apart(store):
    save(store, make("yersiz", province=None), make("ankara"))
    goal = Goal(name="Ankara", filters=[Filter(field="province", values=["Ankara"])])
    result = search(store, [goal], NOW)
    assert keys(result) == ["ankara"]
    assert result.unknown_place_count == 1
    assert keys(search(store, [goal], NOW, section="unknown_place")) == ["yersiz"]


def test_zero_result_names_the_most_restrictive_filter(store):
    save(store, make("a"), make("b"))
    goal = Goal(
        name="Dar",
        filters=[
            Filter(field="province", values=["Ankara"]),
            Filter(field="occupation", values=["şoför"]),
        ],
    )
    result = search(store, [goal], NOW)
    assert result.total == 0
    assert result.most_restrictive_filter.filter.field == "occupation"
    assert result.most_restrictive_filter.restores == 2


def test_possible_duplicates_sit_together_with_a_note(store):
    official = make("x", institution="Ankara Belediyesi", title="5 temizlik personeli")
    other = make(
        "y",
        institution="Ankara Belediyesi",
        title="8 temizlik personeli",
        source=SourceName.sbb,
    )
    save(store, official, make("m", closes=date(2027, 1, 1)), other)
    result = search(store, [ALL], NOW)
    order = keys(result)
    assert abs(order.index("x") - order.index("y")) == 1
    noted = [i for i in result.groups[0].items if "Aynı ilan olabilir" in i.notes]
    assert len(noted) == 2


def test_disabled_kamu_ik_is_left_out(store):
    save(store, make("k", source=SourceName.kamu_ik, text=""), make("a"))
    result = search(store, [ALL], NOW, exclude={SourceName.kamu_ik})
    assert keys(result) == ["a"]


def test_kamu_ik_only_job_is_at_most_maybe(store):
    save(store, make("k", source=SourceName.kamu_ik, text=""))
    store.save_profile(Profile(educations=[Education(level=EducationLevel.lise)]))
    job = store.list_jobs()[0]
    found = evaluate(store, job, job.positions[0], store.get_profile(), NOW)
    assert found.status == "maybe"


def test_tracked_changes_are_reported_once(store):
    job = make("a")
    save(store, job)
    store.set_tracking(job.id, TrackState.applied, "", NOW)
    assert tracked_changes(store, NOW) == []
    save(store, job.model_copy(update={"closes_at": _end(date(2027, 1, 20))}))
    (change,) = tracked_changes(store, NOW)
    assert change.kind == "deadline_moved"
    assert change.new_deadline == _end(date(2027, 1, 20))
    assert tracked_changes(store, NOW) == []
    save(store, job.model_copy(update={"closes_at": change.new_deadline, "cancelled": True}))
    assert [c.kind for c in tracked_changes(store, NOW)] == ["cancelled"]


def test_applied_expired_job_stays_tracked(store):
    job = make("a", closes=date(2026, 12, 25))
    save(store, job)
    store.set_tracking(job.id, TrackState.applied, "", NOW)
    later = NOW + timedelta(days=10)
    assert keys(search(store, [ALL], later)) == []
    assert [t.job_id for t in store.list_tracking()] == [job.id]


def test_zero_result_suggests_a_side_filter_before_what_is_searched(store):
    others = [make(k, title="Şoför", province="İzmir") for k in "bc"]
    save(store, make("a"), *others)
    goal = Goal(
        name="Dar",
        filters=[
            Filter(field="occupation", values=["temizlik"]),
            Filter(field="province", values=["İzmir"]),
        ],
    )
    result = search(store, [goal], NOW)
    assert result.total == 0
    assert result.most_restrictive_filter.filter.field == "province"


def test_unknown_count_is_what_would_really_be_added(store):
    save(
        store,
        make("adli", text="1. Muhasebe programından mezun olmak."),
        make("belirsiz", text="1. Başvuru formu doldurmak."),
        make("uymaz", text="1. En az lisans mezunu olmak."),
        make("uzak", province="İzmir", text="1. Başvuru formu doldurmak."),
    )
    store.save_profile(Profile(educations=[Education(level=EducationLevel.lise)]))
    goal = Goal(
        name="Bölüm",
        filters=[
            Filter(field="department", values=["Muhasebe"]),
            Filter(field="province", values=["Ankara"]),
        ],
    )
    result = search(store, [goal], NOW)
    assert result.warnings == [
        "1 kadroda bölüm bilgisi yazmıyor; bunları da görmek isterseniz söyleyin "
        "(department filtresinde include_unknown=true)."
    ]
    included = [Filter(field="department", values=["Muhasebe"], include_unknown=True)]
    assert "belirsiz" in keys(search(store, [goal], NOW, temporary_filters=included))


def test_no_unknown_line_when_nothing_would_be_added(store):
    save(store, make("uzak", province="İzmir", text="1. Başvuru formu doldurmak."))
    goal = Goal(
        name="Bölüm",
        filters=[
            Filter(field="department", values=["Muhasebe"]),
            Filter(field="province", values=["Ankara"]),
        ],
    )
    assert search(store, [goal], NOW).warnings == []


def test_only_new_after_marking_never_skips_even_when_reviews_hide_jobs(store):
    text = "1. Lise mezunu olmak.\n2. Takım çalışmasına yatkın olmak."
    save(store, *[make(f"k{n:02}", text=text) for n in range(25)])
    profile = Profile(educations=[Education(level=EducationLevel.lise)])
    store.save_profile(profile)
    shown: list[str] = []
    while True:
        # A stray offset must not skip anything.
        result = search(store, [ALL], NOW, only_new=True, offset=10 if shown else 0)
        assert result.next_offset is None
        items = [item for group in result.groups for item in group.items]
        if not items:
            break
        shown += [item.job.primary.source_key for item in items]
        # The first one shown is reviewed and turns out unsuitable, so it is hidden from now on.
        first = items[0].job.primary
        answers = [ClauseReview(clause_id="c2", verdict=Verdict.not_met, reason="Uymuyor.")]
        version = text_version_of(first, first.positions[0])
        save_review(store, first, first.positions[0], profile, version, answers, now=NOW)
        store.mark_seen([item.job.id for item in items], NOW)
    assert sorted(shown) == [f"k{n:02}" for n in range(25)]


def test_a_missing_profile_field_of_many_jobs_is_reported_once(store):
    age = "1. 35 yaşını doldurmamış olmak."
    save(store, make("a", text=age), make("b", text=age))
    store.save_profile(Profile(educations=[Education(level=EducationLevel.lise)]))
    result = search(store, [ALL], NOW)
    assert result.missing_profile_counts == {"birth_date": 2}
    items = result.groups[0].items
    assert all(item.common_reasons == ["Doğum tarihiniz kayıtlı değil."] for item in items)
    out = render_search(search_output(result, NOW))
    assert out.partition(ASSISTANT_ONLY)[2].count("Doğum tarihi") == 1
    assert "Doğum tarihinizi eklerseniz 2 ilanda sonuç netleşir." in out


def test_an_unattached_open_extension_is_listed_as_its_own_item(store):
    save(
        store,
        make("uzat", title="Sözleşmeli Personel Alımı Süre Uzatım İlanı", closes=NOW.date()),
        make("iptal", title="Personel Alımı İptal İlanı"),
        make("eski", title="Süre Uzatım İlanı", closes=date(2026, 12, 1)),
    )
    result = search(store, [ALL], NOW)
    assert keys(result) == ["uzat"]
    assert "Bu bir süre uzatma duyurusu; şartlar ilk ilanda." in result.groups[0].items[0].notes


def test_an_extension_is_never_shown_as_certainly_suitable(store):
    job = make("uzat", title="Süre Uzatım İlanı", text="1. Lise mezunu olmak.")
    save(store, job)
    profile = Profile(educations=[Education(level=EducationLevel.lise)])
    store.save_profile(profile)
    position = job.positions[0]
    version = text_version_of(job, position)
    save_review(store, job, position, profile, version, [], now=NOW)
    assert evaluate(store, job, position, profile, NOW).status == "eligible"
    item = search(store, [ALL], NOW).groups[0].items[0]
    assert item.positions[0].eligibility.status == "maybe"


def _leaves_the_source(store, *now_listed: Job) -> None:
    """Two complete listings without the other jobs of the source."""
    for _ in range(2):
        store.upsert_jobs(SourceName.kariyer_kapisi, list(now_listed), True, NOW)


def test_a_tracked_job_that_left_its_source_keeps_its_last_state(store):
    job = make("a")
    save(store, job)
    store.set_tracking(job.id, TrackState.applied, "", NOW)
    save(store, job.model_copy(update={"cancelled": True}))
    _leaves_the_source(store)
    assert store.list_jobs() == []
    assert [(c.title, c.kind) for c in tracked_changes(store, NOW)] == [
        ("Temizlik görevlisi", "cancelled")
    ]
    assert tracked_changes(store, NOW) == []


def test_a_tracked_job_replaced_by_its_cancellation_is_reported_once(store):
    job = make("a", institution="Ankara Belediyesi", title="Temizlik görevlisi alımı")
    save(store, job)
    store.set_tracking(job.id, TrackState.applied, "", NOW)
    notice = make(
        "b", institution="Ankara Belediyesi", title="Temizlik görevlisi alımı iptal ilanı"
    )
    _leaves_the_source(store, notice)
    assert [c.kind for c in tracked_changes(store, NOW)] == ["cancelled"]
    assert tracked_changes(store, NOW) == []


def test_one_broken_position_is_counted_and_does_not_stop_the_search(store, monkeypatch, caplog):
    save(store, make("a"), make("bozuk"))
    store.save_profile(Profile(educations=[Education(level=EducationLevel.lise)]))
    real = search_module.extract

    def broken(job, position):
        if job.source_key == "bozuk":
            raise RuntimeError("gizli ayrıntı")
        return real(job, position)

    monkeypatch.setattr(search_module, "extract", broken)
    result = search(store, [ALL], NOW)
    assert keys(result) == ["a"]
    assert result.unreadable_count == 1
    assert "1 ilan okunamadı." in render_search(search_output(result, NOW))
    assert "RuntimeError" in caplog.text
    assert "gizli" not in caplog.text


def test_a_partial_cancellation_is_told_on_the_job(store):
    save(
        store,
        make("is", institution="Ankara Belediyesi", title="Temizlik görevlisi alımı"),
        make(
            "kismi",
            institution="Ankara Belediyesi",
            title="Temizlik görevlisi alımı kısmi iptal ilanı",
        ),
    )
    items = search(store, [ALL], NOW).groups[0].items
    notes = [note for item in items for note in item.notes]
    assert any("Kısmi iptal veya düzeltme duyurusu var" in note for note in notes) or any(
        "ilgili olabilecek bir duyuru var" in note for note in notes
    )


def test_a_position_the_filters_raise_on_is_dropped_too(store, monkeypatch):
    save(store, make("a"), make("bozuk"))
    real = search_module.apply_filters

    def broken(goal, candidates, book=None):
        if any(c.job.source_key == "bozuk" for c in candidates):
            raise RuntimeError("x")
        return real(goal, candidates, book)

    monkeypatch.setattr(search_module, "apply_filters", broken)
    result = search(store, [ALL], NOW)
    assert keys(result) == ["a"]
    assert result.unreadable_count == 1


def _two_diplomas() -> Profile:
    return Profile(
        educations=[
            Education(level=EducationLevel.lise),
            Education(level=EducationLevel.onlisans, department="Muhasebe"),
        ]
    )


def test_a_goal_limited_to_one_diploma_is_judged_with_it_alone(store):
    job = make("on", text="1. Ön lisans mezunu olmak.")
    save(store, job)
    store.save_profile(_two_diplomas())
    lise = Goal(name="Lise işleri", education_indexes=[0], show_not_eligible=True)
    result = search(store, [lise], NOW)
    assert result.groups[0].items[0].positions[0].eligibility.status == "not_eligible"
    assert search(store, [ALL], NOW).groups[0].items[0].positions[0].eligibility.status != (
        "not_eligible"
    )


def test_a_position_of_two_goals_shows_the_better_status_and_names_the_goal(store):
    save(store, make("on", text="1. Ön lisans mezunu olmak."))
    store.save_profile(_two_diplomas())
    lise = Goal(name="Lise işleri", education_indexes=[0])
    onlisans = Goal(name="Muhasebe işleri", education_indexes=[1])
    result = search(store, [lise, onlisans], NOW)
    (group,) = [g for g in result.groups if g.items]
    assert group.goal_name == "Muhasebe işleri"
    item = group.items[0]
    assert item.positions[0].eligibility.status == "maybe"
    assert item.positions[0].goal_id == onlisans.id
    assert any("“Muhasebe işleri” hedefindeki diploma" in note for note in item.notes)


def test_a_review_is_bound_to_the_diploma_choice(store):
    job = make("on", text="1. Lise mezunu olmak.\n2. Takım çalışmasına yatkın olmak.")
    save(store, job)
    profile = _two_diplomas()
    store.save_profile(profile)
    position = job.positions[0]
    version = text_version_of(job, position)
    answers = [ClauseReview(clause_id="c2", verdict=Verdict.met)]
    save_review(store, job, position, profile, version, answers, now=NOW, education_indexes=[0])
    assert load_review(store, job, position, profile, education_indexes=[0])
    assert load_review(store, job, position, profile) is None
    assert load_review(store, job, position, profile, education_indexes=[1]) is None
    assert evaluate(store, job, position, profile, NOW, [0]).status == "eligible"
    assert evaluate(store, job, position, profile, NOW).status == "maybe"
    # Choosing every diploma is no choice at all.
    assert profile_hash(profile, [1, 0]) == profile_hash(profile)
    assert profile_hash(profile, [0]) != profile_hash(profile)


def test_filter_warnings_are_readable_turkish():
    found = [("A", "text", 3, ()), ("A", "text", 3, ()), ("B", "province", 1, ("nationwide",))]
    assert _filter_warnings(found, False) == [
        "3 kadroda ilan metni okunamadığı için kelime aranamadı; "
        "bunları da görmek isterseniz söyleyin (text filtresinde include_unknown=true).",
        "1 kadroda il bilgisi yazmıyor; bunları da görmek isterseniz söyleyin "
        "(province filtresinde include_unknown=true; section=nationwide).",
    ]


def _row(number: int, title: str, level: str, departments: list[str], count: int = 1) -> Position:
    """A Kamu İK row attached to an official announcement."""
    return Position(
        id=position_id(job_id(SourceName.kamu_ik, "tablo"), number),
        title=title,
        count=count,
        places=PlaceSet(provinces={"Konya"}),
        structured=PositionDetails(
            education=level,
            departments=departments,
            kpss_types=[] if level == "lisans" else ["P93"],
        ),
    )


def _table_ad(*rows: Position, source: SourceName = SourceName.sbb) -> Job:
    text = (
        "Lisans ve ön lisans mezunu; Bilgisayar Programcılığı, İnşaat "
        "bölümlerinden memur alınacaktır."
    )
    return make("tablo", source=source, text=text, positions=list(rows))


def _technician() -> Profile:
    return Profile(
        educations=[Education(level="onlisans", department="Bilgisayar Programcılığı")],
        kpss=[Kpss(type="P93", score=78)],
    )


def _department_goal(*wanted: str) -> Goal:
    return Goal(name="Bölümüm", filters=[Filter(id="f1", field="department", values=list(wanted))])


def _found(store, goal: Goal):
    result = search(store, [goal], NOW)
    (item,) = [i for g in result.groups for i in g.items]
    return item, render_search(search_output(result, NOW))


def test_only_the_rows_that_list_the_department_match_when_any_row_lists_it(store):
    store.save_profile(_technician())
    save(
        store,
        _table_ad(
            _row(1, "Mühendis", "lisans", ["Bilgisayar Mühendisliği"], 100),
            _row(2, "Tekniker (Bilgisayar)", "onlisans", ["Bilgisayar Programcılığı"]),
            _row(3, "Tekniker (İnşaat)", "onlisans", ["İnşaat"], 45),
        ),
    )
    item, text = _found(store, _department_goal("Bilgisayar Programcılığı"))
    assert [r.position.title for r in item.positions] == ["Tekniker (Bilgisayar)"]
    assert "1 kişi" in text and "146" not in text
    assert "Kamu İK listesinde yok" not in text


def test_the_official_text_still_speaks_when_no_row_lists_the_department(store):
    store.save_profile(_technician())
    save(
        store,
        _table_ad(
            _row(1, "Mühendis", "lisans", ["Makine Mühendisliği"]),
            _row(2, "Tekniker", "onlisans", ["İnşaat"]),
        ),
    )
    item, text = _found(store, _department_goal("Bilgisayar Programcılığı"))
    assert len(item.positions) == 2
    assert "Kamu İK listesinde yok" in text


@pytest.mark.parametrize("source", [SourceName.sbb, SourceName.kamu_ik])
def test_the_row_of_the_persons_department_and_level_leads(store, source):
    store.save_profile(_technician())
    save(
        store,
        _table_ad(
            _row(1, "Programcı (lisans)", "lisans", ["Bilgisayar Programcılığı"]),
            _row(2, "Büro personeli", "onlisans", ["Büro Yönetimi"]),
            _row(3, "Tekniker (Bilgisayar)", "onlisans", ["Bilgisayar Programcılığı"]),
            source=source,
        ),
    )
    item, _ = _found(store, Goal(name="Hepsi"))
    titles = [r.position.title for r in item.positions]
    assert titles[0] == "Tekniker (Bilgisayar)"
    # Without an official text the lisans row is not_eligible today, and stays hidden.
    if source == SourceName.sbb:
        # The office row names another department only, so it is not listed.
        assert titles[1:] == ["Programcı (lisans)"]


def test_a_row_above_the_diploma_says_so_and_keeps_its_status(store):
    store.save_profile(_technician())
    save(store, _table_ad(_row(1, "Uzman", "lisans", [])))
    item, text = _found(store, Goal(name="Hepsi"))
    assert "Kamu İK'ya göre lisans isteniyor" in text
    assert item.positions[0].eligibility.status == "maybe"


def test_the_unknown_line_names_the_section_the_rows_would_be_in(store):
    job = make("yurt", province=None, text="1. Başvuru formu doldurmak.")
    job.positions[0].places = PlaceSet(nationwide=True)
    save(store, job)
    goal = Goal(
        name="Bölüm",
        filters=[
            Filter(field="department", values=["Muhasebe"]),
            Filter(field="province", values=["Ankara"]),
        ],
    )
    (line,) = search(store, [goal], NOW).warnings
    assert line.endswith("(department filtresinde include_unknown=true; section=nationwide).")


# --- "Any programme" rows of another level ---------------------------------------


def _anyone(key, level, code):
    text = "Herhangi bir programdan mezun olmak."
    job = make(key, text="Kadrolar tablodadır.")
    job.positions[0] = job.positions[0].model_copy(
        update={
            "text": "",
            "codes": [code],
            "clauses": [Clause(id=f"k{code}", text=text)],
            "structured": PositionDetails(education=level),
        }
    )
    return job


def test_any_programme_rows_of_another_level_are_counted_not_listed(store):
    store.save_profile(_technician())
    save(store, _anyone("lise", "lise", "2001"), _anyone("onlisans", "onlisans", "3001"))
    goal = _department_goal("Bilgisayar Programcılığı")
    result = search(store, [goal], NOW)
    assert keys(result) == ["onlisans"]
    (line,) = [w for w in result.warnings if "herhangi bir program" in w]
    assert line.startswith("1 kadro") and "education" in line and "lise" in line
    asked = [Filter(field="education", values=["lise"])]
    assert keys(search(store, [goal], NOW, temporary_filters=asked)) == ["lise"]


def test_without_a_diploma_every_any_programme_row_is_listed(store):
    save(store, _anyone("lise", "lise", "2001"), _anyone("onlisans", "onlisans", "3001"))
    result = search(store, [_department_goal("Bilgisayar Programcılığı")], NOW)
    assert sorted(keys(result)) == ["lise", "onlisans"]
    assert not [w for w in result.warnings if "herhangi bir program" in w]


def test_an_unknown_programme_name_is_answered_with_the_closest_ones(store):
    store.save_profile(_technician())
    save(store, _table_ad(_row(1, "Tekniker", "onlisans", ["Tıbbi Görüntüleme Teknikleri"])))
    result = search(store, [_department_goal("Tıbbi Görüntülme")], NOW)
    (line,) = [w for w in result.warnings if "adlı bir program" in w]
    assert "Tıbbi Görüntüleme Teknikleri" in line and "programın adıyla" in line
    known = search(store, [_department_goal("Tıbbi Görüntüleme")], NOW)
    assert not [w for w in known.warnings if "adlı bir program" in w]


# --- An occupation that finds nothing ---------------------------------------------


def _occupation_goal(*wanted: str) -> Goal:
    return Goal(name="İş", filters=[Filter(id="o1", field="occupation", values=list(wanted))])


def _imaging(store) -> None:
    save(
        store, _table_ad(_row(1, "Sağlık Teknikeri", "onlisans", ["Tıbbi Görüntüleme Teknikleri"]))
    )


def test_an_occupation_with_no_row_offers_the_department(store):
    person = Profile(
        educations=[Education(level="onlisans", department="Tıbbi Görüntüleme Teknikleri")]
    )
    store.save_profile(person)
    _imaging(store)
    result = search(store, [_occupation_goal("röntgen teknikeri")], NOW)
    (line,) = result.occupation_advice
    assert line.startswith(
        "“röntgen teknikeri” adıyla kadro yok; bölümünüz Tıbbi Görüntüleme Teknikleri "
        "ile 1 ilan çıkıyor."
    )
    assert line in result.warnings


def test_without_a_department_the_advice_is_the_programme_name(store):
    _imaging(store)
    (line,) = search(store, [_occupation_goal("laborant")], NOW).occupation_advice
    assert "“laborant” adıyla kadro yok" in line and "programın adıyla" in line


def test_an_occupation_that_exists_elsewhere_gets_no_advice(store):
    _imaging(store)
    goal = _occupation_goal("sağlık teknikeri")
    goal.filters.append(Filter(id="p", field="province", values=["İzmir"]))
    assert search(store, [goal], NOW).occupation_advice == []
    assert search(store, [_occupation_goal("x")], NOW).occupation_advice


# --- The person's own department comes before "any programme" ---------------------


def test_rows_that_list_the_department_come_before_any_programme_rows(store):
    store.save_profile(_technician())
    anyone = _anyone("herkes", "onlisans", "3001")
    own = _anyone("bolum", "onlisans", "3014")
    text = "Nitelik kodu 3014: Bilgisayar Programcılığı önlisans programından mezun olmak."
    extra = Clause(id="k6225", text="Nitelik kodu 6225: Güvenlik kartı sahibi olmak.")
    own.positions[0] = own.positions[0].model_copy(
        update={"codes": ["3014", "6225"], "clauses": [Clause(id="k3014", text=text), extra]}
    )
    anyone = anyone.model_copy(update={"closes_at": _end(date(2026, 12, 28))})
    save(store, anyone, own)
    # Inside one status the ad that names the department leads, whatever its deadline.
    assert keys(search(store, [_department_goal("Bilgisayar Programcılığı")], NOW)) == [
        "bolum",
        "herkes",
    ]


def test_a_lise_row_matching_by_a_word_is_counted_for_an_associate_degree(store):
    store.save_profile(Profile(educations=[Education(level="onlisans", department="Elektrik")]))
    job = _anyone("lise", "lise", "2053")
    text = "Nitelik kodu 2053: Ortaöğretim Kurumlarının Elektrik Alanından mezun olmak."
    job.positions[0] = job.positions[0].model_copy(
        update={"clauses": [Clause(id="k2053", text=text)]}
    )
    save(store, job)
    result = search(store, [_department_goal("Elektrik")], NOW)
    assert keys(result) == []
    assert [w for w in result.warnings if w.startswith("1 kadro başka öğrenim düzeyin")]


def test_no_advice_before_any_job_is_read(store):
    assert search(store, [_occupation_goal("laborant")], NOW).occupation_advice == []


# --- Open to every department only when the ad says so ------------------------


@pytest.mark.parametrize(
    "text, open_to_all",
    [
        ("Lisans mezunu olmak.", False),
        ("Herhangi bir lisans programından mezun olmak.", True),
        ("Herhangi bir lisans programından mezun olmak. İktisat programından mezun olmak.", False),
    ],
)
def test_only_the_ads_own_sentence_opens_a_post_to_every_department(store, text, open_to_all):
    save(store, make("a", text=text))
    result = search(store, [_department_goal("Makine Mühendisliği")], NOW)
    assert result.open_to_all_departments_count == int(open_to_all)


def test_a_row_without_a_department_list_is_unknown_not_open(store):
    row = _row(1, "Büro personeli", "lisans", [])
    save(store, _table_ad(row, source=SourceName.kamu_ik))
    result = search(store, [_department_goal("Makine Mühendisliği")], NOW)
    assert result.open_to_all_departments_count == 0
    assert [w for w in result.warnings if "bölüm bilgisi yazmıyor" in w]
    goal = _department_goal("Makine Mühendisliği")
    goal.filters[0].include_unknown = True
    assert keys(search(store, [goal], NOW)) == ["tablo"]
