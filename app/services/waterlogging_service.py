"""Crowdsourced waterlogging ledger, clustering and the hourly matrix."""

from __future__ import annotations

import datetime as dt
import threading
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.core import graph
from app.core.geo import GeoInputError, bbox_from_center, clamp, haversine_m, is_valid_coordinate
from app.models import WaterloggingReport
from app.schemas import WaterloggingReportIn


def create_report(session: Session, payload: WaterloggingReportIn) -> WaterloggingReport:
    record = WaterloggingReport(
        lat=float(payload.lat),
        lon=float(payload.lon),
        depth_cm=float(payload.depth_cm),
        reporter=payload.reporter.strip(),
        verified=bool(payload.verified),
        note=payload.note,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return record


def nearby_reports(session: Session, lat: float, lon: float, radius_m: float = 2500.0) -> List[dict]:
    """Filter by bounding box then exact great-circle distance.

    Malformed centres return an empty list instead of raising, so a bad citizen
    submission can never take the risk pipeline down.
    """
    if not is_valid_coordinate(lat, lon) or not isinstance(radius_m, (int, float)):
        return []
    try:
        min_lat, min_lon, max_lat, max_lon = bbox_from_center(float(lat), float(lon), float(radius_m))
    except GeoInputError:
        return []

    stmt = select(WaterloggingReport).where(
        WaterloggingReport.lat >= min_lat,
        WaterloggingReport.lat <= max_lat,
        WaterloggingReport.lon >= min_lon,
        WaterloggingReport.lon <= max_lon,
    )
    reports = []
    for record in session.execute(stmt).scalars():
        try:
            distance = haversine_m(float(lat), float(lon), record.lat, record.lon)
        except GeoInputError:
            continue
        if distance <= float(radius_m):
            item = record.as_dict()
            item["distance_m"] = round(distance, 1)
            reports.append(item)
    reports.sort(key=lambda item: item["distance_m"])
    return reports


# --------------------------------------------------------------------------- #
# hourly waterlogging matrix
# --------------------------------------------------------------------------- #

_MATRIX: Optional[Dict[str, Any]] = None
_MATRIX_LOCK = threading.Lock()


def build_matrix(session: Session, radius_m: float = 2500.0) -> Dict[str, Any]:
    """Per-node waterlogging pressure from nearby citizen and drainage reports.

    Depth is decayed by distance so a 60 cm report next door outweighs three
    10 cm reports on the far edge of the search radius.  Unverified citizen
    reports count half.
    """
    nodes: List[Dict[str, Any]] = []
    total_reports = 0
    verified_total = 0

    for name, node in graph.NODES.items():
        reports = nearby_reports(session, node.lat, node.lon, radius_m)
        total_reports += len(reports)
        verified_total += sum(1 for item in reports if item.get("verified"))
        pressure = 0.0
        for item in reports:
            decay = max(0.0, 1.0 - float(item["distance_m"]) / max(1.0, radius_m))
            weight = 1.0 if item.get("verified") else 0.5
            pressure += (min(float(item["depth_cm"]), 200.0) / 100.0) * decay * weight
        index = round(clamp(pressure / 3.0, 0.0, 1.0), 4)
        nodes.append(
            {
                "node": name,
                "corridor": node.corridor,
                "lat": node.lat,
                "lon": node.lon,
                "reports": len(reports),
                "verified_reports": sum(1 for item in reports if item.get("verified")),
                "waterlogging_index": index,
                "level": "high" if index >= 0.60 else "moderate" if index >= 0.30 else "low",
            }
        )

    matrix = {
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "radius_m": radius_m,
        "nodes": nodes,
        "total_reports": total_reports,
        "verified_reports": verified_total,
        "degraded": False,
    }
    with _MATRIX_LOCK:
        global _MATRIX
        _MATRIX = matrix
    return matrix


def cached_matrix() -> Optional[Dict[str, Any]]:
    with _MATRIX_LOCK:
        return _MATRIX


def reset_matrix_cache() -> None:
    with _MATRIX_LOCK:
        global _MATRIX
        _MATRIX = None


def _naive_utc(now: Optional[dt.datetime] = None) -> dt.datetime:
    if now is None:
        return dt.datetime.utcnow()
    if now.tzinfo is not None:
        return now.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return now


def recent_rows(
    session: Session,
    now: Optional[dt.datetime] = None,
    ttl_s: Optional[float] = None,
) -> List[Tuple[WaterloggingReport, float]]:
    """Rows inside the decay window, paired with their age in seconds."""
    ttl = float(ttl_s if ttl_s is not None else config.HAZARD_REPORT_TTL_S)
    now_dt = _naive_utc(now)
    cutoff = now_dt - dt.timedelta(seconds=ttl)
    stmt = (
        select(WaterloggingReport)
        .where(WaterloggingReport.created_at >= cutoff)
        .order_by(WaterloggingReport.created_at)
    )
    rows = session.execute(stmt).scalars().all()
    return [(row, max(0.0, (now_dt - row.created_at).total_seconds())) for row in rows]


def cluster_of(row_or_dict: Any) -> int:
    value = (
        row_or_dict.get("cluster_id")
        if isinstance(row_or_dict, dict)
        else row_or_dict.cluster_id
    )
    return int(value) if value else int(
        row_or_dict.get("id") if isinstance(row_or_dict, dict) else row_or_dict.id
    )


def cluster_summary(
    session: Session,
    now: Optional[dt.datetime] = None,
    ttl_s: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Group active reports into 150 m / 30 min clusters with corroboration."""
    ttl = float(ttl_s if ttl_s is not None else config.HAZARD_REPORT_TTL_S)
    groups: Dict[int, List[Tuple[WaterloggingReport, float]]] = {}
    for row, age in recent_rows(session, now, ttl):
        groups.setdefault(cluster_of(row), []).append((row, age))

    clusters: List[Dict[str, Any]] = []
    for cluster_id, items in groups.items():
        reporters = {row.reporter for row, _ in items}
        newest_row, newest_age = min(items, key=lambda item: item[1])
        clusters.append(
            {
                "cluster_id": cluster_id,
                "lat": round(sum(row.lat for row, _ in items) / len(items), 6),
                "lon": round(sum(row.lon for row, _ in items) / len(items), 6),
                "reports": len(items),
                "corroborations": len(reporters),
                "confirmed": len(reporters) >= 2,
                "depth_cm": max(row.depth_cm for row, _ in items),
                "depth_class": newest_row.depth_class or "knee",
                "age_s": round(newest_age, 1),
                "ttl_s": ttl,
                "reporter": newest_row.reporter,
            }
        )
    clusters.sort(key=lambda item: item["age_s"])
    return clusters


def node_waterlogging(
    session: Session,
    now: Optional[dt.datetime] = None,
    radius_m: float = 450.0,
) -> Dict[str, Dict[str, Any]]:
    """Confirmed crowdsourced pressure per charted node.

    Only clusters with two or more distinct reporters count, so one report can
    never re-weight a corridor on its own.
    """
    ttl = float(config.HAZARD_REPORT_TTL_S)
    clusters = [item for item in cluster_summary(session, now, ttl) if item["confirmed"]]
    overlay: Dict[str, Dict[str, Any]] = {}
    for name, node in graph.NODES.items():
        pressure = 0.0
        matched: List[int] = []
        corroborations = 0
        depth_class = "ankle"
        for cluster in clusters:
            try:
                distance = haversine_m(
                    node.lat, node.lon, float(cluster["lat"]), float(cluster["lon"])
                )
            except GeoInputError:
                continue
            if distance > radius_m:
                continue
            distance_decay = max(0.0, 1.0 - distance / max(1.0, radius_m))
            age_decay = max(0.0, 1.0 - float(cluster["age_s"]) / max(1.0, ttl))
            pressure += (float(cluster["depth_cm"]) / 100.0) * distance_decay * age_decay
            matched.append(cluster["cluster_id"])
            corroborations += int(cluster["corroborations"])
            if float(cluster["depth_cm"]) >= float(
                config.HAZARD_DEPTH_CLASSES.get(depth_class, 0)
            ):
                depth_class = str(cluster["depth_class"])
        index = round(clamp(pressure / 1.5, 0.0, 1.0), 4)
        if index <= 0:
            continue
        overlay[name] = {
            "index": index,
            "clusters": sorted(set(matched)),
            "corroborations": corroborations,
            "depth_class": depth_class,
        }
    return overlay


def node_pressure(session: Session, now: Optional[dt.datetime] = None) -> Dict[str, float]:
    return {name: item["index"] for name, item in node_waterlogging(session, now).items()}


def matrix_status() -> Dict[str, Any]:
    with _MATRIX_LOCK:
        if _MATRIX is None:
            return {"cached": False, "generated_at": None}
        return {
            "cached": True,
            "generated_at": _MATRIX["generated_at"],
            "total_reports": _MATRIX["total_reports"],
        }
