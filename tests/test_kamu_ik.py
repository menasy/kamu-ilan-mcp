import json
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest

from kamu_ilan_mcp.http import PoliteClient
from kamu_ilan_mcp.models import (
    ISTANBUL,
    AlesRequirement,
    ApplicationMethod,
    EducationLevel,
    InstitutionType,
    JobType,
    PositionDetails,
    SourceName,
)
from kamu_ilan_mcp.sources import kamu_ik
from kamu_ilan_mcp.sources.base import SourceError
from kamu_ilan_mcp.sources.kamu_ik import KamuIK

FIXTURE = Path(__file__).parent / "fixtures" / "kamu_ik_index.json"
INDEX = json.loads(FIXTURE.read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)
URL = "https://www.kamuik.com/veri/kadro-indeks.json"


async def no_sleep(seconds: float) -> None:
    pass


def source(*answers: httpx.Response, clock=lambda: NOW):
    seen: list[httpx.Request] = []
    queue = list(answers) or [httpx.Response(200, json=INDEX)]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    client = PoliteClient(transport=httpx.MockTransport(handler), sleep=no_sleep)
    return client, KamuIK(client, clock=clock), seen


async def jobs(index: object = INDEX):
    client, adapter, _ = source(httpx.Response(200, json=index))
    async with client:
        return [await adapter.fetch(ref) for ref in await adapter.list_refs()]


def changed(**fields):
    record = INDEX["ilanlar"][0] | fields
    return INDEX | {"ilanlar": [record]}


@pytest.mark.anyio
async def test_one_request_and_closed_records_are_skipped():
    client, adapter, seen = source()
    async with client:
        refs = await adapter.list_refs()
        for ref in refs:
            await adapter.fetch(ref)
    assert adapter.name == SourceName.kamu_ik
    assert [str(request.url) for request in seen] == [URL]
    assert [ref.key for ref in refs] == ["aaa1", "bbb2-lise", "ccc3"]
    assert len({ref.fingerprint for ref in refs}) == 3


@pytest.mark.anyio
async def test_record_fields():
    first, second, third = await jobs()
    assert first.id == "kamu_ik:aaa1"
    assert first.institution == "Örnek Belediyesi Personel A.Ş."
    assert first.title == "Büro Personeli, Temizlik Görevlisi"
    assert first.job_type == JobType.surekli_isci
    assert first.institution_type == InstitutionType.belediye
    assert first.application_methods == [
        ApplicationMethod.sahsen,
        ApplicationMethod.posta,
        ApplicationMethod.diger,
    ]
    assert first.published == date(2026, 12, 22)
    assert first.opens_at is None
    assert first.closes_at == datetime(2026, 12, 28, 17, 0, tzinfo=ISTANBUL)
    assert first.close_time_known
    assert first.official_url == "https://www.kamuik.com/ankara/ilan/ornek-aaa1/"
    assert first.text_status == "missing" and first.text == "" and first.clauses == []
    assert second.closes_at == datetime(2026, 12, 24, 23, 59, 59, tzinfo=ISTANBUL)
    assert not second.close_time_known
    assert third.closes_at is None and not third.close_time_known


@pytest.mark.anyio
async def test_kd_rows_become_positions_with_every_named_field():
    job = (await jobs())[0]
    first, second = job.positions
    assert (first.id, second.id) == ("kamu_ik:aaa1#1", "kamu_ik:aaa1#2")
    assert first.title == "Büro Personeli"
    assert first.count == 2 and second.count is None
    assert first.places.provinces == {"Ankara"}
    assert first.places.districts == {"Çankaya"}
    assert second.places.unknown and not second.places.nationwide
    assert first.structured == PositionDetails(
        provinces=["Ankara"],
        education=EducationLevel.onlisans,
        kpss_requirement="gerekli",
        kpss_types=["P93"],
        kpss_min=70,
        age_min=18,
        age_max=35,
        gender="female",
        licences=["B"],
        experience_years=2,
        residence="Ankara",
        departments=["Muhasebe ve Vergi Uygulamaları"],
        experience_required=True,
        language_min=50,
        ales=AlesRequirement(required=True, min_score=70, types=["sayisal"]),
        military="tecil",
        duration="gecici",
        quota_type="engelli",
    )
    assert second.structured == PositionDetails(kpss_requirement="girmeyen_puani_sayilir")


