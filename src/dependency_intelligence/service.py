"""Dependency scan orchestration: package concurrency, single-flight, and caching."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from .domain import (
    CacheStatus,
    DependencyCoordinate,
    DependencyScanResult,
    FailureKind,
    PackageAssessment,
    PackageMetadata,
    ProjectScanReport,
    ServiceName,
    SourceFailure,
    SupplyChainInformation,
    Vulnerability,
)
from .errors import SourceRequestError
from .ports import AssessmentCache, PackageMetadataSource, SupplyChainSource, VulnerabilitySource
from .singleflight import SingleFlight


@dataclass(frozen=True, slots=True)
class _Loaded:
    assessment: PackageAssessment | None
    failures: tuple[SourceFailure, ...]
    from_cache: bool


class DependencyScanner:
    def __init__(
        self,
        *,
        metadata_source: PackageMetadataSource,
        vulnerability_source: VulnerabilitySource,
        supply_chain_source: SupplyChainSource,
        cache: AssessmentCache,
        max_concurrent_packages: int = 8,
    ) -> None:
        if max_concurrent_packages <= 0:
            raise ValueError("max_concurrent_packages must be positive")
        self._metadata_source = metadata_source
        self._vulnerability_source = vulnerability_source
        self._supply_chain_source = supply_chain_source
        self._cache = cache
        self._max_concurrent_packages = max_concurrent_packages
        self._package_slots = asyncio.Semaphore(max_concurrent_packages)
        self._flights: SingleFlight[str, _Loaded] = SingleFlight()

    async def scan(
        self, dependencies: tuple[DependencyCoordinate, ...] | list[DependencyCoordinate]
    ) -> ProjectScanReport:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(self.assess(coordinate)) for coordinate in dependencies]
        return ProjectScanReport(tuple(task.result() for task in tasks))

    async def assess(self, coordinate: DependencyCoordinate) -> DependencyScanResult:
        key = coordinate.cache_key
        cached = await self._cache.get(key)
        if cached is not None:
            return DependencyScanResult(coordinate, cached, (), CacheStatus.HIT)
        loaded, shared = await self._flights.run(key, lambda: self._load(coordinate))
        if loaded.from_cache:
            status = CacheStatus.HIT
        elif shared:
            status = CacheStatus.COALESCED
        else:
            status = CacheStatus.MISS
        return DependencyScanResult(coordinate, loaded.assessment, loaded.failures, status)

    async def _load(self, coordinate: DependencyCoordinate) -> _Loaded:
        key = coordinate.cache_key
        cached = await self._cache.get(key)
        if cached is not None:
            return _Loaded(cached, (), True)
        async with self._package_slots:
            loaded = await self._query_sources(coordinate)
        if loaded.assessment is not None and loaded.assessment.complete and not loaded.failures:
            await self._cache.put(key, loaded.assessment)
        return loaded

    async def _query_sources(self, coordinate: DependencyCoordinate) -> _Loaded:
        async with asyncio.TaskGroup() as group:
            metadata_task = group.create_task(
                self._guard(
                    self._metadata_source.service_name,
                    self._metadata_source.fetch_metadata(coordinate),
                )
            )
            vulnerability_task = group.create_task(
                self._guard(
                    self._vulnerability_source.service_name,
                    self._vulnerability_source.fetch_vulnerabilities(coordinate),
                )
            )
            supply_chain_task = group.create_task(
                self._guard(
                    self._supply_chain_source.service_name,
                    self._supply_chain_source.fetch_supply_chain(coordinate),
                )
            )
        metadata = metadata_task.result()
        vulnerabilities = vulnerability_task.result()
        supply_chain = supply_chain_task.result()

        failures = tuple(
            answer
            for answer in (metadata, vulnerabilities, supply_chain)
            if isinstance(answer, SourceFailure)
        )
        if len(failures) == 3:
            return _Loaded(None, failures, False)
        assessment = PackageAssessment(
            coordinate=coordinate,
            metadata=metadata if isinstance(metadata, PackageMetadata) else None,
            vulnerabilities=vulnerabilities if isinstance(vulnerabilities, tuple) else None,
            supply_chain=supply_chain if isinstance(supply_chain, SupplyChainInformation) else None,
        )
        return _Loaded(assessment, failures, False)

    @staticmethod
    async def _guard[T: PackageMetadata | tuple[Vulnerability, ...] | SupplyChainInformation](
        service: ServiceName, call: Coroutine[Any, Any, T]
    ) -> T | SourceFailure:
        try:
            return await call
        except SourceRequestError as error:
            return error.failure
        except Exception:
            return SourceFailure(
                service, FailureKind.UNEXPECTED, False, "unexpected error while querying source"
            )
