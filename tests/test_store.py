import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from kamu_ilan_mcp import server
from kamu_ilan_mcp.models import (
    ISTANBUL,
    ClauseReview,
    CodeBook,
    Goal,
    Job,
    Position,
    Profile,
    QualificationCode,
    Review,
    SourceName,
    TrackState,
    Verdict,
)
from kamu_ilan_mcp.store import Store, default_db_path, lease_owner

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)
KK = SourceName.kariyer_kapisi


def job(key: str, source: SourceName = KK, **changes: object) -> Job:
    ident = f"{source.value}:{key}"
    return Job(
        id=ident,
        source=source,
        source_key=key,
        institution="Kurum",
        title=f"İlan {key}",
        official_url="https://kariyerkapisi.gov.tr/x",
        closes_at=NOW + timedelta(days=7),
        positions=[Position(id=f"{ident}#1", title="Kadro")],
        fingerprint=f"fp-{key}",
    ).model_copy(update=changes)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "kamu.sqlite3"


@pytest.fixture
def store(path: Path) -> Store:
    return Store(path)


def test_profile_survives_reopen(path: Path) -> None:
    profile = Profile(birth_date=date(1995, 3, 1), driving_licences=["B"], facts={"5188": "yok"})
    first = Store(path)
    assert first.get_profile() == Profile()
    first.save_profile(profile)
    first.close()
    assert Store(path).get_profile() == profile


def test_two_connections_do_not_lose_different_goals(path: Path) -> None:
    first, second = Store(path), Store(path)
    first.save_goal(Goal(id="a", name="Temizlik"))
    second.save_goal(Goal(id="b", name="Muhasebe"))
    assert [g.name for g in first.list_goals()] == ["Temizlik", "Muhasebe"]
    assert [g.name for g in second.list_goals()] == ["Temizlik", "Muhasebe"]


_WRITER = """
import sys
import threading
import time
from kamu_ilan_mcp.models import Goal
from kamu_ilan_mcp.store import Store
store = Store(__import__("pathlib").Path(sys.argv[1]))
for n in range(25):
    store.save_goal(Goal(id=f"{sys.argv[2]}{n}", name="x"))
"""


def test_two_processes_can_create_and_write_the_same_database(path: Path) -> None:
    writers = [
        subprocess.Popen([sys.executable, "-c", _WRITER, str(path), name])  # noqa: S603
        for name in ("a", "b", "c")
    ]
    assert [w.wait(timeout=60) for w in writers] == [0, 0, 0]
    assert len(Store(path).list_goals()) == 75


def test_goal_is_updated_in_place_and_deleted(store: Store) -> None:
    store.save_goal(Goal(id="a", name="Eski"))
    store.save_goal(Goal(id="b", name="İki"))
    store.save_goal(Goal(id="a", name="Yeni"))
    assert [g.name for g in store.list_goals()] == ["Yeni", "İki"]
    assert store.delete_goal("a") is True
    assert store.delete_goal("a") is False
    assert [g.id for g in store.list_goals()] == ["b"]


def test_only_one_process_gets_sync_lease(path: Path) -> None:
    first, second = Store(path), Store(path)
    assert not first.sync_running(NOW)
    assert first.try_sync_lease("one", NOW, 60)
    assert not second.try_sync_lease("two", NOW + timedelta(seconds=59), 60)
    assert second.sync_running(NOW)
    assert first.try_sync_lease("one", NOW + timedelta(seconds=30), 60)  # renewal
    assert not second.try_sync_lease("two", NOW + timedelta(seconds=89), 60)
    assert second.try_sync_lease("two", NOW + timedelta(seconds=90), 60)


def test_only_the_owner_releases_the_lease(store: Store) -> None:
    assert store.try_sync_lease("one", NOW, 60)
    store.release_sync_lease("two")
    assert store.sync_running(NOW)
    store.release_sync_lease("one")
    assert not store.sync_running(NOW)


_HOLDER = """
import sys, time
from datetime import datetime
from pathlib import Path
from kamu_ilan_mcp.store import Store, lease_owner
store = Store(Path(sys.argv[1]))
assert store.try_sync_lease(lease_owner(), datetime.fromisoformat(sys.argv[2]), 600)
print("held", flush=True)
time.sleep(60)
"""


def test_a_lease_of_a_killed_process_is_free_at_once(path: Path, store: Store) -> None:
    command = [sys.executable, "-c", _HOLDER, str(path), NOW.isoformat()]
    holder = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)  # noqa: S603
    try:
        assert holder.stdout is not None and holder.stdout.readline() == "held\n"
        assert store.sync_running(NOW)
        assert not store.try_sync_lease(lease_owner(), NOW, 600)
    finally:
        holder.kill()
        holder.wait()
        if holder.stdout is not None:
            holder.stdout.close()
    assert not store.sync_running(NOW)
    assert store.try_sync_lease(lease_owner(), NOW, 600)


