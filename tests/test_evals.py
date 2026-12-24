"""The accuracy script's metrics, the label files and the server bridge. No samples needed."""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from kamu_ilan_mcp.models import Clause, SourceName, Status, Verdict
from kamu_ilan_mcp.store import Store

_EVALS = Path(__file__).resolve().parents[1] / "evals"


def load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, _EVALS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


accuracy = load("run_accuracy")


def record(expected: Status, got: Status, readable: bool = True) -> Any:
    return accuracy.Record("x", expected, got, readable)


def test_score_counts_both_kinds_of_wrong_answer() -> None:
    scores = accuracy.score(
        [
            record(Status.maybe, Status.eligible),
            record(Status.not_eligible, Status.eligible),
            record(Status.eligible, Status.not_eligible),
            record(Status.eligible, Status.eligible),
            record(Status.not_eligible, Status.not_eligible),
        ]
    )
    assert len(scores.false_eligible) == 2
    assert len(scores.false_not_eligible) == 1
    assert (scores.kept, scores.positives) == (2, 3)


def test_definite_rate_ignores_unreadable_announcements() -> None:
    scores = accuracy.score(
        [
            record(Status.eligible, Status.maybe),
            record(Status.not_eligible, Status.not_eligible),
            record(Status.maybe, Status.maybe, readable=False),
        ]
    )
    assert scores.definite_rate == 0.5


def test_score_of_nothing_has_no_rates() -> None:
    scores = accuracy.score([])
    assert scores.recall is None
    assert scores.definite_rate is None


def test_review_answers_follow_the_quotes() -> None:
    clauses = [
        Clause(id="c1", text="Lisans mezunu olmak."),
        Clause(id="c2", text="En fazla iki kez katılmış olmak."),
        Clause(id="c3", text="Başvurular internetten yapılır."),
    ]
    answers, unplaced = accuracy.review_answers(
        clauses,
        [
            {"field": "education", "verdict": "not_met", "evidence": "LİSANS  mezunu olmak"},
            {"field": "other", "verdict": "unknown", "evidence": "en fazla iki kez"},
            {"field": "age", "verdict": "met", "evidence": "internetten"},
            {"field": "kpss", "verdict": "not_met", "evidence": "KPSS P3 70"},
        ],
    )
    assert [a.verdict for a in answers] == [Verdict.not_met, Verdict.unknown, Verdict.met]
    assert unplaced == ["KPSS P3 70"]


def test_labels_have_the_expected_shape() -> None:
    labels = accuracy.load_labels()
    names = set(accuracy.load_profiles())
    assert names == {"p1", "p2", "p3"}
    keys = [(e["source"], e["source_key"], e["position"]) for e in labels]
    assert len(set(keys)) == len(keys) >= 36
    for entry in labels:
        assert entry["source"] in {s.value for s in SourceName}
        assert set(entry["labels"]) == names
        for label in entry["labels"].values():
            Status(label["verdict"])
            assert label["why"]
            for condition in label["conditions"]:
                assert Verdict(condition["verdict"]) != Verdict.not_a_condition
                assert 0 < len(condition["evidence"]) <= 200


def test_a_rejected_label_names_a_failed_condition() -> None:
    for entry in accuracy.load_labels():
        for name, label in entry["labels"].items():
            if label["verdict"] == "not_eligible":
                verdicts = {c["verdict"] for c in label["conditions"]}
                assert "not_met" in verdicts, (entry["source_key"], name)


def test_missing_samples_are_reported_clearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(accuracy, "SAMPLES", tmp_path)
    assert accuracy.main() == 2
    assert "örnek ilanlar yok" in capsys.readouterr().out


def test_bridge_prints_what_the_real_server_answers(tmp_path: Path) -> None:
    bridge = load("mcp_bridge")
    Store(tmp_path / bridge.DATABASE).close()
    listing, _ = bridge.talk(tmp_path)
    assert "# Server instructions" in listing
    assert "## kamu_search_jobs" in listing
    answer, structured = bridge.talk(tmp_path, "kamu_get_profile")
    assert answer.startswith("Profil")
    assert structured > 0


def test_bridge_refuses_a_folder_without_a_database(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        load("mcp_bridge").talk(tmp_path)