@pytest.mark.anyio
async def test_nationwide_record_with_no_province():
    job = (await jobs())[1]
    assert job.positions[0].places.nationwide
    assert not job.positions[0].places.unknown


@pytest.mark.anyio
async def test_unknown_codes_are_ignored():
    row = INDEX["ilanlar"][0]["kd"][0] | {
        "e": "bilinmeyen",
        "kp": "x",
        "c": "x",
        "as": "x",
        "cs": "x",
        "ok": "x",
        "tb": "yetmiş",
        "eh": "B",
        "il": ["yokboyle"],
    }
    [job] = await jobs(changed(kd=[row], t="x", kt="x", yay="x", yol="sahsen"))
    details = job.positions[0].structured
    assert (details.education, details.kpss_requirement, details.gender) == (None, None, None)
    assert (details.military, details.duration, details.quota_type) == (None, None, None)
    assert details.kpss_min is None and details.licences == [] and details.provinces == []
    assert (job.job_type, job.institution_type, job.published) == (None, None, None)
    assert job.application_methods == []


@pytest.mark.anyio
async def test_record_without_rows_is_one_position():
    [job] = await jobs(changed(kd=[]))
    assert len(job.positions) == 1
    assert job.title == "Örnek kısa başlık"


@pytest.mark.anyio
async def test_broken_records_are_skipped():
    good = INDEX["ilanlar"][0]
    index = INDEX | {"ilanlar": ["x", good | {"id": None}, good | {"y": "//evil/x"}, good]}
    assert [job.source_key for job in await jobs(index)] == ["aaa1"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"v": 1}),
        httpx.Response(200, json=[1]),
        httpx.Response(200, json={"ilanlar": {}}),
        httpx.Response(200, json={"ilanlar": [{"yeni": "biçim"}]}),
        httpx.Response(200, text="<html></html>"),
        httpx.Response(304),
    ],
)
async def test_unexpected_index_raises_changed(answer):
    client, adapter, _ = source(answer)
    async with client:
        with pytest.raises(SourceError) as caught:
            await adapter.list_refs()
    assert caught.value.kind == "changed"


@pytest.mark.anyio
async def test_validators_are_sent_and_not_modified_reuses_the_index():
    headers = {"etag": '"v1"', "last-modified": "Thu, 24 Dec 2026 08:00:00 GMT"}
    later = datetime(2026, 12, 25, 12, 0, tzinfo=ISTANBUL)
    times = iter([NOW, later])
    client, adapter, seen = source(
        httpx.Response(200, json=INDEX, headers=headers),
        httpx.Response(304),
        clock=lambda: next(times),
    )
    async with client:
        first = await adapter.list_refs()
        second = await adapter.list_refs()
    assert "if-none-match" not in seen[0].headers
    assert seen[1].headers["if-none-match"] == '"v1"'
    assert seen[1].headers["if-modified-since"] == headers["last-modified"]
    assert [ref.key for ref in first] == ["aaa1", "bbb2-lise", "ccc3"]
    assert [ref.key for ref in second] == ["aaa1", "ccc3"]


# --- Untrusted input ---------------------------------------------------------


def records(*changes):
    """One record per mapping, each the first fixture record with those fields changed."""
    base = INDEX["ilanlar"][0]
    return INDEX | {
        "ilanlar": [base | {"id": f"r{n}"} | change for n, change in enumerate(changes)]
    }


