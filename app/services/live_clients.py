"""HTTP clients for the live IMD, INCOIS and municipal drainage feeds.

Each client only transforms bytes into a plain dict / list and raises
``UpstreamUnavailable`` for anything it cannot trust.  Retries, breaker state
and fail-fast behaviour live in :mod:`app.services.resilience`; the ingestion
services decide which source wins and what cached value to serve on failure.

The IMD gateway requires a registered bearer token
(``KOCHI_IMD_TOKEN``).  INCOIS has no public machine-readable tide API, so its
adapter is endpoint-driven (``KOCHI_INCOIS_ENDPOINT``) and accepts either the
JSON envelope or a CSV tide table.  When those endpoints are not configured the
service falls back to the public NOAA COOPS feed / Open-Meteo rainfall, so the
chart keeps working out of the box.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any, Dict, List, Optional

import httpx

from app import config
from app.services.errors import UpstreamUnavailable

_RAIN_EXCLUDES = ("prob", "chance", "percent", "pct", "category", "desc", "code", "id")


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _normalise_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value)
        if match:
            try:
                return float(match.group(0))
            except ValueError:  # pragma: no cover - regex already constrains it
                return None
    return None


# --------------------------------------------------------------------------- #
# IMD rainfall
# --------------------------------------------------------------------------- #


def parse_imd_payload(payload: Any) -> Dict[str, float]:
    """Extract a 24 h rainfall total from IMD's (variable) forecast envelope.

    IMD ships several shapes (city forecast, district rainfall, nowcast).  We
    walk the document breadth-first and take the shallowest rain-ish numeric
    field, skipping probability/chance fields.  Hourly intensity is derived
    from the daily total when the feed does not provide it.
    """
    candidates: List[tuple] = []

    def walk(node: Any, depth: int) -> None:
        if depth > 6:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                norm = _normalise_key(key)
                if "rain" in norm and not any(bad in norm for bad in _RAIN_EXCLUDES):
                    number = _as_float(value)
                    if number is not None and number >= 0:
                        candidates.append((depth, norm, number, value))
                walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node[:48]:
                walk(item, depth + 1)

    walk(payload, 0)
    if not candidates:
        raise UpstreamUnavailable("IMD payload contained no rainfall field")

    candidates.sort(key=lambda item: item[0])
    depth, key, total, raw = candidates[0]
    intensity: Optional[float] = None
    if isinstance(raw, dict):
        for sub_key in ("intensity", "hourly", "mm_per_hr"):
            for inner_key, inner_value in raw.items():
                if sub_key in _normalise_key(inner_key):
                    intensity = _as_float(inner_value)
                    break
            if intensity is not None:
                break
    if intensity is None:
        intensity = round(total / 24.0, 2)
    return {
        "rainfall_24h_mm": round(total, 2),
        "intensity_mm_per_hr": round(float(intensity), 2),
    }


async def fetch_imd_rainfall(station_id: Optional[str] = None) -> Dict[str, Any]:
    """Call the IMD API gateway for Ernakulam's city forecast."""
    station = station_id or config.IMD_STATION_ID
    headers = {"Accept": "application/json"}
    if config.IMD_TOKEN:
        headers["Authorization"] = f"Bearer {config.IMD_TOKEN}"
    try:
        async with httpx.AsyncClient(timeout=config.UPSTREAM_TIMEOUT_S) as client:
            response = await client.get(
                config.IMD_ENDPOINT, params={"id": station}, headers=headers
            )
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise UpstreamUnavailable(f"IMD request failed: {exc}") from exc

    parsed = parse_imd_payload(payload)
    return {
        **parsed,
        "station": "Ernakulam",
        "source": "imd-cityforecast",
        "observed_at": _now_iso(),
        "degraded": False,
    }


# --------------------------------------------------------------------------- #
# INCOIS predicted tide
# --------------------------------------------------------------------------- #


