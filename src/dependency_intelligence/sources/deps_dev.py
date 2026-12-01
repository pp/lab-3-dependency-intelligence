"""deps.dev supply-chain adapter."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

from packaging.version import Version

from dependency_intelligence.domain import (
    DependencyCoordinate,
    FailureKind,
    ServiceName,
    SupplyChainInformation,
)
from dependency_intelligence.errors import SourceRequestError
from dependency_intelligence.http import JsonHttpClient
from dependency_intelligence.upstream_models import (
    DepsGraph,
    DepsMetadata,
    VersionKey,
    parse_response,
)


class DepsDevClient:
    service_name = ServiceName.DEPS_DEV

    def __init__(self, http: JsonHttpClient, *, base_url: str = "https://api.deps.dev") -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")

    async def fetch_supply_chain(self, coordinate: DependencyCoordinate) -> SupplyChainInformation:
        version_url = (
            f"{self._base_url}/v3/systems/PYPI/packages/{quote(coordinate.name, safe='')}"
            f"/versions/{quote(coordinate.version, safe='')}"
        )
        metadata_payload, graph_payload = await self._fetch_both(
            version_url, f"{version_url}:dependencies"
        )
        metadata = parse_response(DepsMetadata, metadata_payload, self.service_name)
        graph = parse_response(DepsGraph, graph_payload, self.service_name)
        self._require_identity(metadata.version_key, coordinate)
        self._require_identity(graph.nodes[0].version_key, coordinate)
        return SupplyChainInformation(
            licenses=tuple(metadata.licenses),
            direct_dependency_count=sum(node.relation == "DIRECT" for node in graph.nodes),
            published_at=metadata.published_at,
        )

    async def _fetch_both(self, metadata_url: str, graph_url: str) -> tuple[Any, Any]:
        outcomes = await asyncio.gather(
            self._http.request_json(self.service_name, "GET", metadata_url),
            self._http.request_json(self.service_name, "GET", graph_url),
            return_exceptions=True,
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        return outcomes[0], outcomes[1]

    def _require_identity(self, key: VersionKey, coordinate: DependencyCoordinate) -> None:
        try:
            reported = key.coordinate()
            matches = reported.name == coordinate.name and Version(reported.version) == Version(
                coordinate.version
            )
        except ValueError:
            matches = False
        if not matches:
            raise SourceRequestError(
                self.service_name,
                FailureKind.INVALID_RESPONSE,
                "response described a different package version",
                retryable=False,
            )
