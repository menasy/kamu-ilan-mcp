"""Measure the eligibility engine against the labels in ``labels.jsonl``.

Needs the announcement samples in ``plans/samples/``, which are not in the repository.
Nothing is sent over the network: the real adapters read the samples through a mock
transport at a fixed clock.

Run: ``.venv/bin/python evals/run_accuracy.py``
"""

import asyncio
import json
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from kamu_ilan_mcp import eligibility
from kamu_ilan_mcp.conditions import check, extract
from kamu_ilan_mcp.http import PoliteClient
from kamu_ilan_mcp.merge import JobView, job_view, merge_jobs
from kamu_ilan_mcp.models import (
    ISTANBUL,
    Clause,
    ClauseReview,
    Job,
    Position,
    Profile,
    Review,
    SourceName,
    Status,
    Verdict,
)
from kamu_ilan_mcp.search import is_expired, search
from kamu_ilan_mcp.sources.kamu_ik import INDEX_URL, KamuIK
from kamu_ilan_mcp.sources.kariyer_kapisi import DETAIL_URL, FEED_URL, KariyerKapisi
from kamu_ilan_mcp.sources.sbb import HOME_URL, SBB, SbbRef
from kamu_ilan_mcp.store import Store
from kamu_ilan_mcp.text import fold

EVALS = Path(__file__).resolve().parent
SAMPLES = EVALS.parent / "plans" / "samples"
SAMPLE_FILES = (
    "sbb_home.html",
    "sbb_texts.json",
    "sbb_pdf",
    "kariyer_kapisi_rss.xml",
    "kariyer_kapisi_details.json",
    "kamu_ik_index.json",
)
NOW = datetime(2026, 12, 24, 12, tzinfo=ISTANBUL)
# Late enough for part of the samples to be past their deadline.
LATER = datetime(2027, 1, 8, 12, tzinfo=ISTANBUL)
RECALL_TARGET = 0.95
DEFINITE_TARGET = 0.70


@dataclass(frozen=True)
class Record:
    """One labelled position and profile, with what the engine said."""

    ident: str
    expected: Status
    got: Status
    readable: bool  # the official announcement text was read
    reasons: list[str] = field(default_factory=list)
    note: str = ""


@dataclass(frozen=True)
class Scores:
    total: int
    false_eligible: list[Record]
    false_not_eligible: list[Record]
    positives: int  # labelled eligible or maybe
    kept: int  # of those, not rejected by the engine
    readable: int
    definite: int  # of the readable ones, eligible or not eligible

    @property
    def recall(self) -> float | None:
        return self.kept / self.positives if self.positives else None

    @property
    def definite_rate(self) -> float | None:
        return self.definite / self.readable if self.readable else None


def score(records: Sequence[Record]) -> Scores:
    positive = [r for r in records if r.expected != Status.not_eligible]
    readable = [r for r in records if r.readable]
    return Scores(
        total=len(records),
        false_eligible=[
            r for r in records if r.got == Status.eligible and r.expected != Status.eligible
        ],
        false_not_eligible=[
            r for r in records if r.got == Status.not_eligible and r.expected != Status.not_eligible
        ],
        positives=len(positive),
        kept=sum(r.got != Status.not_eligible for r in positive),
        readable=len(readable),
        definite=sum(r.got != Status.maybe for r in readable),
    )


def _flat(text: str) -> str:
    return " ".join(fold(text).split())


def review_answers(
    clauses: Sequence[Clause], conditions: Sequence[dict[str, str]]
) -> tuple[list[ClauseReview], list[str]]:
    """Answers an AI would give if it agreed with the label, and the quotes left unplaced.

    A clause holding the quote of a failed condition is ``not_met``, one holding the quote
    of an open condition is ``unknown`` and every other clause is ``met``.
    """
    verdicts: dict[str, Verdict] = {}
    unplaced = []
    for condition in conditions:
        if condition["verdict"] == "met":
            continue
        quote = _flat(condition["evidence"])
        verdict = Verdict(condition["verdict"])
        hits = [
            c.id
            for c in clauses
            if quote in _flat(c.text) or (len(c.text) > 30 and _flat(c.text) in quote)
        ]
        if not hits:
            unplaced.append(condition["evidence"])
        for ident in hits:
            if verdicts.get(ident) != Verdict.not_met:
                verdicts[ident] = verdict
    answers = [
        ClauseReview(
            clause_id=c.id,
            verdict=verdicts.get(c.id, Verdict.met),
            reason="etiket" if c.id in verdicts else "",
        )
        for c in clauses
    ]
    return answers, unplaced


