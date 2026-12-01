from __future__ import annotations

import asyncio

import pytest

from dependency_intelligence.singleflight import SingleFlight


class Probe:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.runs = 0
        self.cancelled = 0

    async def work(self) -> int:
        self.runs += 1
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return 7


@pytest.mark.orchestration
async def test_last_waiter_cancellation_is_awaited_before_returning() -> None:
    flights: SingleFlight[str, int] = SingleFlight()
    probe = Probe()
    waiter = asyncio.create_task(flights.run("k", probe.work))
    await probe.started.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert probe.cancelled == 1


@pytest.mark.orchestration
async def test_remaining_waiter_keeps_load_alive_and_shares_result() -> None:
    flights: SingleFlight[str, int] = SingleFlight()
    probe = Probe()
    first = asyncio.create_task(flights.run("k", probe.work))
    await probe.started.wait()
    second = asyncio.create_task(flights.run("k", probe.work))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert probe.cancelled == 0
    probe.release.set()
    assert await second == (7, True)
    assert probe.runs == 1


@pytest.mark.orchestration
async def test_new_flight_starts_after_previous_one_finishes() -> None:
    flights: SingleFlight[str, int] = SingleFlight()
    probe = Probe()
    probe.release.set()
    assert await flights.run("k", probe.work) == (7, False)
    assert await flights.run("k", probe.work) == (7, False)
    assert probe.runs == 2