async def read(index: object):
    content = index if isinstance(index, bytes) else json.dumps(index).encode()
    client, adapter, _ = source(httpx.Response(200, content=content))
    async with client:
        return adapter, [await adapter.fetch(ref) for ref in await adapter.list_refs()]


@pytest.mark.anyio
async def test_records_with_an_unsafe_id_or_path_are_skipped_and_counted(caplog):
    bad = [
        {"id": "a b"},
        {"id": "a" * 65},
        {"id": "<script>"},
        {"id": "ab\u200b"},
        {"id": 7},
        {"y": "/a b"},
        {"y": "/a\u202e"},
        {"y": "/<b>"},
        {"y": '/a"onload'},
        {"y": "/" + "a" * 400},
        {"y": "//evil.example/x"},
        {"y": "https://evil.example/x"},
    ]
    adapter, found = await read(records({}, *bad))
    assert [job.source_key for job in found] == ["r0"]
    assert adapter.skipped == len(bad)
    assert f"{len(bad)} kayıt atlandı" in caplog.text


@pytest.mark.anyio
async def test_one_record_that_raises_leaves_the_others(monkeypatch):
    real = kamu_ik._title

    def flaky(record):
        if record["id"] == "r0":
            raise OverflowError
        return real(record)

    monkeypatch.setattr(kamu_ik, "_title", flaky)
    adapter, found = await read(records({}, {}))
    assert [job.source_key for job in found] == ["r1"]
    assert adapter.skipped == 1


@pytest.mark.anyio
async def test_extreme_numbers_and_dates_are_not_stated():
    row = {
        "u": "Memur",
        "a": 10**12,
        "ya": 1,
        "yu": 9999,
        "tb": 10**400,
        "ap": 1e400,
        "al": 1,
        "dy": float("nan"),
        "yd": 500,
    }
    _, [job] = await read(records({"kd": [row], "bit": "9999-12-31", "yay": "0001-01-01"}))
    assert job.closes_at is None and job.published is None
    [position] = job.positions
    assert position.count is None
    found = position.structured
    assert (found.age_min, found.age_max, found.kpss_min) == (None, None, None)
    assert (found.experience_years, found.language_min, found.ales.min_score) == (None, None, None)


@pytest.mark.anyio
async def test_an_endless_number_costs_only_its_own_field():
    text = json.dumps(records({"kd": [{"u": "Memur", "yu": 0}]}, {}))
    content = text.replace('"yu": 0', '"yu": ' + "9" * 5000).encode()
    _, found = await read(content)
    assert len(found) == 2
    assert found[0].positions[0].structured.age_max is None


@pytest.mark.anyio
async def test_deeply_nested_json_is_a_source_error():
    with pytest.raises(SourceError) as caught:
        await read(b"[" * 300_000 + b"]" * 300_000)
    assert caught.value.kind == "changed"


@pytest.mark.anyio
async def test_strings_are_cleaned_and_capped():
    hidden = "\u202e\u200b\x00\ufeff"
    row = {"u": f"Büro{hidden} Personeli", "ikr": "x" * 900, "ic": "d"}
    _, [job] = await read(records({"k": f"ÖRNEK{hidden} " + "K" * 900, "kd": [row]}))
    assert len(job.institution) == 300 and "\u202e" not in job.institution
    assert job.title == "Büro Personeli"
    assert len(job.positions[0].structured.residence) == 300


@pytest.mark.anyio
async def test_a_long_joined_title_keeps_whole_names():
    rows = [{"u": f"Uzman Yardımcısı Kadrosu {n}"} for n in range(60)]
    _, [job] = await read(records({"kd": rows}))
    assert len(job.title) <= 500
    shown = job.title.split(", ")
    assert shown[0] == "Uzman Yardımcısı Kadrosu 0"
    assert job.title.endswith(f" ve {60 - len(shown)} kadro daha")
    assert len(job.positions) == 60
