"""Validated crowdsourced waterlogging submissions.

A report is only accepted with a chart-valid GPS fix, a real image payload
(magic bytes checked, never stored - only its SHA-256), and inside a per-
reporter rate limit.  Reports within 150 m of an active cluster join it; two
distinct reporters make the cluster confirmed, which is what re-weights graph
edges.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import re
import threading
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app import config
from app.core.geo import GeoInputError, haversine_m
from app.models import WaterloggingReport
from app.schemas import HazardReportIn
from app.services import waterlogging_service
from app.services.rate_limit import SlidingWindowLimiter

_PHOTO_SIGNATURES = {
    "image/png": lambda raw: raw.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": lambda raw: raw.startswith(b"\xff\xd8\xff"),
    "image/webp": lambda raw: raw.startswith(b"RIFF") and raw[8:12] == b"WEBP",
}


class ReportRejected(ValueError):
    """A submission failed validation, duplicate, or rate-limit checks."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 422,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


_LIMITER = SlidingWindowLimiter(config.HAZARD_RATE_LIMIT, config.HAZARD_RATE_WINDOW_S)
_STATE_LOCK = threading.Lock()


def reset_state() -> None:
    """Clear rate-limit buckets (QA resets and tests)."""
    _LIMITER.reset()


def validate_coordinates(lat: float, lon: float) -> None:
    south, west, north, east = config.CHART_BBOX
    if not (south <= float(lat) <= north and west <= float(lon) <= east):
        raise ReportRejected("GPS fix is outside the Kochi chart coverage")


def validate_photo(data_url: Any) -> str:
    """Verify an image data URL and return the SHA-256 of its bytes."""
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        raise ReportRejected("a photo is required to corroborate a flood report")
    if len(data_url) > config.HAZARD_MAX_PHOTO_BYTES * 2:
        raise ReportRejected("photo payload is too large", status_code=413)

    header, _, encoded = data_url.partition(",")
    mime = header[5:].split(";")[0].strip().lower()
    checker = _PHOTO_SIGNATURES.get(mime)
    if checker is None:
        raise ReportRejected("photo must be PNG, JPEG or WebP")

    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ReportRejected("photo is not valid base64") from exc
    if not raw:
        raise ReportRejected("photo is empty")
    if len(raw) > config.HAZARD_MAX_PHOTO_BYTES:
        raise ReportRejected("photo exceeds the size limit", status_code=413)
    if not checker(raw):
        raise ReportRejected("photo bytes do not match the declared image type")
    return hashlib.sha256(raw).hexdigest()


def _naive_utc(now: Optional[dt.datetime]) -> dt.datetime:
    if now is None:
        return dt.datetime.utcnow()
    if now.tzinfo is not None:
        return now.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return now


def _distance(row: WaterloggingReport, lat: float, lon: float) -> Optional[float]:
    try:
        return haversine_m(float(lat), float(lon), row.lat, row.lon)
    except GeoInputError:
        return None


def submit_report(
    session: Session,
    payload: HazardReportIn,
    *,
    identity: str,
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    validate_coordinates(payload.lat, payload.lon)
    photo_hash = validate_photo(payload.photo)

    allowed, retry_after = _LIMITER.check(identity)
    if not allowed:
        raise ReportRejected(
            "too many flood reports from this device; try again shortly",
            status_code=429,
            retry_after=retry_after,
        )

    radius = float(config.HAZARD_CLUSTER_RADIUS_M)
    ttl = float(config.HAZARD_REPORT_TTL_S)
    now_dt = _naive_utc(now)
    rows = waterlogging_service.recent_rows(session, now_dt, ttl)

    cluster_id: Optional[int] = None
    nearest = float("inf")
    for row, _age in rows:
        distance = _distance(row, payload.lat, payload.lon)
        if distance is None:
            continue
        if distance <= radius:
            if row.reporter.lower() == payload.reporter.lower():
                raise ReportRejected(
                    "duplicate report: this reporter already flagged this spot within "
                    f"{int(ttl // 60)} minutes",
                    status_code=409,
                )
            if row.photo_hash and row.photo_hash == photo_hash:
                raise ReportRejected(
                    "duplicate report: that photo was already submitted here",
                    status_code=409,
                )
            if distance < nearest:
                nearest = distance
                cluster_id = waterlogging_service.cluster_of(row)

    depth_cm = (
        float(payload.depth_cm)
        if payload.depth_cm is not None
        else float(config.HAZARD_DEPTH_CLASSES[payload.depth_class])
    )
    record = WaterloggingReport(
        lat=float(payload.lat),
        lon=float(payload.lon),
        depth_cm=round(depth_cm, 1),
        depth_class=payload.depth_class,
        photo_hash=photo_hash,
        reporter=payload.reporter.strip(),
        verified=True,
        note=payload.note,
        source="citizen",
        cluster_id=cluster_id,
    )
    session.add(record)
    session.commit()
    session.refresh(record)

    if record.cluster_id is None:
        record.cluster_id = record.id
        session.commit()
        session.refresh(record)

    corroborations = 1
    if cluster_id is not None:
        reporters = {
            row.reporter.lower()
            for row, _age in rows
            if waterlogging_service.cluster_of(row) == record.cluster_id
        }
        reporters.add(record.reporter.lower())
        corroborations = len(reporters)

    confirmed = corroborations >= 2
    if confirmed:
        # The next route query must see the new pressure immediately.
        waterlogging_service.reset_matrix_cache()

    return {
        "report": record.as_dict(),
        "cluster_id": int(record.cluster_id or record.id),
        "corroborations": corroborations,
        "confirmed": confirmed,
        "route_recalculated": confirmed,
        "depth_class": record.depth_class,
        "depth_cm": record.depth_cm,
    }


def active_clusters(session: Session, now: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    return waterlogging_service.cluster_summary(session, now)


def cluster_reporters(session: Session, cluster_id: int, now: Optional[dt.datetime] = None) -> int:
    rows = waterlogging_service.recent_rows(session, now)
    return len(
        {
            row.reporter.lower()
            for row, _age in rows
            if waterlogging_service.cluster_of(row) == cluster_id
        }
    )
