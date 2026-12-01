from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from dependency_intelligence.domain import DependencyCoordinate, FailureKind, ServiceName
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.sources import OSVClient


async def query(payload: Any, *, status: int = 200) -> tuple[Any, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        http = JsonHttpClient(client, max_attempts=1)
        result = await OSVClient(http, base_url="https://fixture/").fetch_vulnerabilities(
            DependencyCoordinate("Demo_Pkg", "1.0")
        )
    return result, seen


@pytest.mark.sources
async def test_osv_sends_exact_coordinate() -> None:
    _, seen = await query({})
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/v1/query"
    assert json.loads(seen[0].content) == {
        "package": {"name": "demo-pkg", "ecosystem": "PyPI"},
        "version": "1.0",
    }


@pytest.mark.sources
async def test_osv_omitted_or_empty_vulns_is_successful_empty_answer() -> None:
    assert (await query({}))[0] == ()
    assert (await query({"vulns": []}))[0] == ()


@pytest.mark.sources
async def test_osv_merges_transitive_aliases_and_keeps_summary() -> None:
    advisories, _ = await query(
        {
            "vulns": [
                {"id": "PYSEC-2", "aliases": ["CVE-2"]},
                {"id": "PYSEC-1", "aliases": ["CVE-1", "CVE-2"]},
                {"id": "GHSA-1", "aliases": ["CVE-1"], "summary": "fixture"},
                {"id": "PYSEC-9", "aliases": []},
            ]
        }
    )
    assert [item.identifier for item in advisories] == ["GHSA-1", "PYSEC-9"]
    assert set(advisories[0].aliases) == {"CVE-1", "CVE-2", "PYSEC-1", "PYSEC-2"}
    assert advisories[0].summary == "fixture"


@pytest.mark.sources
async def test_osv_merge_result_is_independent_of_input_order() -> None:
    entries = [
        {"id": "PYSEC-2", "aliases": ["CVE-2"]},
        {"id": "PYSEC-1", "aliases": ["CVE-1", "CVE-2"]},
        {"id": "GHSA-1", "aliases": ["CVE-1"], "summary": "fixture"},
    ]
    forward, _ = await query({"vulns": entries})
    backward, _ = await query({"vulns": entries[::-1]})
    assert forward == backward


@pytest.mark.sources
@pytest.mark.parametrize(
    "payload",
    [
        {"vulns": "invalid"},
        {"vulns": [{"aliases": []}]},
        {"vulns": [{"id": ""}]},
        {"vulns": [{"id": "GHSA-1", "aliases": ["  "]}]},
        {"vulns": [{"id": "GHSA-1", "aliases": "CVE-1"}]},
        {"vulns": [{"id": "GHSA-1", "summary": 3}]},
        {"vulns": None},
        ["vulns"],
    ],
)
async def test_osv_malformed_payload_is_invalid_response(payload: Any) -> None:
    with pytest.raises(SourceRequestError) as captured:
        await query(payload)
    assert captured.value.failure.kind is FailureKind.INVALID_RESPONSE
    assert captured.value.failure.service is ServiceName.OSV


@pytest.mark.sources
async def test_osv_server_error_is_retryable_unavailable() -> None:
    with pytest.raises(SourceRequestError) as captured:
        await query({"message": "secret"}, status=503)
    assert captured.value.failure.kind is FailureKind.UNAVAILABLE
    assert captured.value.failure.retryable
    assert captured.value.failure.status_code == 503