def test_jobs_are_counted_by_source_without_the_missing(store: Store) -> None:
    store.upsert_jobs(KK, [job("1"), job("2")], False, NOW)
    for _ in range(2):
        store.mark_missing(KK, ["1"], NOW)
    assert store.job_counts() == {KK: 1}


def test_a_new_data_folder_is_private(path: Path) -> None:
    Store(path)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_delete_says_when_old_copies_could_not_be_wiped(store: Store, path: Path) -> None:
    marker = "cok-ozel-bilgi-7421"
    store.save_profile(Profile(facts={"not": marker}))
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM profile").fetchall()
    started = time.monotonic()
    first = store.delete_user_data()
    assert first == {"profile": 1, "goals": 0, "tracking": 0, "seen": 0, "reviews": 0}
    assert not first.complete
    assert time.monotonic() - started < 4
    reader.execute("COMMIT")
    reader.close()
    assert store.delete_user_data().complete
    files = [p for p in path.parent.iterdir() if p.is_file()]
    assert not any(marker.encode() in p.read_bytes() for p in files)
    store.save_goal(Goal(id="a", name="x"))  # the usual patience is back
    assert store.delete_user_data().complete


@pytest.mark.parametrize("damage", ["not json", "far_date"])
def test_one_broken_row_is_skipped_and_counted(store: Store, path: Path, damage: str) -> None:
    store.upsert_jobs(KK, [job("1"), job("2")], False, NOW)
    far = job("2", closes_at=datetime(9999, 12, 31, 23, 59, tzinfo=UTC))
    data = "{" if damage == "not json" else far.model_dump_json()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE jobs SET data=? WHERE source_key='2'", (data,))
    db.close()
    assert [j.source_key for j in store.list_jobs()] == ["1"]
    assert store.get_job(f"{KK.value}:2") is None
    assert list(store.read_state(KK)) == ["1"]
    assert store.skipped_counts() == {KK: 1}
    store.upsert_jobs(KK, [job("2")], False, NOW)  # a good reading repairs it
    assert len(store.list_jobs()) == 2 and store.skipped_counts() == {}


def test_delete_user_data_keeps_public_jobs(store: Store) -> None:
    store.upsert_jobs(KK, [job("1")], True, NOW)
    store.save_profile(Profile(residence_province="Ankara"))
    store.save_goal(Goal(name="x"))
    store.set_tracking(f"{KK.value}:1", TrackState.saved, "not", NOW)
    store.mark_seen([f"{KK.value}:1"], NOW)
    store.save_review(Review(position_id="p", profile_hash="h", text_version="v", answers=[]))
    expected = {"profile": 1, "goals": 1, "tracking": 1, "seen": 1, "reviews": 1}
    assert store.user_data_counts() == expected
    assert store.delete_user_data() == expected
    assert store.user_data_counts() == dict.fromkeys(expected, 0)
    assert store.get_profile() == Profile()
    assert store.list_goals() == []
    assert store.list_tracking() == []
    assert store.seen_ids() == set()
    assert store.get_review("p", "h", "v") is None
    assert [j.source_key for j in store.list_jobs()] == ["1"]


def test_deleted_profile_is_not_left_in_the_files(store: Store, path: Path) -> None:
    store.save_profile(Profile(facts={"ek": "gizli-cevap-7319"}))
    store.delete_user_data()
    for file in path.parent.iterdir():
        assert b"gizli-cevap-7319" not in file.read_bytes(), file.name


def test_database_file_mode_is_0600(store: Store, path: Path) -> None:
    store.save_goal(Goal(name="x"))
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    files = list(path.parent.iterdir())
    assert path in files
    for file in files:
        assert stat.S_IMODE(file.stat().st_mode) == 0o600, file.name


def test_loose_file_permissions_are_tightened_but_the_users_folder_is_left(path: Path) -> None:
    path.parent.mkdir()
    path.parent.chmod(0o755)
    path.touch(mode=0o644)
    Store(path)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_schema_is_versioned_and_newer_files_are_refused(path: Path) -> None:
    Store(path).close()
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        db.execute("PRAGMA user_version=99")
    db.close()
    with pytest.raises(RuntimeError):
        Store(path)