def load_labels(path: Path = EVALS / "labels.jsonl") -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def load_profiles(path: Path = EVALS / "profiles.json") -> dict[str, Profile]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        name: Profile.model_validate(value["profile"])
        for name, value in data.items()
        if name != "assumptions_for_all"
    }


def missing_samples(folder: Path) -> list[str]:
    return [name for name in SAMPLE_FILES if not (folder / name).exists()]


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", fold(text)))


async def load_jobs(folder: Path, wanted: Iterable[str]) -> list[Job]:
    """Every sample announcement, read by the real adapters.

    ``wanted`` are SBB keys that must be loaded even when the samples hold no PDF for them.
    """
    texts = json.loads((folder / "sbb_texts.json").read_text(encoding="utf-8"))
    details = json.loads((folder / "kariyer_kapisi_details.json").read_text(encoding="utf-8"))
    # A local sample file; expat resolves no external entities.
    feed = ET.fromstring((folder / "kariyer_kapisi_rss.xml").read_bytes())  # noqa: S314
    guids = []
    for item in feed.iterfind("channel/item"):
        found = re.search(r"i=([0-9a-f-]{36})", item.findtext("guid") or "")
        guids.append(found.group(1) if found else "")
    fixed = {
        HOME_URL: (folder / "sbb_home.html", "text/html; charset=utf-8"),
        FEED_URL: (folder / "kariyer_kapisi_rss.xml", "application/rss+xml"),
        INDEX_URL: (folder / "kamu_ik_index.json", "application/json"),
    }
    pdfs: dict[str, Path | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in fixed:
            path, kind = fixed[url]
            return httpx.Response(200, content=path.read_bytes(), headers={"content-type": kind})
        if url in pdfs:
            pdf = pdfs[url]
            return httpx.Response(200, content=pdf.read_bytes() if pdf else b"%PDF-1.4")
        if "kariyerkapisi" in url:
            detail, positions = details[guids.index(json.loads(request.content)["ilanGuid"])]
            return httpx.Response(200, json=detail if url == DETAIL_URL else positions)
        return httpx.Response(404)

    async def nosleep(_: float) -> None:
        return None

    jobs: list[Job] = []
    async with PoliteClient(transport=httpx.MockTransport(handler), sleep=nosleep) as client:
        kariyer = KariyerKapisi(client)
        for ref in await kariyer.list_refs():
            jobs.append(await kariyer.fetch(ref))

        sbb = SBB(client, clock=lambda: NOW)
        refs = [r for r in await sbb.list_refs() if isinstance(r, SbbRef)]
        picked = {}
        for index, (title, _, _) in enumerate(texts):
            hits = [r for r in refs if _norm(title).startswith(_norm(f"{r.institution} {r.title}"))]
            pdf = folder / "sbb_pdf" / str(index)
            if len(hits) == 1 and pdf.exists():
                pdfs[hits[0].url] = pdf
                picked[hits[0].key] = hits[0]
        for ref in refs:
            if ref.key in set(wanted) and ref.key not in picked:
                pdfs[ref.url] = None
                picked[ref.key] = ref
        for ref in picked.values():
            jobs.append(await sbb.fetch(ref))

        kamu_ik = KamuIK(client, clock=lambda: NOW)
        for ref in await kamu_ik.list_refs():
            jobs.append(await kamu_ik.fetch(ref))
    return jobs


def judge(
    ident: str, job: Job, position: Position, profile: Profile, label: dict[str, Any]
) -> tuple[Record, Record]:
    """The engine's answer without a review, and with one built from the label."""
    checks = check(extract(job, position), profile, NOW)
    clauses = eligibility.clauses_to_review(job, position, checks).review
    answers, unplaced = review_answers(clauses, label["conditions"])
    review = Review(
        position_id=position.id,
        profile_hash=eligibility.profile_hash(profile),
        text_version=eligibility.text_version_of(job, position),
        answers=answers,
        saved_at=NOW,
    )
    note = f"etiket: {label['why']}"
    if unplaced:
        note += f" | cümleye yerleşmeyen alıntı: {unplaced}"
    readable = job.source != SourceName.kamu_ik and job.text_status == "ok"
    records = []
    for given in (None, review):
        found = eligibility.final_status(job, position, profile, checks, given)
        records.append(
            Record(
                ident=ident,
                expected=Status(label["verdict"]),
                got=found.status,
                readable=readable,
                reasons=found.reasons,
                note=note,
            )
        )
    return records[0], records[1]


def evaluate(
    jobs: list[Job], labels: list[dict[str, Any]], profiles: dict[str, Profile]
) -> dict[str, list[Record]]:
    """Records per run: without review, with review, and with review on merged jobs."""
    by_key = {(j.source.value, j.source_key): j for j in jobs}
    views: dict[str, JobView] = {}
    for merged in merge_jobs(jobs):
        view = job_view(merged)
        views[view.job.id] = view
    runs: dict[str, list[Record]] = {"plain": [], "reviewed": [], "merged": [], "absent": []}
    for entry in labels:
        number = entry["position"]
        job = by_key.get((entry["source"], entry["source_key"]))
        position = (
            next((p for p in job.positions if p.id == f"{job.id}#{number}"), None) if job else None
        )
        for name, label in entry["labels"].items():
            ident = f"{entry['source']}:{entry['source_key']}#{number} {name}"
            if job is None or position is None:
                runs["absent"].append(
                    Record(ident, Status(label["verdict"]), Status.maybe, readable=False)
                )
                continue
            plain, reviewed = judge(ident, job, position, profiles[name], label)
            runs["plain"].append(plain)
            runs["reviewed"].append(reviewed)
            # What a user sees: the same position after sources are merged. Kamu İK labels
            # were made without the official text, so they are not compared there.
            joined = views.get(job.id)
            if joined is None or job.source == SourceName.kamu_ik:
                continue
            seen = next((p for p in joined.positions if p.id == position.id), None)
            if seen is not None:
                runs["merged"].append(judge(ident, joined.job, seen, profiles[name], label)[1])
    return runs


def expired_shown(jobs: list[Job], profile: Profile, now: datetime) -> tuple[int, int, int]:
    """Search a fresh store: (jobs listed, listed although expired, expired in the samples)."""
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / "eval.db")
        try:
            for source in SourceName:
                own = [j for j in jobs if j.source == source]
                store.upsert_jobs(source, own, True, now)
            store.save_profile(profile)
            listed = expired = offset = 0
            while True:
                found = search(store, [], now, offset=offset, limit=30)
                for group in found.groups:
                    for item in group.items:
                        listed += 1
                        expired += is_expired(item.job.primary, now)
                if not found.has_more or found.next_offset is None:
                    break
                offset = found.next_offset
        finally:
            store.close()
    return listed, expired, sum(is_expired(j, now) for j in jobs)


