from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from dependency_intelligence.cache import AsyncTTLCache
from dependency_intelligence.domain import (
    CacheStatus,
    DependencyCoordinate,
    FailureKind,
    PackageAssessment,
    PackageMetadata,
    ScanStatus,
    ServiceName,
    SupplyChainInformation,
)
from dependency_intelligence.ports import AssessmentCache
from dependency_intelligence.service import DependencyScanner

from .fakes import (
    FakeClock,
    FakeMetadataSource,
    FakeSupplyChainSource,
    FakeVulnerabilitySource,
    MemoryCache,
    StartGate,
    source_failure,
)

DEMO = DependencyCoordinate("demo", "1.0")


def make_scanner(
    metadata: FakeMetadataSource | None = None,
    vulnerabilities: FakeVulnerabilitySource | None = None,
    supply_chain: FakeSupplyChainSource | None = None,
    *,
    cache: AssessmentCache | None = None,
    limit: int = 8,
) -> DependencyScanner:
    return DependencyScanner(
        metadata_source=metadata or FakeMetadataSource(),
        vulnerability_source=vulnerabilities or FakeVulnerabilitySource(),
        supply_chain_source=supply_chain or FakeSupplyChainSource(),
        cache=cache or MemoryCache(),
        max_concurrent_packages=limit,
    )


def test_non_positive_package_limit_is_rejected() -> None:
    with pytest.raises(ValueError):
        make_scanner(limit=0)


@pytest.mark.orchestration
async def test_all_sources_failing_yields_no_assessment_and_failed_report() -> None:
    scanner = make_scanner(
        FakeMetadataSource(failure=source_failure(ServiceName.PYPI, FailureKind.NOT_FOUND)),
        FakeVulnerabilitySource(failure=source_failure(ServiceName.OSV)),
        FakeSupplyChainSource(failure=source_failure(ServiceName.DEPS_DEV)),
    )
    report = await scanner.scan([DEMO])
    result = report.results[0]
    assert result.assessment is None
    assert {failure.service for failure in result.failures} == set(ServiceName)
    assert report.status is ScanStatus.FAILED


@pytest.mark.orchestration
async def test_successful_empty_osv_answer_is_useful_when_others_fail() -> None:
    scanner = make_scanner(
        FakeMetadataSource(failure=source_failure(ServiceName.PYPI)),
        FakeVulnerabilitySource(),
        FakeSupplyChainSource(failure=source_failure(ServiceName.DEPS_DEV)),
    )
    report = await scanner.scan([DEMO])
    assessment = report.results[0].assessment
    assert assessment is not None
    assert assessment.vulnerabilities == ()
    assert assessment.metadata is None
    assert assessment.supply_chain is None
    assert report.status is ScanStatus.PARTIAL


@pytest.mark.orchestration
async def test_partial_result_keeps_other_fields_and_one_failure() -> None:
    scanner = make_scanner(
        vulnerabilities=FakeVulnerabilitySource(
            failure=source_failure(ServiceName.OSV, FailureKind.UNAVAILABLE)
        )
    )
    result = await scanner.assess(DEMO)
    assert result.assessment is not None
    assert result.assessment.metadata == PackageMetadata("2.0.0", ">=3.10")
    assert isinstance(result.assessment.supply_chain, SupplyChainInformation)
    assert result.assessment.vulnerabilities is None
    assert [failure.service for failure in result.failures] == [ServiceName.OSV]
    assert result.failures[0].retryable


class LeakySource(FakeVulnerabilitySource):
    async def fetch_vulnerabilities(self, coordinate: DependencyCoordinate) -> tuple[()]:
        raise RuntimeError("secret-token-123")


@pytest.mark.orchestration
async def test_unexpected_exception_becomes_safe_attributed_failure() -> None:
    scanner = make_scanner(vulnerabilities=LeakySource())
    result = await scanner.assess(DEMO)
    failure = result.failures[0]
    assert failure.service is ServiceName.OSV
    assert failure.kind is FailureKind.UNEXPECTED
    assert not failure.retryable
    assert "secret" not in failure.detail
    assert result.assessment is not None
    assert result.assessment.vulnerabilities is None


@dataclass
class DelayedMetadata(FakeMetadataSource):
    delays: dict[str, float] | None = None

    async def fetch_metadata(self, coordinate: DependencyCoordinate) -> PackageMetadata:
        await asyncio.sleep((self.delays or {}).get(coordinate.name, 0))
        return await super().fetch_metadata(coordinate)


@pytest.mark.orchestration
async def test_order_follows_request_not_completion() -> None:
    metadata = DelayedMetadata(delays={"a": 0.03, "b": 0.02, "c": 0.0})
    scanner = make_scanner(metadata=metadata)
    names = ["a", "b", "c"]
    report = await scanner.scan([DependencyCoordinate(name, "1.0") for name in names])
    assert [item.coordinate.name for item in report.results] == names