def test_a_version_one_database_is_migrated_with_its_data(path: Path) -> None:
    Store(path).close()
    with sqlite3.connect(path) as db:
        # Back to the first schema.
        db.execute("ALTER TABLE jobs DROP COLUMN tries")
        db.execute("ALTER TABLE jobs DROP COLUMN tried_at")
        db.execute("DROP TABLE code_books")
        db.execute("DROP TABLE cooldowns")
        db.execute("DROP TABLE shrinks")
        db.execute("DROP TABLE enabled_sources")
        db.execute(
            "INSERT INTO jobs (id, source, source_key, fingerprint, cancelled, fetched_at, data)"
            " VALUES ('kariyer_kapisi:1', 'kariyer_kapisi', '1', 'fp', 0, ?, ?)",
            (NOW.isoformat(), job("1").model_dump_json()),
        )
        db.execute("PRAGMA user_version=1")
    db.close()
    store = Store(path)
    assert [j.id for j in store.list_jobs()] == ["kariyer_kapisi:1"]
    store.upsert_jobs(KK, [job("1", text_status="unreadable")], False, NOW)
    store.close()
    Store(path).close()


def test_default_path_follows_the_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("KAMU_ILAN_DATA_DIR", str(tmp_path))
    assert default_db_path() == tmp_path / "kamu.sqlite3"
    monkeypatch.delenv("KAMU_ILAN_DATA_DIR")
    assert default_db_path().parts[-2:] == ("kamu-ilan-mcp", "kamu.sqlite3")


def test_upsert_saves_and_replaces_jobs(store: Store) -> None:
    store.upsert_jobs(KK, [job("1"), job("2")], False, NOW)
    later = NOW + timedelta(hours=2)
    store.upsert_jobs(KK, [job("1", title="Yeni", fingerprint="fp-new")], False, later)
    saved = store.get_job(f"{KK.value}:1")
    assert saved is not None
    assert (saved.title, saved.fetched_at, saved.missing) == ("Yeni", later, False)
    assert [j.source_key for j in store.list_jobs()] == ["1", "2"]
    assert store.fingerprints(KK) == {"1": "fp-new", "2": "fp-2"}
    assert store.fingerprints(SourceName.sbb) == {}
    assert store.get_job("yok") is None


def test_upsert_refuses_another_sources_job(store: Store) -> None:
    with pytest.raises(ValueError, match="sbb"):
        store.upsert_jobs(KK, [job("1", SourceName.sbb)], False, NOW)
    assert store.list_jobs() == []


def test_position_is_found_by_id(store: Store) -> None:
    store.upsert_jobs(KK, [job("1")], False, NOW)
    found = store.get_position(f"{KK.value}:1#1")
    assert found is not None
    assert (found[0].source_key, found[1].title) == ("1", "Kadro")
    assert store.get_position(f"{KK.value}:1#9") is None
    assert store.get_position("yok") is None


def test_job_is_missing_after_two_complete_lists_without_it(store: Store) -> None:
    ident = f"{KK.value}:1"
    store.upsert_jobs(KK, [job("1"), job("2")], True, NOW)
    store.upsert_jobs(SourceName.sbb, [job("9", SourceName.sbb)], True, NOW)
    assert store.mark_missing(KK, {"2"}, NOW) == []
    assert [j.source_key for j in store.list_jobs()] == ["1", "2", "9"]
    assert store.mark_missing(KK, {"2"}, NOW) == [ident]
    assert store.mark_missing(KK, {"2"}, NOW) == []
    assert [j.source_key for j in store.list_jobs()] == ["2", "9"]
    assert len(store.list_jobs(include_missing=True)) == 3
    gone = store.get_job(ident)
    assert gone is not None
    assert gone.missing
    store.mark_missing(KK, {"1", "2"}, NOW)  # listed again
    assert len(store.list_jobs()) == 3


def test_one_absence_is_forgotten_when_the_job_returns(store: Store) -> None:
    store.upsert_jobs(KK, [job("1")], True, NOW)
    store.upsert_jobs(KK, [], True, NOW)
    store.upsert_jobs(KK, [job("1")], True, NOW)
    store.upsert_jobs(KK, [], True, NOW)
    assert len(store.list_jobs()) == 1
    store.upsert_jobs(KK, [], True, NOW)
    assert store.list_jobs() == []


def test_partial_upsert_never_counts_absence(store: Store) -> None:
    store.upsert_jobs(KK, [job("1")], False, NOW)
    store.upsert_jobs(KK, [], False, NOW)
    store.upsert_jobs(KK, [], False, NOW)
    assert len(store.list_jobs()) == 1


