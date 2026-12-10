"""Live tide ingestion: INCOIS first, NOAA COOPS fallback, TTL cache last.

Every network attempt runs through its own circuit breaker, so a rate-limited
or offline authority costs one fail-fast rejection instead of another slow
timeout.  The last good reading is held in memory and served with
``degraded: true`` so the chart never goes blank.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import threading
import time
from typing import Any, Dict, List, Optional

import httpx

from app import config
from app.services import live_clients, scenario
from app.services.errors import UpstreamUnavailable
from app.services.resilience import breaker

NOAA_SOURCE = "noaa-coops"

_BASELINE: Dict[str, Any] = {
    "water_level_m": 1.18,
    "predicted_level_m": 1.22,
    "station": "Cochin Port",
    "source": "seeded-baseline",
    "observed_at": "2026-06-01T00:00:00Z",
}

_CACHE: Dict[str, Any] = dict(_BASELINE)
_CACHE_AT: Optional[float] = None
_LOCK = threading.Lock()

_TIDE_BREAKER = breaker(
    "tide",
    failure_threshold=config.BREAKER_FAILURE_THRESHOLD,
    recovery_timeout_s=config.BREAKER_RECOVERY_TIMEOUT_S,
    retries=config.UPSTREAM_RETRIES,
    backoff_s=config.UPSTREAM_BACKOFF_S,
)
_INCOIS_BREAKER = breaker(
    "incois",
    failure_threshold=config.BREAKER_FAILURE_THRESHOLD,
    recovery_timeout_s=config.BREAKER_RECOVERY_TIMEOUT_S,
    retries=config.UPSTREAM_RETRIES,
    backoff_s=config.UPSTREAM_BACKOFF_S,
)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _mark_cached() -> None:
    global _CACHE_AT
    _CACHE_AT = time.monotonic()


def prime_cache(reading: Dict[str, Any]) -> None:
    with _LOCK:
        _CACHE.update({k: v for k, v in reading.items() if k in _BASELINE or k == "source"})
        _mark_cached()


def reset_cache() -> None:
    """Restore the seeded baseline after a QA scenario is cleared."""
    with _LOCK:
        _CACHE.update(_BASELINE)
        _mark_cached()


def cache_age_s() -> Optional[float]:
    return None if _CACHE_AT is None else max(0.0, time.monotonic() - _CACHE_AT)


def cache_fresh() -> bool:
    age = cache_age_s()
    return age is not None and age < config.CACHE_TTL_S


def cache_status() -> Dict[str, Any]:
    age = cache_age_s()
    return {
        "fresh": cache_fresh(),
        "age_s": None if age is None else round(age, 1),
        "ttl_s": config.CACHE_TTL_S,
        "source": _CACHE.get("source"),
    }


def cached_reading() -> Dict[str, Any]:
    override = scenario.tide_override()
    if override is not None:
        return {
            **override,
            "observed_at": scenario.applied_at() or _now(),
            "degraded": True,
        }
    return {**_CACHE, "degraded": True}


async def current_reading() -> Dict[str, Any]:
    """Cache-first read: sub-millisecond on a hit, breaker-guarded on a miss."""
    if scenario.tide_override() is None and cache_fresh():
        return cached_reading()
    try:
        return await fetch_live_water_level()
    except UpstreamUnavailable:
        # Hold the last good reading for one TTL so an outage costs one probe,
        # not one slow timeout per browser refresh.
        with _LOCK:
            _mark_cached()
        return cached_reading()


async def _fetch_noaa(station: str) -> Dict[str, Any]:
    params = {
        "station": "INCOCH",
        "product": "water_level",
        "datum": "MLLW",
        "units": "metric",
        "time_zone": "gmt",
        "format": "json",
        "range": "6",
    }
    try:
        async with httpx.AsyncClient(timeout=config.UPSTREAM_TIMEOUT_S) as client:
            response = await client.get(config.TIDE_ENDPOINT, params=params)
            response.raise_for_status()
            payload = response.json()
        rows = payload.get("data") or []
        if not rows:
            raise UpstreamUnavailable("tide feed returned no observations")
        level = float(rows[-1]["v"])
        predicted = float(rows[-1].get("s", level))
        stamp = str(rows[-1].get("t", ""))
        observed_at = stamp.replace(" ", "T") + "Z" if "T" not in stamp else stamp
        return {
            "water_level_m": round(level, 3),
            "predicted_level_m": round(predicted, 3),
            "station": station,
            "observed_at": observed_at or _now(),
            "source": NOAA_SOURCE,
            "degraded": False,
        }
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise UpstreamUnavailable(f"tide upstream failed: {exc}") from exc


async def fetch_live_water_level(station: str = "Cochin Port") -> Dict[str, Any]:
    if scenario.upstream_mode() == "timeout":
        await asyncio.sleep(config.SIM_UPSTREAM_DELAY_S)
        raise UpstreamUnavailable("simulated upstream timeout")

    override = scenario.tide_override()
    if override is not None:
        # Stable while the scenario is active, so identical queries return
        # byte-identical briefs (WhatsApp dispatch de-dupes on this too).
        reading = {
            **override,
            "observed_at": scenario.applied_at() or _now(),
            "degraded": False,
        }
        prime_cache(reading)
        return reading

    errors: List[str] = []
    sources = []
    if config.INCOIS_ENDPOINT:
        sources.append(("incois", _INCOIS_BREAKER, live_clients.fetch_incois_tide))
    sources.append((NOAA_SOURCE, _TIDE_BREAKER, lambda: _fetch_noaa(station)))

    for name, guard, fetch in sources:
        try:
            reading = await guard.call(fetch)
        except UpstreamUnavailable as exc:
            errors.append(f"{name}: {exc}")
            continue
        reading.setdefault("predicted_level_m", reading.get("water_level_m", 0.0))
        reading["degraded"] = False
        prime_cache(reading)
        return reading

    raise UpstreamUnavailable("tide unavailable (" + "; ".join(errors) + ")")


async def fetch_tide_history(hours: int = 24, station: str = "Cochin Port") -> List[Dict[str, Any]]:
    hours = max(1, min(int(hours), 168))
    if scenario.upstream_mode() == "timeout":
        await asyncio.sleep(config.SIM_UPSTREAM_DELAY_S)
        raise UpstreamUnavailable("simulated upstream timeout")

    override = scenario.tide_override()
    if override is not None:
        peak = float(override["water_level_m"])
        base = round(peak - 0.35, 3)
        start = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        return [
            {
                "timestamp": (start - dt.timedelta(hours=hours - i)).isoformat().replace("+00:00", "Z"),
                "water_level_m": round(base + (peak - base) * (i / max(1, hours - 1)), 3),
                "station": station,
            }
            for i in range(hours)
        ]

    try:
        async with httpx.AsyncClient(timeout=config.UPSTREAM_TIMEOUT_S) as client:
            response = await client.get(
                config.TIDE_ENDPOINT,
                params={"station": "INCOCH", "product": "water_level", "units": "metric",
                        "time_zone": "gmt", "format": "json", "range": str(max(1, hours // 6))},
            )
            response.raise_for_status()
            rows = (response.json().get("data") or [])[-hours:]
        return [
            {
                "timestamp": str(row.get("t", "")).replace(" ", "T") + "Z",
                "water_level_m": round(float(row["v"]), 3),
                "station": station,
            }
            for row in rows
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise UpstreamUnavailable(f"tide history upstream failed: {exc}") from exc
