"""Circuit breakers, bounded retries and upstream health bookkeeping.

Every external authority (IMD, INCOIS, NOAA, municipal drainage) is guarded by
its own breaker.  A breaker trips after a run of transient failures and then
fails fast for a cooldown window instead of queueing more slow requests into a
service that is already rate-limiting or down.  After the cooldown a single
probe is allowed through; a success closes the circuit, a failure re-opens it.

State is guarded by a plain ``threading.Lock`` (never held across an ``await``)
so the breakers work under uvicorn workers, background schedulers and tests
that each drive a fresh event loop.
"""

from __future__ import annotations

import asyncio
import random
import threading
import time
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

import httpx

from app.services.errors import UpstreamUnavailable

T = TypeVar("T")

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half-open"

#: Errors worth another attempt / worth tripping the breaker.
TRANSIENT_ERRORS: tuple = (
    UpstreamUnavailable,
    httpx.HTTPError,
    TimeoutError,
    OSError,
)


class CircuitOpen(UpstreamUnavailable):
    """The breaker is open, so the request was rejected without an upstream call."""


class CircuitBreaker:
    """A retrying, fail-fast guard around one upstream authority."""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 4,
        recovery_timeout_s: float = 60.0,
        half_open_max_calls: int = 1,
        retries: int = 2,
        backoff_s: float = 0.2,
        max_backoff_s: float = 2.0,
        jitter: float = 0.2,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout_s = max(0.0, float(recovery_timeout_s))
        self.half_open_max_calls = max(1, int(half_open_max_calls))
        self.retries = max(0, int(retries))
        self.backoff_s = max(0.0, float(backoff_s))
        self.max_backoff_s = max(self.backoff_s, float(max_backoff_s))
        self.jitter = max(0.0, float(jitter))

        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()

        self._state = CLOSED
        self._consecutive_failures = 0
        self._half_open_calls = 0
        self._opened_at: Optional[float] = None

        self._requests = 0
        self._successes = 0
        self._failures = 0
        self._opens = 0
        self._last_error: Optional[str] = None
        self._last_error_at: Optional[str] = None

    # ------------------------------------------------------------------ state

    @property
    def state(self) -> str:
        with self._lock:
            self._promote_half_open()
            return self._state

    def _promote_half_open(self) -> None:
        """Move OPEN -> HALF_OPEN once the cooldown has elapsed. Caller holds lock."""
        if self._state != OPEN or self._opened_at is None:
            return
        if self._clock() - self._opened_at >= self.recovery_timeout_s:
            self._state = HALF_OPEN
            self._half_open_calls = 0

    def _retry_in_s(self) -> float:
        if self._state != OPEN or self._opened_at is None:
            return 0.0
        return max(0.0, self.recovery_timeout_s - (self._clock() - self._opened_at))

    def allow_request(self) -> bool:
        """Reserve a slot for one attempt; False means fail fast."""
        with self._lock:
            self._promote_half_open()
            if self._state == OPEN:
                return False
            if self._state == HALF_OPEN:
                if self._half_open_calls >= self.half_open_max_calls:
                    return False
                self._half_open_calls += 1
            return True

    def _record_success(self) -> None:
        with self._lock:
            self._state = CLOSED
            self._consecutive_failures = 0
            self._half_open_calls = 0
            self._opened_at = None
            self._successes += 1

    def _record_failure(self, exc: BaseException) -> None:
        with self._lock:
            self._failures += 1
            self._consecutive_failures += 1
            self._last_error = f"{type(exc).__name__}: {exc}"[:240]
            self._last_error_at = (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            )
            if self._state == HALF_OPEN or self._consecutive_failures >= self.failure_threshold:
                if self._state != OPEN:
                    self._opens += 1
                self._state = OPEN
                self._opened_at = self._clock()
                self._half_open_calls = 0

    def reset(self) -> None:
        with self._lock:
            self._state = CLOSED
            self._consecutive_failures = 0
            self._half_open_calls = 0
            self._opened_at = None

    # ------------------------------------------------------------------- call

    async def call(
        self,
        func: Callable[[], Awaitable[T]],
        *,
        retries: Optional[int] = None,
    ) -> T:
        """Run ``func`` with bounded retries and breaker accounting."""
        attempts_allowed = (self.retries if retries is None else max(0, int(retries))) + 1
        attempt = 0
        while attempt < attempts_allowed:
            if not self.allow_request():
                raise CircuitOpen(
                    f"{self.name} circuit open; retry in {self._retry_in_s():.1f}s"
                )
            attempt += 1
            with self._lock:
                self._requests += 1
            try:
                result = await func()
            except TRANSIENT_ERRORS as exc:
                self._record_failure(exc)
                if attempt >= attempts_allowed:
                    raise
                delay = min(self.max_backoff_s, self.backoff_s * (2 ** (attempt - 1)))
                if self.jitter:
                    delay *= 1.0 + random.random() * self.jitter
                await self._sleep(delay)
                continue
            except Exception:
                # A bug in our parser is not an upstream fault: surface it, do not
                # retry, and do not trip the breaker.
                raise
            self._record_success()
            return result

        raise UpstreamUnavailable(f"{self.name} exhausted retries")  # pragma: no cover

    # ------------------------------------------------------------------ stats

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            self._promote_half_open()
            return {
                "name": self.name,
                "state": self._state,
                "consecutive_failures": self._consecutive_failures,
                "failure_threshold": self.failure_threshold,
                "recovery_timeout_s": self.recovery_timeout_s,
                "retry_in_s": round(self._retry_in_s(), 1),
                "requests": self._requests,
                "successes": self._successes,
                "failures": self._failures,
                "opens": self._opens,
                "last_error": self._last_error,
                "last_error_at": self._last_error_at,
            }


_REGISTRY: Dict[str, CircuitBreaker] = {}
_REGISTRY_LOCK = threading.Lock()


def breaker(name: str, **kwargs: Any) -> CircuitBreaker:
    """Return the process-wide breaker for ``name``, creating it on first use."""
    with _REGISTRY_LOCK:
        existing = _REGISTRY.get(name)
        if existing is not None:
            return existing
        created = CircuitBreaker(name, **kwargs)
        _REGISTRY[name] = created
        return created


def reset_breakers() -> None:
    """Close every breaker (tests and QA scenario resets)."""
    with _REGISTRY_LOCK:
        values = list(_REGISTRY.values())
    for item in values:
        item.reset()


def breaker_stats() -> Dict[str, Dict[str, Any]]:
    with _REGISTRY_LOCK:
        values = dict(_REGISTRY)
    return {name: item.stats() for name, item in sorted(values.items())}
