"""ORM models for the civic waterlogging ledger."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, UniqueConstraint

from app.database import Base


class WaterloggingReport(Base):
    __tablename__ = "waterlogging_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)
    depth_cm = Column(Float, nullable=False, default=0.0)
    reporter = Column(String(64), nullable=False)
    verified = Column(Boolean, nullable=False, default=False)
    note = Column(String(280), nullable=True)
    depth_class = Column(String(16), nullable=True)
    photo_hash = Column(String(64), nullable=True)
    cluster_id = Column(Integer, nullable=True, index=True)
    source = Column(String(32), nullable=False, default="citizen")
    created_at = Column(DateTime, nullable=False, default=dt.datetime.utcnow)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "lat": self.lat,
            "lon": self.lon,
            "depth_cm": self.depth_cm,
            "depth_class": self.depth_class,
            "reporter": self.reporter,
            "verified": bool(self.verified),
            "note": self.note,
            "cluster_id": self.cluster_id,
            "source": self.source,
            "created_at": self.created_at.isoformat() + "Z" if self.created_at else None,
        }


class AlertSubscription(Base):
    __tablename__ = "alert_subscriptions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    corridor = Column(String(96), nullable=False)
    origin = Column(String(64), nullable=False)
    destination = Column(String(64), nullable=False)
    channel = Column(String(16), nullable=False, default="whatsapp")
    target = Column(String(512), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    last_sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=dt.datetime.utcnow)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "corridor": self.corridor,
            "origin": self.origin,
            "destination": self.destination,
            "channel": self.channel,
            "target": mask_target(self.target),
            "active": bool(self.active),
            "last_sent_at": _iso(self.last_sent_at),
            "created_at": _iso(self.created_at),
        }


class AlertDelivery(Base):
    __tablename__ = "alert_deliveries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    subscription_id = Column(Integer, nullable=False)
    corridor = Column(String(96), nullable=False)
    channel = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False)
    http_status = Column(Integer, nullable=True)
    latency_ms = Column(Float, nullable=True)
    error = Column(String(280), nullable=True)
    brief_no = Column(String(32), nullable=True)
    created_at = Column(DateTime, nullable=False, default=dt.datetime.utcnow)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "subscription_id": self.subscription_id,
            "corridor": self.corridor,
            "channel": self.channel,
            "status": self.status,
            "http_status": self.http_status,
            "latency_ms": round(self.latency_ms, 1) if self.latency_ms is not None else None,
            "error": self.error,
            "brief_no": self.brief_no,
            "created_at": _iso(self.created_at),
        }


class CorridorObservation(Base):
    """Anonymized hourly corridor aggregate - no commuter identifiers are stored."""

    __tablename__ = "corridor_observations"
    __table_args__ = (
        UniqueConstraint(
            "hour_bucket",
            "origin",
            "destination",
            "path_key",
            "risk_level",
            "detour",
            name="uq_corridor_hour_path",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    hour_bucket = Column(String(13), nullable=False, index=True)
    origin = Column(String(64), nullable=False)
    destination = Column(String(64), nullable=False)
    path_key = Column(String(512), nullable=False)
    risk_level = Column(String(16), nullable=False)
    detour = Column(Boolean, nullable=False, default=False)
    minutes = Column(Float, nullable=False, default=0.0)
    queries = Column(Integer, nullable=False, default=1)


class MeshPacket(Base):
    """A signed bucket-brigade flood delta received from a peer or this device."""

    __tablename__ = "mesh_packets"

    id = Column(String(16), primary_key=True)
    node = Column(String(64), nullable=False, index=True)
    depth_mm = Column(Integer, nullable=False, default=0)
    issued_at = Column(Integer, nullable=False)
    ttl_s = Column(Integer, nullable=False)
    nonce = Column(Integer, nullable=False, default=0)
    source = Column(String(24), nullable=False, default="peer")
    received_at = Column(DateTime, nullable=False, default=dt.datetime.utcnow)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "node": self.node,
            "depth_mm": int(self.depth_mm),
            "issued_at": int(self.issued_at),
            "ttl_s": int(self.ttl_s),
            "source": self.source,
            "received_at": _iso(self.received_at),
        }


class GaugeReading(Base):
    """One vision-extracted staff-gauge reading from a camera snapshot."""

    __tablename__ = "gauge_readings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    feed_id = Column(String(64), nullable=False, index=True)
    node = Column(String(64), nullable=False, index=True)
    depth_cm = Column(Float, nullable=False, default=0.0)
    confidence = Column(Float, nullable=False, default=0.0)
    source = Column(String(32), nullable=False, default="vision")
    observed_at = Column(DateTime, nullable=False, default=dt.datetime.utcnow)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "feed_id": self.feed_id,
            "node": self.node,
            "depth_cm": round(float(self.depth_cm), 1),
            "depth_mm": int(round(float(self.depth_cm) * 10)),
            "confidence": round(float(self.confidence), 3),
            "source": self.source,
            "observed_at": _iso(self.observed_at),
        }


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def mask_target(target: str) -> str:
    """Never return full phone numbers or webhook URLs from the API."""
    cleaned = target.strip()
    if len(cleaned) <= 4:
        return "****"
    return "****" + cleaned[-4:]
