"""Circuit breakers, retries, the refresh scheduler and cache-hit latency."""

from __future__ import annotations

import asyncio
import time
from typing import List

import pytest

from app.services import scheduler as scheduler_module
from app.services import tide_service
from app.services.errors import UpstreamUnavailable
from app.services.resilience import CircuitBreaker, CircuitOpen


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _noop_sleep(delays: List[float]):
    async def sleep(delay: float) -> None:
        delays.append(delay)

    return sleep


def test_breaker_opens_and_fails_fast() -> None:
    clock = FakeClock()
    calls = {"n": 0}

    async def boom():
        calls["n"] += 1
        raise UpstreamUnavailable("down")

    breaker = CircuitBreaker(
        "test-open", failure_threshold=2, retries=0, clock=clock, sleep=_noop_sleep([])
    )

    async def scenario() -> None:
        for _ in range(2):
            with pytest.raises(UpstreamUnavailable):
                await breaker.call(boom)
        assert breaker.state == "open"
        assert calls["n"] == 2
        # Fail fast: no additional upstream attempt.
        with pytest.raises(CircuitOpen):
            await breaker.call(boom)
        assert calls["n"] == 2
        stats = breaker.stats()
        assert stats["opens"] == 1
        assert stats["failures"] == 2
        assert stats["retry_in_s"] > 0

    asyncio.run(scenario())


def test_breaker_half_open_then_closes_on_success() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(
        "test-half",
        failure_threshold=1,
        recovery_timeout_s=30,
        retries=0,
        clock=clock,
        sleep=_noop_sleep([]),
    )

    async def boom():
        raise UpstreamUnavailable("down")

    async def fine():
        return "ok"

    async def scenario() -> None:
        with pytest.raises(UpstreamUnavailable):
            await breaker.call(boom)
        assert breaker.state == "open"
        assert breaker.allow_request() is False

        clock.advance(29)
        assert breaker.allow_request() is False
        clock.advance(2)
        assert breaker.state == "half-open"
        assert await breaker.call(fine) == "ok"
        assert breaker.state == "closed"
        assert breaker.stats()["consecutive_failures"] == 0

    asyncio.run(scenario())


def test_breaker_half_open_failure_reopens() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(
        "test-reopen",
        failure_threshold=1,
        recovery_timeout_s=5,
        retries=0,
        clock=clock,
        sleep=_noop_sleep([]),
    )

    async def boom():
        raise UpstreamUnavailable("still down")

    async def scenario() -> None:
        with pytest.raises(UpstreamUnavailable):
            await breaker.call(boom)
        clock.advance(6)
        with pytest.raises(UpstreamUnavailable):
            await breaker.call(boom)
        assert breaker.state == "open"
        assert breaker.stats()["opens"] == 2

    asyncio.run(scenario())


def test_breaker_retries_transient_errors_then_succeeds() -> None:
    clock = FakeClock()
    delays: List[float] = []
    attempts = {"n": 0}

    async def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise UpstreamUnavailable("rate limited")
        return "recovered"

    breaker = CircuitBreaker(
        "test-retry",
        failure_threshold=10,
        retries=2,
        backoff_s=0.1,
        jitter=0,
        clock=clock,
        sleep=_noop_sleep(delays),
    )

    async def scenario() -> None:
        assert await breaker.call(flaky) == "recovered"
        assert attempts["n"] == 3
        assert delays == [0.1, 0.2]
        assert breaker.state == "closed"

    asyncio.run(scenario())


def test_breaker_does_not_retry_programming_errors() -> None:
    attempts = {"n": 0}

    async def buggy():
        attempts["n"] += 1
        raise ValueError("parser bug")

    breaker = CircuitBreaker("test-bug", retries=3, sleep=_noop_sleep([]))

    async def scenario() -> None:
        with pytest.raises(ValueError):
            await breaker.call(buggy)
        assert attempts["n"] == 1
        assert breaker.state == "closed"

    asyncio.run(scenario())


def test_breaker_reset_clears_state() -> None:
    async def boom():
        raise UpstreamUnavailable("down")

    breaker = CircuitBreaker("test-reset", failure_threshold=1, retries=0, sleep=_noop_sleep([]))

    async def scenario() -> None:
        with pytest.raises(UpstreamUnavailable):
            await breaker.call(boom)
        assert breaker.state == "open"
        breaker.reset()
        assert breaker.state == "closed"
        assert breaker.stats()["retry_in_s"] == 0.0

    asyncio.run(scenario())


