"""Several people on one device: what the store keeps apart."""

import importlib.util
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from kamu_ilan_mcp.models import (
    ISTANBUL,
    Goal,
    Job,
    Position,
    Profile,
    Review,
    SourceName,
    TrackState,
)
from kamu_ilan_mcp.store import NewerDatabaseError, PersonGoneError, Store, WhoseError

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)
KK = SourceName.kariyer_kapisi
TABLES = ("profile", "goals", "tracking", "seen", "reviews")
FIXTURE = Path(__file__).parent / "data" / "schema4.sql"


def job(key: str, **extra: object) -> Job:
    ident = f"{KK.value}:{key}"
    return Job(
        id=ident,
        source=KK,
        source_key=key,
        institution="Örnek Belediyesi",
        title="Temizlik görevlisi",
        published=NOW.date(),
        official_url=f"https://kariyerkapisi.gov.tr/IlanDetay?i={key}",
        fingerprint=key,
        positions=[Position(id=f"{ident}#1", title="Temizlik görevlisi")],
    ).model_copy(update=extra)


def fill(store: Store, mark: str) -> None:
    store.save_profile(Profile(facts={"not": mark}))
    store.save_goal(Goal(id="ortak", name=mark))
    store.set_tracking(f"{KK.value}:1", TrackState.saved, mark, NOW)
    store.mark_seen([f"{KK.value}:1"], NOW)
    store.save_review(
        Review(position_id=f"{KK.value}:1#1", profile_hash="h", text_version="v", answers=[])
    )


def rows(path: Path, person: int) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(path)) as db:
        found = {}
        for table in TABLES:
            column = "id" if table == "profile" else "person"
            sql = f"SELECT * FROM {table} WHERE {column}=? ORDER BY rowid"  # noqa: S608
            found[table] = db.execute(sql, (person,)).fetchall()
    return found


@pytest.fixture
def path(tmp_path):
    return tmp_path / "kamu.sqlite3"


@pytest.fixture
def store(path):
    found = Store(path)
    found.upsert_jobs(KK, [job("1")], False, NOW)
    yield found
    found.close()


def two(store: Store) -> tuple[Store, Store]:
    first = store.add_person("Yusuf")
    second = store.add_person("Mehmet")
    return store.for_person(first.id), store.for_person(second.id)


def test_a_new_database_has_one_unnamed_person(store):
    assert [p.name for p in store.people()] == [None]
    assert store.get_profile() == Profile()


def test_the_first_name_goes_to_the_person_who_has_nothing_yet(store):
    first = store.add_person("Yusuf")
    assert [(p.id, p.name) for p in store.people()] == [(first.id, "Yusuf")]


def test_a_second_person_waits_until_the_first_has_a_name(store):
    store.save_goal(Goal(name="x"))
    with pytest.raises(ValueError, match="ad"):
        store.add_person("Mehmet")
    store.rename_person(store.people()[0].id, "Yusuf")
    store.add_person("Mehmet")
    assert [p.name for p in store.people()] == ["Yusuf", "Mehmet"]


@pytest.mark.parametrize(
    "name",
    ["", "   ", "Ali\nVeli", "a" * 41, "10000000146", "Ali <<<", "Ali\x1b"],
)
def test_names_that_are_refused(store, name):
    with pytest.raises(ValueError):
        store.add_person(name)
    assert [p.name for p in store.people()] == [None]


@pytest.mark.parametrize("twin", ["sule", " ŞULE ", "Şule"])
def test_two_people_cannot_fold_to_the_same_name(store, twin):
    store.add_person("Şule")
    other = store.add_person("Mehmet")
    with pytest.raises(ValueError, match=r"(?i)ayırt"):
        store.add_person(twin)
    with pytest.raises(ValueError, match=r"(?i)ayırt"):
        store.rename_person(other.id, twin)
    store.add_person("Şule A.")


def test_a_person_may_be_renamed_to_another_spelling_of_the_same_name(store):
    first = store.add_person("sule")
    store.rename_person(first.id, "Şule")
    assert [p.name for p in store.people()] == ["Şule"]


def test_with_several_people_nothing_is_read_or_written_without_one(store):
    two(store)
    for act in (
        store.get_profile,
        store.list_goals,
        store.list_tracking,
        store.seen_ids,
        store.user_data_counts,
        store.delete_user_data,
        lambda: store.save_profile(Profile()),
        lambda: store.save_goal(Goal(name="x")),
        lambda: store.mark_seen(["a"], NOW),
    ):
        with pytest.raises(WhoseError):
            act()


def test_each_person_has_their_own_records(store, path):
    yusuf, mehmet = two(store)
    fill(yusuf, "yusuf")
    fill(mehmet, "mehmet")
    for view, mark in ((yusuf, "yusuf"), (mehmet, "mehmet")):
        assert view.get_profile().facts == {"not": mark}
        assert [g.name for g in view.list_goals()] == [mark]
        assert [t.note for t in view.list_tracking()] == [mark]
        assert view.seen_ids() == {f"{KK.value}:1"}
        assert view.user_data_counts() == dict.fromkeys(TABLES, 1)
    before = rows(path, mehmet.person)
    yusuf.save_profile(Profile())
    yusuf.update_goal("ortak", lambda g: g.model_copy(update={"name": "yeni"}))
    yusuf.set_tracking(f"{KK.value}:1", TrackState.applied, "yeni", NOW)
    yusuf.acknowledge_tracking(f"{KK.value}:1", None, True)
    yusuf.delete_goal("ortak")
    assert rows(path, mehmet.person) == before


