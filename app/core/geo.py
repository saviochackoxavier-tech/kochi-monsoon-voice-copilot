"""Geospatial helpers that never raise on malformed input unless asked to."""

from __future__ import annotations

import math
from typing import Iterable, List, Optional, Sequence, Tuple

EARTH_RADIUS_M = 6_371_008.8


class GeoInputError(ValueError):
    """Raised when a coordinate cannot be coerced into a usable position."""


def is_finite_number(value: object) -> bool:
    try:
        return math.isfinite(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def is_valid_coordinate(lat: object, lon: object) -> bool:
    if not (is_finite_number(lat) and is_finite_number(lon)):
        return False
    lat_f, lon_f = float(lat), float(lon)  # type: ignore[arg-type]
    return -90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    if not (is_valid_coordinate(lat1, lon1) and is_valid_coordinate(lat2, lon2)):
        raise GeoInputError("haversine requires finite WGS84 coordinates")

    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi = p2 - p1
    dlambda = math.radians(float(lon2) - float(lon1))
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def bbox_from_center(lat: float, lon: float, radius_m: float) -> Tuple[float, float, float, float]:
    """Return (min_lat, min_lon, max_lat, max_lon) for a search radius."""
    if not is_valid_coordinate(lat, lon) or not is_finite_number(radius_m) or radius_m < 0:
        raise GeoInputError("bbox requires a valid centre and non-negative radius")

    dlat = (radius_m / EARTH_RADIUS_M) * (180.0 / math.pi)
    cos_lat = max(1e-6, math.cos(math.radians(float(lat))))
    dlon = dlat / cos_lat
    return (
        clamp(float(lat) - dlat, -90.0, 90.0),
        clamp(float(lon) - dlon, -180.0, 180.0),
        clamp(float(lat) + dlat, -90.0, 90.0),
        clamp(float(lon) + dlon, -180.0, 180.0),
    )


def safe_lonlat(pair: object) -> Optional[Tuple[float, float]]:
    """Coerce a GeoJSON [lon, lat] vertex, or return None."""
    if not isinstance(pair, (list, tuple)) or len(pair) < 2:
        return None
    lon, lat = pair[0], pair[1]
    if not is_valid_coordinate(lat, lon):
        return None
    return float(lon), float(lat)


def sanitize_line(points: Iterable[object]) -> List[List[float]]:
    """Build a GeoJSON coordinate array, dropping invalid/duplicate vertices."""
    cleaned: List[List[float]] = []
    for raw in points or []:
        pair = safe_lonlat(raw)
        if pair is None:
            continue
        lon, lat = pair
        vertex = [round(lon, 6), round(lat, 6)]
        if not cleaned or cleaned[-1] != vertex:
            cleaned.append(vertex)
    return cleaned


def offset_point(lat: float, lon: float, bearing_deg: float, distance_m: float) -> Tuple[float, float]:
    """Project a point along a bearing (used to draw hazard vectors)."""
    if not is_valid_coordinate(lat, lon):
        raise GeoInputError("offset requires a valid origin")

    angular = float(distance_m) / EARTH_RADIUS_M
    theta = math.radians(bearing_deg)
    phi1 = math.radians(float(lat))
    lambda1 = math.radians(float(lon))

    phi2 = math.asin(
        math.sin(phi1) * math.cos(angular)
        + math.cos(phi1) * math.sin(angular) * math.cos(theta)
    )
    lambda2 = lambda1 + math.atan2(
        math.sin(theta) * math.sin(angular) * math.cos(phi1),
        math.cos(angular) - math.sin(phi1) * math.sin(phi2),
    )
    return math.degrees(phi2), ((math.degrees(lambda2) + 540) % 360) - 180


def point_feature(lat: float, lon: float, properties: dict) -> dict:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [round(float(lon), 6), round(float(lat), 6)]},
        "properties": properties,
    }


def line_feature(points: Sequence[Sequence[float]], properties: dict) -> dict:
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [list(p) for p in points]},
        "properties": properties,
    }


def feature_collection(features: Iterable[dict], properties: Optional[dict] = None) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [f for f in features if isinstance(f, dict)],
        "properties": properties or {},
    }