def test_cache_hit_is_sub_second_under_concurrent_load() -> None:
    tide_service.prime_cache(
        {
            "water_level_m": 1.31,
            "predicted_level_m": 1.35,
            "station": "Cochin Port",
            "source": "noaa-coops",
            "observed_at": "2026-06-01T03:00Z",
        }
    )

    async def load() -> float:
        started = time.perf_counter()
        readings = await asyncio.gather(*[tide_service.current_reading() for _ in range(120)])
        elapsed = time.perf_counter() - started
        assert all(item["water_level_m"] == 1.31 for item in readings)
        return elapsed

    elapsed = asyncio.run(load())
    assert elapsed < 1.0, f"120 concurrent cache hits took {elapsed:.3f}s"


def test_expired_cache_still_serves_last_good_reading(monkeypatch) -> None:
    import httpx

    class _Exploding:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "AsyncClient", _Exploding)
    tide_service.prime_cache(
        {
            "water_level_m": 1.27,
            "predicted_level_m": 1.3,
            "station": "Cochin Port",
            "source": "noaa-coops",
            "observed_at": "2026-06-01T03:00Z",
        }
    )
    tide_service._CACHE_AT = time.monotonic() - 10_000

    reading = asyncio.run(tide_service.current_reading())
    assert reading["water_level_m"] == 1.27
    assert reading["degraded"] is True


# --------------------------------------------------------------------------- #
# scheduler
# --------------------------------------------------------------------------- #


def test_scheduler_records_job_outcomes_without_dying() -> None:
    async def ok() -> str:
        return "ok"

    async def degraded() -> str:
        raise UpstreamUnavailable("rate limited")

    async def broken() -> str:
        raise RuntimeError("bug")

    scheduler = scheduler_module.RefreshScheduler(
        [("ok", ok), ("degraded", degraded), ("broken", broken)], interval_s=3600
    )

    record = asyncio.run(scheduler.refresh_once())
    assert record["jobs"]["ok"]["status"] == "ok"
    assert record["jobs"]["degraded"]["status"] == "degraded"
    assert record["jobs"]["broken"]["status"] == "error"
    assert record["errors"] == 2
    status = scheduler.status()
    assert status["runs"] == 1
    assert status["failures"] == 2
    assert status["last_run_at"]


def test_scheduler_history_is_bounded_over_many_cycles() -> None:
    async def ok() -> None:
        return None

    scheduler = scheduler_module.RefreshScheduler([("ok", ok)], interval_s=3600, max_history=10)

    async def cycles() -> None:
        for _ in range(300):
            await scheduler.refresh_once()

    asyncio.run(cycles())
    status = scheduler.status()
    assert status["history_depth"] == 10
    assert status["runs"] == 300
    assert status["history_limit"] == 10


def test_scheduler_start_stop_is_clean() -> None:
    ticks = {"n": 0}

    async def job() -> None:
        ticks["n"] += 1

    scheduler = scheduler_module.RefreshScheduler([("tick", job)], interval_s=0.01)

    async def scenario() -> None:
        assert scheduler.start() is True
        assert scheduler.start() is False  # already running
        await asyncio.sleep(0.08)
        assert scheduler.running() is True
        await scheduler.stop()
        assert scheduler.running() is False
        assert ticks["n"] >= 1

    asyncio.run(scenario())


def test_scheduler_does_not_leak_memory_across_polling_cycles() -> None:
    import tracemalloc

    async def ok() -> None:
        return None

    scheduler = scheduler_module.RefreshScheduler([("ok", ok)], interval_s=3600, max_history=8)

    async def cycles(count: int) -> None:
        for _ in range(count):
            await scheduler.refresh_once()

    asyncio.run(cycles(20))
    tracemalloc.start()
    baseline, _ = tracemalloc.get_traced_memory()
    asyncio.run(cycles(400))
    current, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    growth = current - baseline
    assert growth < 512_000, f"scheduler grew {growth} bytes over 400 cycles"
    assert len(scheduler._history) == 8  # noqa: SLF001 - bounded history is the contract
