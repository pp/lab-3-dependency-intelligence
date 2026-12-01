from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast

import httpx
import pytest

from dependency_intelligence.domain import DependencyCoordinate, FailureKind, ServiceName
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.sources import DepsDevClient

from .fakes import StartGate

COORDINATE = DependencyCoordinate("Demo_Pkg", "1.0")


def key(name: str = "demo-pkg", version: str = "1.0") -> dict[str, str]:
    return {"system": "PYPI", "name": name, "version": version}


def graph(*relations: str) -> dict[str, Any]:
    return {"nodes": [{"versionKey": key(), "relation": relation} for relation in relations]}


METADATA: dict[str, Any] = {
    "versionKey": key(),
    "licenses": ["MIT", "Apache-2.0"],
    "publishedAt": "2024-01-01T00:00:00Z",
}


async def fetch(
    metadata: Any = METADATA,
    dependencies: Any = None,
    *,
    metadata_status: int = 200,
    graph_status: int = 200,
) -> Any:
    dependencies = (
        graph("SELF", "DIRECT", "INDIRECT", "DIRECT") if dependencies is None else dependencies
    )
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith(":dependencies"):
            return httpx.Response(graph_status, json=dependencies)
        return httpx.Response(metadata_status, json=metadata)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        http = JsonHttpClient(client, max_attempts=1)
        result = await DepsDevClient(http, base_url="https://fixture/").fetch_supply_chain(
            COORDINATE
        )
    assert sorted(seen) == [
        "/v3/systems/PYPI/packages/demo-pkg/versions/1.0",
        "/v3/systems/PYPI/packages/demo-pkg/versions/1.0:dependencies",
    ]
    return result


async def failure_of(**kwargs: Any) -> SourceRequestError:
    with pytest.raises(SourceRequestError) as captured:
        await fetch(**kwargs)
    return captured.value


@pytest.mark.sources
async def test_deps_dev_translates_metadata_and_direct_count() -> None:
    result = await fetch()
    assert result.licenses == ("MIT", "Apache-2.0")
    assert result.published_at == "2024-01-01T00:00:00Z"
    assert result.direct_dependency_count == 2


@pytest.mark.sources
async def test_deps_dev_missing_repeated_fields_are_valid_empty_lists() -> None:
    result = await fetch(
        metadata={"versionKey": key()},
        dependencies=graph("SELF"),
    )
    assert result.licenses == ()
    assert result.published_at is None
    assert result.direct_dependency_count == 0


@pytest.mark.sources
@pytest.mark.parametrize(
    "dependencies",
    [
        {},
        {"nodes": []},
        graph("DIRECT"),
        graph("SELF", "SELF"),
        graph("SELF", "BOGUS"),
        {**graph("SELF"), "error": "partial graph"},
        {
            "nodes": [
                {"versionKey": key(), "relation": "SELF", "errors": ["resolution failed"]},
            ]
        },
        ["nodes"],
    ],
)
async def test_deps_dev_invalid_or_incomplete_graph_is_invalid_response(
    dependencies: Any,
) -> None:
    error = await failure_of(dependencies=dependencies)
    assert error.failure.kind is FailureKind.INVALID_RESPONSE
    assert error.failure.service is ServiceName.DEPS_DEV


@pytest.mark.sources
@pytest.mark.parametrize(
    "metadata",
    [
        {"licenses": ["MIT"]},
        {"versionKey": key(), "licenses": "invalid"},
        {"versionKey": key(), "publishedAt": 5},
        {"versionKey": {"system": "NPM", "name": "demo-pkg", "version": "1.0"}},
        {"versionKey": key(name="not a package")},
        {"versionKey": key(version="not-a-version")},
        None,
    ],
)
async def test_deps_dev_invalid_metadata_is_invalid_response(metadata: Any) -> None:
    error = await failure_of(metadata=metadata)
    assert error.failure.kind is FailureKind.INVALID_RESPONSE


@pytest.mark.sources
async def test_deps_dev_response_for_another_version_is_rejected() -> None:
    wrong_metadata = await failure_of(metadata={**METADATA, "versionKey": key(version="2.0")})
    wrong_graph = await failure_of(
        dependencies={"nodes": [{"versionKey": key(name="other"), "relation": "SELF"}]}
    )
    assert wrong_metadata.failure.kind is FailureKind.INVALID_RESPONSE
    assert wrong_graph.failure.kind is FailureKind.INVALID_RESPONSE


@pytest.mark.sources
async def test_deps_dev_accepts_equivalent_version_spelling() -> None:
    result = await fetch(
        metadata={**METADATA, "versionKey": key(version="1.0.0")},
        dependencies=graph("SELF"),
    )
    assert result.direct_dependency_count == 0


@pytest.mark.sources
async def test_deps_dev_reports_metadata_failure_first_when_both_fail() -> None:
    error = await failure_of(metadata_status=404, graph_status=503)
    assert error.failure.kind is FailureKind.NOT_FOUND


@pytest.mark.sources
async def test_deps_dev_single_endpoint_failure_is_attributed() -> None:
    error = await failure_of(graph_status=503)
    assert error.failure.kind is FailureKind.UNAVAILABLE
    assert error.failure.retryable
    assert error.failure.service is ServiceName.DEPS_DEV


class GateHttp:
    def __init__(self, fail_graph: Callable[[], Exception] | None = None) -> None:
        self.gate = StartGate(2)
        self.fail_graph = fail_graph

    async def request_json(
        self,
        service: ServiceName,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self.gate.wait()
        if url.endswith(":dependencies"):
            if self.fail_graph:
                raise self.fail_graph()
            return graph("SELF")
        return METADATA


@pytest.mark.sources
async def test_deps_dev_cancellation_cancels_both_requests() -> None:
    fake = GateHttp()
    client = DepsDevClient(cast(JsonHttpClient, fake), base_url="https://fixture")
    task = asyncio.create_task(client.fetch_supply_chain(COORDINATE))
    await asyncio.wait_for(fake.gate.all_started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.gate.cancelled == 2


@pytest.mark.sources
async def test_deps_dev_unexpected_error_propagates_after_sibling_finishes() -> None:
    fake = GateHttp(fail_graph=lambda: RuntimeError("boom"))
    client = DepsDevClient(cast(JsonHttpClient, fake), base_url="https://fixture")
    task = asyncio.create_task(client.fetch_supply_chain(COORDINATE))
    await asyncio.wait_for(fake.gate.all_started.wait(), timeout=1)
    fake.gate.release.set()
    with pytest.raises(RuntimeError):
        await task