@pytest.mark.orchestration
async def test_package_limit_is_shared_by_overlapping_scans() -> None:
    gate = StartGate(1)
    metadata = FakeMetadataSource(gate=gate)
    scanner = make_scanner(metadata=metadata, limit=2)
    first = asyncio.create_task(
        scanner.scan([DependencyCoordinate("a", "1.0"), DependencyCoordinate("b", "1.0")])
    )
    second = asyncio.create_task(
        scanner.scan([DependencyCoordinate("c", "1.0"), DependencyCoordinate("d", "1.0")])
    )
    await asyncio.wait_for(gate.all_started.wait(), timeout=1)
    for _ in range(10):
        await asyncio.sleep(0)
    assert metadata.calls == 2
    gate.release.set()
    await asyncio.gather(first, second)
    assert metadata.calls == 4


@pytest.mark.orchestration
async def test_coalescing_does_not_depend_on_package_limit() -> None:
    gate = StartGate(1)
    metadata = FakeMetadataSource(gate=gate)
    scanner = make_scanner(metadata=metadata, limit=1)
    callers = [asyncio.create_task(scanner.assess(DEMO)) for _ in range(3)]
    await asyncio.wait_for(gate.all_started.wait(), timeout=1)
    await asyncio.sleep(0)
    gate.release.set()
    results = await asyncio.gather(*callers)
    assert metadata.calls == 1
    assert sorted(result.cache_status.value for result in results) == [
        "coalesced",
        "coalesced",
        "miss",
    ]


@pytest.mark.orchestration
async def test_one_waiter_leaving_does_not_cancel_shared_load() -> None:
    gate = StartGate(3)
    scanner = make_scanner(
        FakeMetadataSource(gate=gate),
        FakeVulnerabilitySource(gate=gate),
        FakeSupplyChainSource(gate=gate),
    )
    leaver = asyncio.create_task(scanner.assess(DEMO))
    stayer = asyncio.create_task(scanner.assess(DEMO))
    await asyncio.wait_for(gate.all_started.wait(), timeout=1)
    await asyncio.sleep(0)
    leaver.cancel()
    with pytest.raises(asyncio.CancelledError):
        await leaver
    await asyncio.sleep(0)
    assert gate.cancelled == 0
    gate.release.set()
    assert (await stayer).complete


@pytest.mark.orchestration
async def test_cancelled_scan_cancels_all_outstanding_sources() -> None:
    gate = StartGate(6)
    scanner = make_scanner(
        FakeMetadataSource(gate=gate),
        FakeVulnerabilitySource(gate=gate),
        FakeSupplyChainSource(gate=gate),
    )
    task = asyncio.create_task(
        scanner.scan([DependencyCoordinate("a", "1.0"), DependencyCoordinate("b", "1.0")])
    )
    await asyncio.wait_for(gate.all_started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gate.cancelled == 6


@pytest.mark.orchestration
async def test_expired_and_evicted_entries_reload() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, PackageAssessment](ttl_seconds=10, max_entries=1, clock=clock)
    metadata = FakeMetadataSource()
    scanner = make_scanner(metadata=metadata, cache=cache)
    other = DependencyCoordinate("other", "1.0")

    assert (await scanner.assess(DEMO)).cache_status is CacheStatus.MISS
    assert (await scanner.assess(DEMO)).cache_status is CacheStatus.HIT
    assert (await scanner.assess(other)).cache_status is CacheStatus.MISS
    assert (await scanner.assess(DEMO)).cache_status is CacheStatus.MISS
    clock.advance(10)
    assert (await scanner.assess(DEMO)).cache_status is CacheStatus.MISS
    assert metadata.calls == 4


class LateFillCache:
    """Misses once, then behaves as if another load stored the result meanwhile."""

    def __init__(self, value: PackageAssessment) -> None:
        self.value = value
        self.reads = 0

    async def get(self, key: str) -> PackageAssessment | None:
        self.reads += 1
        return None if self.reads == 1 else self.value

    async def put(self, key: str, value: PackageAssessment) -> None:
        raise AssertionError("a cached value must not be rewritten")


@pytest.mark.orchestration
async def test_cache_is_rechecked_before_loading_sources() -> None:
    complete = await make_scanner().assess(DEMO)
    assert complete.assessment is not None
    metadata = FakeMetadataSource()
    scanner = make_scanner(metadata=metadata, cache=LateFillCache(complete.assessment))
    result = await scanner.assess(DEMO)
    assert result.cache_status is CacheStatus.HIT
    assert metadata.calls == 0


@pytest.mark.orchestration
async def test_failed_scan_is_not_cached() -> None:
    cache = MemoryCache()
    scanner = make_scanner(
        FakeMetadataSource(failure=source_failure(ServiceName.PYPI)),
        FakeVulnerabilitySource(failure=source_failure(ServiceName.OSV)),
        FakeSupplyChainSource(failure=source_failure(ServiceName.DEPS_DEV)),
        cache=cache,
    )
    await scanner.assess(DEMO)
    assert cache.entries == {}