def test_tracking_stores_a_snapshot(store: Store) -> None:
    ident = f"{KK.value}:1"
    store.upsert_jobs(KK, [job("1")], False, NOW)
    saved = store.set_tracking(ident, TrackState.applied, "gönderildi", NOW)
    assert (saved.deadline, saved.cancelled) == (NOW + timedelta(days=7), False)
    store.upsert_jobs(KK, [job("1", cancelled=True, closes_at=None)], False, NOW)
    assert store.list_tracking() == [saved]
    moved = NOW + timedelta(days=9)
    store.acknowledge_tracking(ident, moved, True)
    [updated] = store.list_tracking()
    assert (updated.deadline, updated.cancelled, updated.note) == (moved, True, "gönderildi")
    store.set_tracking(ident, TrackState.concluded, "", NOW)
    [again] = store.list_tracking()
    assert (again.state, again.deadline, again.cancelled) == (TrackState.concluded, None, True)


def test_tracking_an_unknown_job_fails(store: Store) -> None:
    with pytest.raises(KeyError):
        store.set_tracking("yok", TrackState.saved, "", NOW)


def test_seen_ids_accumulate(store: Store) -> None:
    store.mark_seen(["a", "b"], NOW)
    store.mark_seen(["b", "c"], NOW)
    assert store.seen_ids() == {"a", "b", "c"}


def test_review_is_bound_to_position_profile_and_text(store: Store) -> None:
    review = Review(
        position_id="p",
        profile_hash="h",
        text_version="v",
        answers=[ClauseReview(clause_id="c1", verdict=Verdict.met)],
        saved_at=NOW,
    )
    store.save_review(review)
    store.save_review(review)
    assert store.get_review("p", "h", "v") == review
    assert store.get_review("p", "other", "v") is None
    assert store.get_review("p", "h", "other") is None
    assert store.get_review("q", "h", "v") is None


def test_first_alias_wins(store: Store) -> None:
    assert store.resolve_alias("sbb:1") == "sbb:1"
    store.save_alias("sbb:1", "kariyer_kapisi:1")
    store.save_alias("sbb:1", "kamu_ik:5")
    assert store.resolve_alias("sbb:1") == "kariyer_kapisi:1"


def test_source_health_keeps_last_success(store: Store) -> None:
    assert store.source_health() == []
    store.record_source(KK, True, None, NOW, 3)
    later = NOW + timedelta(hours=1)
    store.record_source(KK, False, "changed", later, 4)
    [health] = store.source_health()
    assert (health.name, health.ok, health.error, health.unread) == (KK, False, "changed", 4)
    assert (health.last_success, health.last_attempt) == (NOW, later)


def _run_together(first: Callable[[], object], second: Callable[[], object]) -> None:
    threads = [threading.Thread(target=call) for call in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)


def test_concurrent_profile_updates_both_survive(path: Path) -> None:
    first, second = Store(path), Store(path)
    barrier = threading.Barrier(2)

    def updater(store: Store, **changes: object) -> Callable[[], object]:
        def change(profile: Profile) -> Profile:
            time.sleep(0.2)  # hold the read long enough for the other writer to arrive
            return profile.model_copy(update=changes)

        def run() -> object:
            barrier.wait()
            return store.update_profile(change)

        return run

    _run_together(
        updater(first, residence_province="Ankara"), updater(second, birth_date=date(1995, 1, 1))
    )
    saved = first.get_profile()
    assert (saved.residence_province, saved.birth_date) == ("Ankara", date(1995, 1, 1))


def test_concurrent_goal_updates_both_survive(path: Path) -> None:
    first, second = Store(path), Store(path)
    first.save_goal(Goal(id="a", name="Eski"))
    barrier = threading.Barrier(2)

    def updater(store: Store, **changes: object) -> Callable[[], object]:
        def change(goal: Goal) -> Goal:
            time.sleep(0.2)
            return goal.model_copy(update=changes)

        def run() -> object:
            barrier.wait()
            return store.update_goal("a", change)

        return run

    _run_together(updater(first, name="Yeni"), updater(second, limit=3))
    [goal] = first.list_goals()
    assert (goal.name, goal.limit) == ("Yeni", 3)


def test_update_profile_returns_old_and_new(store: Store) -> None:
    store.save_profile(Profile(certificates=["a"]))

    def change(profile: Profile) -> Profile:
        profile.certificates.append("b")  # in-place edits must not alter the old value
        return profile

    old, new = store.update_profile(change)
    assert (old.certificates, new.certificates) == (["a"], ["a", "b"])
    assert store.get_profile() == new