def shown_though_apart(
    jobs: list[Job], profiles: dict[str, Profile], now: datetime
) -> dict[str, tuple[int, list[str]]]:
    """Per faculty profile: ads a merged search should set apart, and those it lists."""
    expected = json.loads((EVALS / "faculty_apart.json").read_text(encoding="utf-8"))
    every = sorted({key for name in profiles for key in expected[name]})
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / "kamu.sqlite3")
        for source in sorted({job.source for job in jobs}):
            store.upsert_jobs(source, [j for j in jobs if j.source == source], False, now)
        found = {}
        for name, profile in profiles.items():
            store.save_profile(profile)
            listed: set[str] = set()
            offset: int | None = 0
            while offset is not None:
                result = search(store, [], now, limit=30, offset=offset)
                listed |= {
                    source.source_key
                    for group in result.groups
                    for item in group.items
                    for source in item.job.sources
                }
                offset = result.next_offset
            found[name] = (len(expected[name]), [k for k in every if k in listed])
    return found


def _percent(value: float | None) -> str:
    return "ölçülemedi" if value is None else f"%{value * 100:.1f}"


def _report(title: str, records: list[Record]) -> None:
    s = score(records)
    print(f"\n== {title}: {s.total} değerlendirme ==")
    print(f"yanlış Uygun       : {len(s.false_eligible)} (hedef 0)")
    print(f"yanlış Uygun değil : {len(s.false_not_eligible)}")
    print(f"recall             : {_percent(s.recall)} ({s.kept}/{s.positives}, hedef >= %95)")
    print(
        f"kesin sonuç oranı  : {_percent(s.definite_rate)} ({s.definite}/{s.readable} "
        "okunabilen resmî metin, hedef >= %70)"
    )
    table = Counter((r.expected.value, r.got.value) for r in records)
    print(
        "etiket -> motor    :", ", ".join(f"{a}->{b}: {n}" for (a, b), n in sorted(table.items()))
    )
    for name, wrong in (
        ("YANLIŞ UYGUN", s.false_eligible),
        ("YANLIŞ UYGUN DEĞİL", s.false_not_eligible),
    ):
        for r in wrong:
            print(f"\n  {name}: {r.ident} (etiket {r.expected.value})")
            for reason in r.reasons[:3]:
                print(f"    motor: {reason[:500]}")
            print(f"    {r.note[:400]}")


