"""Pydantic request/response contracts."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class WaterloggingReportIn(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    depth_cm: float = Field(0.0, ge=0.0, le=500.0)
    reporter: str = Field(..., min_length=1, max_length=64)
    verified: bool = False
    note: Optional[str] = Field(None, max_length=280)


class WaterloggingReportOut(WaterloggingReportIn):
    id: int
    created_at: Optional[str] = None


class NearbyResponse(BaseModel):
    reports: List[WaterloggingReportOut]
    count: int
    radius_m: float


class ReadingOut(BaseModel):
    degraded: bool = False


class TideReading(ReadingOut):
    water_level_m: float
    predicted_level_m: float
    station: str
    observed_at: str
    source: str


class RainfallReading(ReadingOut):
    rainfall_24h_mm: float
    intensity_mm_per_hr: float
    station: str
    source: str


class HazardReportIn(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    depth_class: Literal["ankle", "knee", "waist"] = "knee"
    depth_cm: Optional[float] = Field(None, ge=0.0, le=500.0)
    reporter: str = Field(..., min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    photo: str = Field(..., min_length=64, max_length=4_000_000)
    note: Optional[str] = Field(None, max_length=280)


class HazardReportOut(BaseModel):
    id: int
    cluster_id: int
    corroborations: int
    confirmed: bool
    route_recalculated: bool
    depth_class: str
    depth_cm: float
    reporter: str
    accepted: bool = True


class AlertSubscriptionIn(BaseModel):
    origin: str = Field(..., min_length=1, max_length=64)
    destination: str = Field(..., min_length=1, max_length=64)
    channel: Literal["whatsapp", "telegram", "webhook"] = "whatsapp"
    target: str = Field(..., min_length=4, max_length=512)


class AlertSubscriptionOut(BaseModel):
    id: int
    corridor: str
    origin: str
    destination: str
    channel: str
    target: str
    active: bool
    last_sent_at: Optional[str] = None
    created_at: Optional[str] = None


class DrainageLogIn(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    depth_cm: float = Field(0.0, ge=0.0, le=500.0)
    reporter: str = Field("drainage-feed", min_length=1, max_length=64)
    note: Optional[str] = Field(None, max_length=280)
    logged_at: Optional[str] = Field(None, max_length=40)


class DrainageWebhookIn(BaseModel):
    source: str = Field("kochi-drainage", max_length=64)
    logs: List[DrainageLogIn] = Field(default_factory=list, max_length=500)


class AcousticFeaturesIn(BaseModel):
    """On-device FFT/barometer summary.  Raw audio is refused by ``extra``."""

    model_config = {"extra": "forbid"}

    band_energy_dbfs: List[float] = Field(..., min_length=5, max_length=5)
    spectral_flatness: float = Field(..., ge=0.0, le=1.0)
    pressure_delta_hpa: float = Field(..., ge=-50.0, le=50.0)
    pressure_slope_hpa_s: float = Field(0.0, ge=-20.0, le=20.0)
    window_ms: int = Field(750, ge=100, le=10000)
    device_token: str = Field(..., min_length=8, max_length=64)
    node: Optional[str] = Field(None, max_length=64)


class MeshSyncIn(BaseModel):
    packets: List[str] = Field(..., max_length=64)


class CameraIngestIn(BaseModel):
    """QA-only synthetic gauge ground truth (real extraction uses Gemini Vision)."""

    model_config = {"extra": "forbid"}

    feed_id: str = Field(..., min_length=1, max_length=64)
    water_depth_cm: float = Field(..., ge=0.0, le=300.0)
    confidence: float = Field(0.99, ge=0.0, le=1.0)


class SonarObservationIn(BaseModel):
    """Echo summary only: the 18 kHz ping and its recording stay on device."""

    model_config = {"extra": "forbid"}

    node: str = Field(..., min_length=1, max_length=64)
    distance_m: float = Field(..., ge=0.0, le=3.5)
    confidence: float = Field(..., ge=0.0, le=1.0)
    noise_index: float = Field(0.0, ge=0.0, le=1.0)
    snr_db: float = Field(0.0, ge=-40.0, le=80.0)
    obstacle_type: Literal["pothole", "manhole", "debris"] = "pothole"
    chirp_hz: int = Field(18000, ge=16000, le=22000)
    device_token: str = Field(..., min_length=8, max_length=64)


class ScenarioIn(BaseModel):
    water_level_m: Optional[float] = Field(None, ge=-1.0, le=6.0)
    predicted_level_m: Optional[float] = Field(None, ge=-1.0, le=6.0)
    rainfall_24h_mm: Optional[float] = Field(None, ge=0.0, le=2000.0)
    intensity_mm_per_hr: Optional[float] = Field(None, ge=0.0, le=500.0)
    canal_backflow_mm: Optional[float] = Field(None, ge=0.0, le=600.0)
    upstream: str = Field("ok", pattern="^(ok|timeout)$")
