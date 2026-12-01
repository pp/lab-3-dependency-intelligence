from __future__ import annotations

from typing import Any

import httpx
import pytest

from dependency_intelligence.domain import DependencyCoordinate, FailureKind
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.sources import PyPIClient


async def fetch(payload: Any, *, status: int = 200) -> Any:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        http = JsonHttpClient(client, max_attempts=1)
        result = await PyPIClient(http, base_url="https://fixture/").fetch_metadata(
            DependencyCoordinate("Demo_Pkg", "1.0")
        )
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/pypi/demo-pkg/json"
    return result


@pytest.mark.sources
async def test_pypi_returns_latest_version_and_requires_python() -> None:
    metadata = await fetch({"info": {"version": "2.1.0", "requires_python": ">=3.9"}})
    assert metadata.latest_version == "2.1.0"
    assert metadata.requires_python == ">=3.9"


@pytest.mark.sources
async def test_pypi_requires_python_may_be_absent_or_null() -> None:
    assert (await fetch({"info": {"version": "1.0"}})).requires_python is None
    assert (
        await fetch({"info": {"version": "1.0", "requires_python": None}})
    ).requires_python is None


@pytest.mark.sources
@pytest.mark.parametrize(
    "payload",
    [
        {"unexpected": True},
        {"info": {}},
        {"info": {"version": ""}},
        {"info": {"version": "not a version"}},
        {"info": {"version": 2}},
        {"info": {"version": "1.0", "requires_python": 3}},
        ["info"],
        None,
    ],
)
async def test_pypi_malformed_payload_is_invalid_response(payload: Any) -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch(payload)
    assert captured.value.failure.kind is FailureKind.INVALID_RESPONSE
    assert captured.value.failure.service.value == "pypi"
    assert not captured.value.failure.retryable


@pytest.mark.sources
async def test_pypi_not_found_is_attributed() -> None:
    with pytest.raises(SourceRequestError) as captured:
        await fetch({"message": "private body"}, status=404)
    assert captured.value.failure.kind is FailureKind.NOT_FOUND
    assert "private body" not in captured.value.failure.detail
