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
