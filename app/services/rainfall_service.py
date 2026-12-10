"""Rainfall ingestion: IMD gateway first, Open-Meteo fallback, TTL cache last."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Dict, Optional

import httpx

from app import config
from app.services import live_clients, scenario
from app.services.errors import UpstreamUnavailable
from app.services.resilience import breaker

IMD_SOURCE = "imd-cityforecast"
OPEN_METEO_SOURCE = "open-meteo"

_BASELINE: Dict[str, Any] = {
    "rainfall_24h_mm": 42.0,
    "intensity_mm_per_hr": 6.5,
    "station": "Ernakulam",
    "source": "seeded-baseline",
}

_CACHE: Dict[str, Any] = dict(_BASELINE)
_CACHE_AT: Optional[float] = None
_LOCK = threading.Lock()

_RAIN_BREAKER = breaker(
    "rainfall",
    failure_threshold=config.BREAKER_FAILURE_THRESHOLD,
    recovery_timeout_s=config.BREAKER_RECOVERY_TIMEOUT_S,
    retries=config.UPSTREAM_RETRIES,
    backoff_s=config.UPSTREAM_BACKOFF_S,
)
_IMD_BREAKER = breaker(
    "imd",
    failure_threshold=config.BREAKER_FAILURE_THRESHOLD,
    recovery_timeout_s=config.BREAKER_RECOVERY_TIMEOUT_S,
    retries=config.UPSTREAM_RETRIES,
    backoff_s=config.UPSTREAM_BACKOFF_S,
)


def _mark_cached() -> None:
    global _CACHE_AT
    _CACHE_AT = time.monotonic()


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
    override = scenario.rainfall_override()
    if override is not None:
        return {**override, "degraded": True}
    return {**_CACHE, "degraded": True}


async def current_reading(lat: float = 9.97, lon: float = 76.29) -> Dict[str, Any]:
    if scenario.rainfall_override() is None and cache_fresh():
        return cached_reading()
    try:
        return await fetch_latest_rainfall(lat, lon)
    except UpstreamUnavailable:
        with _LOCK:
            _mark_cached()
        return cached_reading()


async def _fetch_open_meteo(lat: float, lon: float) -> Dict[str, Any]:
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": "precipitation",
        "past_days": 1,
        "forecast_days": 1,
        "timezone": "Asia/Kolkata",
    }
    try:
        async with httpx.AsyncClient(timeout=config.UPSTREAM_TIMEOUT_S) as client:
            response = await client.get(config.RAINFALL_ENDPOINT, params=params)
            response.raise_for_status()
            payload = response.json()
        hourly = payload.get("hourly") or {}
        values = [float(v) for v in (hourly.get("precipitation") or []) if v is not None]
        if not values:
            raise UpstreamUnavailable("rainfall feed returned no samples")
        return {
            "rainfall_24h_mm": round(sum(values), 2),
            "intensity_mm_per_hr": round(max(values), 2),
            "station": "Ernakulam",
            "source": OPEN_METEO_SOURCE,
            "degraded": False,
        }
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise UpstreamUnavailable(f"rainfall upstream failed: {exc}") from exc


async def fetch_latest_rainfall(lat: float, lon: float) -> Dict[str, Any]:
    if scenario.upstream_mode() == "timeout":
        await asyncio.sleep(config.SIM_UPSTREAM_DELAY_S)
        raise UpstreamUnavailable("simulated upstream timeout")

    override = scenario.rainfall_override()
    if override is not None:
        reading = {**override, "degraded": False}
        with _LOCK:
            _CACHE.update(override)
            _mark_cached()
        return reading

    errors = []
    sources = []
    if config.IMD_TOKEN:
        sources.append((IMD_SOURCE, _IMD_BREAKER, live_clients.fetch_imd_rainfall))
    sources.append((OPEN_METEO_SOURCE, _RAIN_BREAKER, lambda: _fetch_open_meteo(lat, lon)))

    for name, guard, fetch in sources:
        try:
            reading = await guard.call(fetch)
        except UpstreamUnavailable as exc:
            errors.append(f"{name}: {exc}")
            continue
        reading["degraded"] = False
        with _LOCK:
            _CACHE.update(
                {key: reading[key] for key in _BASELINE if key in reading}
            )
            _mark_cached()
        return reading

    raise UpstreamUnavailable("rainfall unavailable (" + "; ".join(errors) + ")")