def test_update_revalidates_the_result(store: Store) -> None:
    store.save_profile(Profile(residence_province="Konya"))
    store.save_goal(Goal(id="a", name="x"))
    with pytest.raises(ValidationError) as error:
        store.update_profile(lambda p: p.model_copy(update={"facts": {"n": "10000000146"}}))
    assert "10000000146" not in str(error.value)
    with pytest.raises(ValidationError):
        store.update_goal("a", lambda g: g.model_copy(update={"limit": 0}))
    assert store.get_profile() == Profile(residence_province="Konya")
    assert store.list_goals() == [Goal(id="a", name="x")]
    old, new = store.update_profile(lambda p: p.model_copy(update={"driving_licences": ["b"]}))
    assert (old.driving_licences, new.driving_licences) == ([], ["B"])


def test_update_goal_needs_an_existing_goal_and_keeps_its_id(store: Store) -> None:
    with pytest.raises(KeyError):
        store.update_goal("yok", lambda g: g)
    store.save_goal(Goal(id="a", name="x"))
    with pytest.raises(ValueError, match="id"):
        store.update_goal("a", lambda g: g.model_copy(update={"id": "b"}))
    assert [g.id for g in store.list_goals()] == ["a"]


def test_tracking_note_with_a_national_id_is_refused(store: Store) -> None:
    store.upsert_jobs(KK, [job("1")], False, NOW)
    with pytest.raises(ValueError, match="kaydedilmez") as error:
        store.set_tracking(f"{KK.value}:1", TrackState.saved, "no: 100 000 001 46", NOW)
    assert "100" not in str(error.value)
    assert store.list_tracking() == []


def test_saved_data_over_the_new_limits_still_loads(store: Store, path: Path) -> None:
    long = "x" * 3000
    profile = Profile(facts={"a": "1"}).model_dump_json().replace('"1"', f'"{long}"')
    goal = Goal(id="g", name="a").model_dump_json().replace('"a"', f'"{long}"')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO profile VALUES (1, ?)", (profile,))
        db.execute("INSERT INTO goals VALUES ('g', ?)", (goal,))
        db.execute(
            "INSERT INTO tracking VALUES ('sbb:1', 'saved', ?, ?, NULL, 0)",
            (long, NOW.isoformat()),
        )
    db.close()
    assert store.get_profile().facts == {"a": long}
    assert [g.name for g in store.list_goals()] == [long]
    assert [t.note for t in store.list_tracking()] == [long]
    with pytest.raises(ValidationError, match="2000"):
        store.update_profile(lambda p: p)
    store.update_profile(lambda p: p.model_copy(update={"facts": {}}))  # it can be removed
    store.update_goal("g", lambda g: g.model_copy(update={"name": "kısa"}))
    assert store.get_profile().facts == {}


def book(round_: str, text: str = "B Sınıfı Sürücü Belgesi sahibi olmak.") -> CodeBook:
    code = QualificationCode(code="6506", text=text, level="ozel")
    return CodeBook(round=round_, codes={code.code: code})


def test_code_books_are_kept_per_round(path: Path) -> None:
    store = Store(path)
    assert store.code_book() is None
    store.save_code_book(book("KPSS-2026/2"))
    store.save_code_book(book("KPSS-2026/1", "eski"))
    store.close()
    store = Store(path)
    assert store.code_book("KPSS-2026/1") == book("KPSS-2026/1", "eski")
    assert store.code_book("KPSS-2025/2") is None
    assert store.code_book() == book("KPSS-2026/2")  # the newest round, not the last saved
    store.save_code_book(book("KPSS-2026/2", "yeni"))
    assert store.code_book("KPSS-2026/2") == book("KPSS-2026/2", "yeni")
    store.delete_user_data()
    assert store.code_book() is not None  # public data


def test_the_newest_round_is_chosen_by_year_and_number(store: Store) -> None:
    for round_ in ("KPSS-2026/10", "KPSS-2026/9", "KPSS-2025/11"):
        store.save_code_book(book(round_))
    newest = store.code_book()
    assert newest is not None and newest.round == "KPSS-2026/10"


def test_a_broken_code_book_is_not_returned(store: Store, path: Path) -> None:
    store.save_code_book(book("KPSS-2026/2"))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE code_books SET data='{'")
    db.close()
    assert store.code_book() is None


def test_a_newer_database_is_refused_without_advice_to_move_it(tmp_path, monkeypatch, caplog):
    path = tmp_path / "kamu.sqlite3"
    Store(path).close()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version=99")
    monkeypatch.setenv("KAMU_ILAN_DATA_DIR", str(tmp_path))
    with pytest.raises(SystemExit):
        server.main()
    assert "daha yeni bir sürüm" in caplog.text and "güncelleyin" in caplog.text
    assert "taşıyın" not in caplog.text