def parse_incois_payload(body: str, content_type: str = "") -> Dict[str, Any]:
    """Parse an INCOIS tide table (JSON envelope or CSV) into a reading."""
    text = (body or "").strip()
    if not text:
        raise UpstreamUnavailable("INCOIS feed was empty")

    rows: List[Dict[str, Any]] = []
    if text[0] in "[{" and "json" in (content_type or "json"):
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise UpstreamUnavailable(f"INCOIS JSON was malformed: {exc}") from exc
        if isinstance(payload, dict):
            if "water_level_m" in payload:
                rows = [payload]
            else:
                rows = payload.get("data") or payload.get("rows") or []
        elif isinstance(payload, list):
            rows = payload
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [part for part in re.split(r"[,\t;]+", line) if part]
            if len(parts) < 2:
                continue
            level = _as_float(parts[-1])
            if level is None:
                continue  # header row or malformed line
            rows.append({"t": parts[0], "v": level})

    if not isinstance(rows, list) or not rows:
        raise UpstreamUnavailable("INCOIS feed had no tide rows")

    latest = rows[-1]
    if not isinstance(latest, dict):
        raise UpstreamUnavailable("INCOIS row was not an object")

    level: Optional[float] = None
    for key in ("v", "water_level_m", "water_level", "sea_level", "level", "height"):
        if key in latest:
            level = _as_float(latest.get(key))
            if level is not None:
                break
    if level is None:
        raise UpstreamUnavailable("INCOIS row had no numeric water level")

    predicted = level
    for key in ("s", "predicted_level_m", "prediction", "predicted"):
        if key in latest:
            value = _as_float(latest.get(key))
            if value is not None:
                predicted = value
                break

    stamp = latest.get("t") or latest.get("timestamp") or latest.get("time") or latest.get("datetime")
    if isinstance(stamp, str) and stamp:
        stamp = stamp.replace(" ", "T")
        if not stamp.endswith("Z") and "+" not in stamp:
            stamp += "Z"
    else:
        stamp = _now_iso()

    return {
        "water_level_m": round(level, 3),
        "predicted_level_m": round(predicted, 3),
        "station": "Cochin Port",
        "observed_at": str(stamp),
        "source": "incois-pat",
        "degraded": False,
    }


async def fetch_incois_tide() -> Dict[str, Any]:
    """Call the configured INCOIS tide endpoint."""
    if not config.INCOIS_ENDPOINT:
        raise UpstreamUnavailable("INCOIS endpoint is not configured")
    headers = {"Accept": "application/json"}
    if config.INCOIS_API_KEY:
        headers["X-API-Key"] = config.INCOIS_API_KEY
    try:
        async with httpx.AsyncClient(timeout=config.UPSTREAM_TIMEOUT_S) as client:
            response = await client.get(config.INCOIS_ENDPOINT, headers=headers)
            response.raise_for_status()
            body = response.text
            content_type = response.headers.get("content-type", "")
    except httpx.HTTPError as exc:
        raise UpstreamUnavailable(f"INCOIS request failed: {exc}") from exc
    return parse_incois_payload(body, content_type)


# --------------------------------------------------------------------------- #
# Kochi municipal drainage logs
# --------------------------------------------------------------------------- #


def parse_drainage_payload(payload: Any) -> List[Dict[str, Any]]:
    """Normalise a municipal drainage log envelope into report-shaped dicts."""
    items: Any = payload
    if isinstance(payload, dict):
        items = payload.get("logs") or payload.get("data") or payload.get("reports") or []
    if not isinstance(items, list):
        raise UpstreamUnavailable("drainage feed was not a list of logs")

    logs: List[Dict[str, Any]] = []
    for item in items[:1000]:
        if not isinstance(item, dict):
            continue
        lat = _as_float(item.get("lat", item.get("latitude")))
        lon = _as_float(item.get("lon", item.get("lng", item.get("longitude"))))
        if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            continue
        depth = _as_float(
            item.get("depth_cm", item.get("water_level_cm", item.get("depth", item.get("water_level"))))
        ) or 0.0
        logs.append(
            {
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "depth_cm": max(0.0, min(500.0, round(depth, 1))),
                "reporter": str(item.get("reporter") or "drainage-feed")[:64],
                "note": str(item.get("note") or "")[:280] or None,
                "logged_at": item.get("logged_at") or item.get("time"),
            }
        )
    return logs


async def fetch_drainage_logs() -> List[Dict[str, Any]]:
    """Pull the corporation's drainage log feed."""
    if not config.DRAINAGE_ENDPOINT:
        raise UpstreamUnavailable("drainage endpoint is not configured")
    headers = {"Accept": "application/json"}
    if config.DRAINAGE_TOKEN:
        headers["Authorization"] = f"Bearer {config.DRAINAGE_TOKEN}"
    try:
        async with httpx.AsyncClient(timeout=config.UPSTREAM_TIMEOUT_S) as client:
            response = await client.get(config.DRAINAGE_ENDPOINT, headers=headers)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise UpstreamUnavailable(f"drainage request failed: {exc}") from exc
    return parse_drainage_payload(payload)
