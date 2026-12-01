from __future__ import annotations

import asyncio

import pytest

from dependency_intelligence.cache import AsyncTTLCache

from .fakes import FakeClock


@pytest.mark.cache
async def test_reads_do_not_extend_expiry() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, str](ttl_seconds=10, max_entries=5, clock=clock)
    await cache.put("a", "A")
    clock.advance(9)
    assert await cache.get("a") == "A"
    clock.advance(1)
    assert await cache.get("a") is None


@pytest.mark.cache
async def test_overwrite_resets_expiry_and_recency() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, str](ttl_seconds=10, max_entries=2, clock=clock)
    await cache.put("a", "A1")
    await cache.put("b", "B")
    clock.advance(6)
    await cache.put("a", "A2")
    await cache.put("c", "C")
    assert await cache.get("b") is None
    clock.advance(6)
    assert await cache.get("a") == "A2"
    assert await cache.size() == 2
    clock.advance(4)
    assert await cache.get("a") is None


@pytest.mark.cache
async def test_expired_entries_are_pruned_before_evicting_live_ones() -> None:
    clock = FakeClock()
    cache = AsyncTTLCache[str, str](ttl_seconds=10, max_entries=2, clock=clock)
    await cache.put("old", "O")
    clock.advance(5)
    await cache.put("live", "L")
    clock.advance(5)
    await cache.put("new", "N")
    assert await cache.get("live") == "L"
    assert await cache.get("new") == "N"
    assert await cache.size() == 2


@pytest.mark.cache
async def test_size_never_exceeds_capacity_under_concurrency() -> None:
    cache = AsyncTTLCache[int, int](ttl_seconds=60, max_entries=10)
    await asyncio.gather(*(cache.put(index, index) for index in range(100)))
    assert await cache.size() == 10


@pytest.mark.cache
def test_invalid_bounds_are_rejected() -> None:
    with pytest.raises(ValueError):
        AsyncTTLCache[str, str](ttl_seconds=0, max_entries=1)
    with pytest.raises(ValueError):
        AsyncTTLCache[str, str](ttl_seconds=1, max_entries=0)
