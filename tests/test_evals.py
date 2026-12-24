"""The accuracy script's metrics and the label files. No announcement samples needed."""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from kamu_ilan_mcp.models import Clause, SourceName, Status, Verdict

_PATH = Path(__file__).resolve().parents[1] / "evals" / "run_accuracy.py"
_SPEC = importlib.util.spec_from_file_location("run_accuracy", _PATH)
assert _SPEC and _SPEC.loader
accuracy = importlib.util.module_from_spec(_SPEC)
sys.modules["run_accuracy"] = accuracy
_SPEC.loader.exec_module(accuracy)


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
