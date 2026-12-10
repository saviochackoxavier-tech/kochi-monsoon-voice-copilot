"""Hourly background refresh of the tide, rainfall and waterlogging caches.

One task per process, cancelled cleanly on shutdown.  Job history is kept in a
bounded deque so an app that polls for months cannot grow memory, and a failing
job is recorded rather than allowed to kill the loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import time
from collections import deque
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

from app import config, database
from app.services import rainfall_service, tide_service, waterlogging_service
from app.services.errors import UpstreamUnavailable

Job = Tuple[str, Callable[[], Awaitable[Any]]]


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


async def _refresh_tide() -> Dict[str, Any]:
    return await tide_service.fetch_live_water_level()


async def _refresh_rainfall() -> Dict[str, Any]:
    return await rainfall_service.fetch_latest_rainfall(9.97, 76.29)


async def _refresh_waterlogging() -> Dict[str, Any]:
    with database.session_scope() as session:
        return waterlogging_service.build_matrix(session)


def default_jobs() -> List[Job]:
    return [
        ("waterlogging_matrix", _refresh_waterlogging),
        ("tide", _refresh_tide),
        ("rainfall", _refresh_rainfall),
    ]


class RefreshScheduler:
    def __init__(
        self,
        jobs: Optional[List[Job]] = None,
        *,
        interval_s: Optional[float] = None,
        max_history: int = 12,
    ) -> None:
        self.jobs: List[Job] = list(jobs) if jobs is not None else default_jobs()
        self.interval_s = max(
            0.01, float(interval_s if interval_s is not None else config.REFRESH_INTERVAL_S)
        )
        self._history: Deque[Dict[str, Any]] = deque(maxlen=max(1, max_history))
        self._task: Optional[asyncio.Task] = None
        self._stop: Optional[asyncio.Event] = None
        self.runs = 0
        self.failures = 0
        self.last_run_at: Optional[str] = None
        self.last_duration_ms = 0.0

    # ---------------------------------------------------------------- lifecycle

    def start(self) -> bool:
        """Start the loop if an event loop is running. Returns whether it started."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        if self._task is not None and not self._task.done():
            return False
        self._stop = asyncio.Event()
        self._task = loop.create_task(self._run(), name="kochi-refresh")
        return True

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None or task.done():
            return
        if self._stop is not None:
            self._stop.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _run(self) -> None:
        assert self._stop is not None
        while True:
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
                return
            except asyncio.TimeoutError:
                await self.refresh_once()

    # --------------------------------------------------------------------- work

    async def refresh_once(self) -> Dict[str, Any]:
        started = time.monotonic()
        job_results: Dict[str, Dict[str, Any]] = {}
        errors = 0

        for name, job in self.jobs:
            job_started = time.monotonic()
            try:
                await job()
            except UpstreamUnavailable as exc:
                errors += 1
                job_results[name] = {
                    "status": "degraded",
                    "error": str(exc)[:240],
                    "duration_ms": round((time.monotonic() - job_started) * 1000, 1),
                }
            except Exception as exc:  # noqa: BLE001 - a job must never kill the loop
                errors += 1
                job_results[name] = {
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}"[:240],
                    "duration_ms": round((time.monotonic() - job_started) * 1000, 1),
                }
            else:
                job_results[name] = {
                    "status": "ok",
                    "error": None,
                    "duration_ms": round((time.monotonic() - job_started) * 1000, 1),
                }

        record = {
            "started_at": _now_iso(),
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
            "jobs": job_results,
            "errors": errors,
        }
        self.runs += 1
        self.failures += errors
        self.last_run_at = record["started_at"]
        self.last_duration_ms = record["duration_ms"]
        self._history.append(record)
        return record

    def status(self) -> Dict[str, Any]:
        last = self._history[-1] if self._history else None
        return {
            "enabled": config.SCHEDULER_ENABLED,
            "running": self.running(),
            "interval_s": self.interval_s,
            "runs": self.runs,
            "failures": self.failures,
            "last_run_at": self.last_run_at,
            "last_duration_ms": self.last_duration_ms,
            "last": last,
            "history_depth": len(self._history),
            "history_limit": self._history.maxlen,
        }


scheduler = RefreshScheduler()