def main() -> int:
    missing = missing_samples(SAMPLES)
    if missing:
        print(
            f"ÖLÇÜM YAPILMADI: örnek ilanlar yok ({SAMPLES}). Eksik: {', '.join(missing)}. "
            "Bu dosyalar depoda değildir."
        )
        return 2
    labels = load_labels()
    profiles = load_profiles()
    wanted = [
        e["source_key"]
        for e in [*labels, *load_labels(EVALS / "faculty_labels.jsonl")]
        if e["source"] == "sbb"
    ]
    jobs = asyncio.run(load_jobs(SAMPLES, wanted))
    print(f"{len(jobs)} ilan yüklendi, {len(labels)} pozisyon x {len(profiles)} profil, saat {NOW}")
    runs = evaluate(jobs, labels, profiles)
    if runs["absent"]:
        print(f"\nBULUNAMAYAN etiketli kayıt: {[r.ident for r in runs['absent']]}")
    _report("İncelemesiz", runs["plain"])
    _report("Etiketten üretilen incelemeyle", runs["reviewed"])
    _report("Kaynaklar birleştirildikten sonra, incelemeyle", runs["merged"])
    faculty = evaluate(
        jobs,
        load_labels(EVALS / "faculty_labels.jsonl"),
        load_profiles(EVALS / "faculty_profiles.json"),
    )
    if faculty["absent"]:
        print(f"\nBULUNAMAYAN fakülte kaydı: {[r.ident for r in faculty['absent']]}")
    _report("Fakülte şartı, incelemesiz", faculty["plain"])
    _report("Fakülte şartı, incelemeyle", faculty["reviewed"])
    profiles_f = load_profiles(EVALS / "faculty_profiles.json")
    for name, (expected, seen) in shown_though_apart(jobs, profiles_f, NOW).items():
        wrong = len(seen) if expected else 0
        print(
            f"ayrı tutulması gereken ama listelenen, {name}: {wrong} (hedef 0; "
            f"beklenen ayrı {expected}, bu profilin listelediği izlenen ilan {len(seen)})"
        )
    print()
    for now in (NOW, LATER):
        for name, profile in profiles.items():
            listed, shown, total = expired_shown(jobs, profile, now)
            print(
                f"süresi geçmiş, saat {now:%d.%m.%Y}, {name}: {shown} gösterildi "
                f"(hedef 0; örneklerde süresi geçmiş {total} ilan, listelenen {listed})"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