def test_one_persons_review_is_not_anothers(store):
    yusuf, mehmet = two(store)
    fill(yusuf, "yusuf")
    assert mehmet.get_review(f"{KK.value}:1#1", "h", "v") is None
    assert yusuf.get_review(f"{KK.value}:1#1", "h", "v") is not None


def test_deleting_removes_only_that_person_and_their_row(store, path):
    yusuf, mehmet = two(store)
    fill(yusuf, "yusuf-gizli-9321")
    fill(mehmet, "mehmet")
    before = rows(path, mehmet.person)
    assert yusuf.delete_user_data() == dict.fromkeys(TABLES, 1)
    assert rows(path, mehmet.person) == before
    assert [p.name for p in store.people()] == ["Mehmet"]
    assert not any(b"yusuf-gizli-9321" in f.read_bytes() for f in path.parent.iterdir())
    with pytest.raises(PersonGoneError):
        yusuf.get_profile()
    with pytest.raises(PersonGoneError):
        yusuf.save_goal(Goal(name="x"))


def test_deleting_the_only_person_leaves_an_unnamed_empty_one(store):
    first = store.add_person("Yusuf")
    fill(store, "x")
    store.delete_user_data()
    (left,) = store.people()
    assert left.name is None and left.id != first.id
    assert store.get_profile() == Profile()


def test_a_new_id_of_an_announcement_is_carried_for_everyone(store):
    yusuf, mehmet = two(store)
    fill(yusuf, "yusuf")
    fill(mehmet, "mehmet")
    store.upsert_jobs(KK, [job("2")], False, NOW)
    store.relink_replaced(KK, [f"{KK.value}:2"], {"2"}, NOW)
    for view, mark in ((yusuf, "yusuf"), (mehmet, "mehmet")):
        assert [(t.job_id, t.note) for t in view.list_tracking()] == [(f"{KK.value}:2", mark)]
        assert f"{KK.value}:2" in view.seen_ids()
        assert view.get_review(f"{KK.value}:2#1", "h", "v") is not None


def test_followed_ids_are_everyones(store):
    yusuf, mehmet = two(store)
    yusuf.set_tracking(f"{KK.value}:1", TrackState.saved, "", NOW)
    store.upsert_jobs(KK, [job("2")], False, NOW)
    mehmet.set_tracking(f"{KK.value}:2", TrackState.saved, "", NOW)
    assert store.followed_ids() == {f"{KK.value}:1", f"{KK.value}:2"}


def old_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.executescript(FIXTURE.read_text(encoding="utf-8"))


def test_a_database_of_0_3_0_moves_to_one_unnamed_person(path):
    old_database(path)
    with closing(sqlite3.connect(path)) as db:
        before = {
            t: db.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()  # noqa: S608
            for t in (*TABLES, "jobs")
        }
    store = Store(path)
    (person,) = store.people()
    assert person.name is None
    assert store.get_profile().educations[0].faculty == "Uygulamalı Bilimler"
    assert [g.id for g in store.list_goals()] == ["g1", "g2"]
    assert [t.note for t in store.list_tracking()] == ["eski not"]
    assert store.seen_ids() == {f"{KK.value}:1"}
    assert store.get_review(f"{KK.value}:1#1", "h", "v") is not None
    store.close()
    after = rows(path, person.id)
    for table in ("profile", "goals", "tracking", "seen", "reviews"):
        extra = 0 if table == "profile" else 1  # the person column comes last
        assert [r[: len(r) - extra] for r in after[table]] == before[table], table
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert db.execute("SELECT * FROM jobs ORDER BY rowid").fetchall() == before["jobs"]
    Store(path).close()


def test_the_installed_launcher_can_still_compare_and_undo_the_migration(path, tmp_path):
    """run_server.py of 0.3.0 ships in the bundle and does not update itself."""
    found = importlib.util.spec_from_file_location(
        "run_server_check", Path(__file__).parents[1] / "src" / "run_server.py"
    )
    launcher = importlib.util.module_from_spec(found)
    found.loader.exec_module(launcher)
    old_database(path)
    saved = tmp_path / "saved.sqlite3"
    saved.write_bytes(path.read_bytes())
    Store(path).close()
    assert launcher._same_user_data(saved, path)
    store = Store(path)
    store.rename_person(store.people()[0].id, "Yusuf")
    store.add_person("Mehmet")
    store.for_person(store.people()[1].id).save_goal(Goal(name="yeni"))
    store.close()
    assert not launcher._same_user_data(saved, path)


def test_a_newer_database_is_still_refused_untouched(path):
    Store(path).close()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version=6")
    before = path.read_bytes()
    with pytest.raises(NewerDatabaseError):
        Store(path)
    assert path.read_bytes() == before
