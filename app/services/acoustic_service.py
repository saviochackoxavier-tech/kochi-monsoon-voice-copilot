"""On-device acoustic + barometric microburst classification.

The client never uploads audio.  The browser computes five band energies, a
spectral flatness ratio and a barometric delta on the device and POSTs only
those floats.  This service classifies the feature vector, and a confirmed
cloudburst becomes a normal signed mesh delta so the same deterministic merge
and routing path handles it as any peer flood report.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Any, Deque, Dict, Mapping, Optional

from sqlalchemy.orm import Session

from app import config
from app.core.geo import clamp
from app.services import mesh_service

_LOCK = threading.Lock()
_LAST: Dict[str, Any] = {}
_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)

#: Fields accepted from the device.  Presence of anything else is a 422, which
#: is how raw audio can never reach this endpoint.
FEATURE_FIELDS = (
    "band_energy_dbfs",
    "spectral_flatness",
    "pressure_delta_hpa",
    "pressure_slope_hpa_s",
    "window_ms",
    "device_token",
    "node",
)


def _field(features: Any, name: str) -> Any:
    if isinstance(features, Mapping):
        return features.get(name)
    return getattr(features, name, None)


def _allow(device_token: str) -> bool:
    now = time.monotonic()
    with _LOCK:
        bucket = _BUCKETS[device_token]
        while bucket and now - bucket[0] > config.ACOUSTIC_RATE_WINDOW_S:
            bucket.popleft()
        if len(bucket) >= config.ACOUSTIC_RATE_LIMIT:
            return False
        bucket.append(now)
        return True


def classify(features: Any) -> Dict[str, Any]:
    energies = [clamp(float(value), -120.0, 0.0) for value in (_field(features, "band_energy_dbfs") or [])]
    mean_db = sum(energies) / len(energies) if energies else -120.0
    # Rain impact is broadband: a loud, flat spectrum in the impact bands.
    rain_index = round(clamp((mean_db + 65.0) / 45.0, 0.0, 1.0), 4)
    flatness = round(clamp(float(_field(features, "spectral_flatness") or 0.0), 0.0, 1.0), 4)
    delta = round(float(_field(features, "pressure_delta_hpa") or 0.0), 3)
    slope = round(float(_field(features, "pressure_slope_hpa_s") or 0.0), 3)
    node = _field(features, "node")

    acoustic_gate = rain_index >= config.ACOUSTIC_RAIN_THRESHOLD and flatness <= config.ACOUSTIC_FLATNESS_CEILING
    pressure_gate = delta <= -config.ACOUSTIC_PRESSURE_DROP_HPA or slope <= -config.ACOUSTIC_PRESSURE_DROP_HPA
    confirmed = bool(acoustic_gate and pressure_gate and node)

    intensity = round(
        min(140.0, 6.0 + 46.0 * (rain_index ** 1.5) * (1.0 + min(abs(delta), 6.0) / 6.0)), 1
    )
    depth_mm = min(config.ACOUSTIC_MAX_DEPTH_MM, int(round(intensity * 3.5)))
    return {
        "confirmed": confirmed,
        "rain_index": rain_index,
        "intensity_mm_per_h": intensity if confirmed else 0.0,
        "depth_mm": depth_mm if confirmed else 0,
        "mean_band_energy_dbfs": round(mean_db, 1),
        "spectral_flatness": flatness,
        "pressure_delta_hpa": delta,
        "pressure_slope_hpa_s": slope,
        "node": node if confirmed else None,
    }


def ingest(session: Session, features: Any) -> Dict[str, Any]:
    device_token = str(_field(features, "device_token") or "")
    verdict = classify(features)
    payload: Dict[str, Any] = {
        "confirmed": verdict["confirmed"],
        "rain_index": verdict["rain_index"],
        "intensity_mm_per_h": verdict["intensity_mm_per_h"],
        "depth_mm": verdict["depth_mm"],
        "node": verdict["node"],
        "pressure_delta_hpa": verdict["pressure_delta_hpa"],
        "pressure_slope_hpa_s": verdict["pressure_slope_hpa_s"],
        "spectral_flatness": verdict["spectral_flatness"],
        "window_ms": int(_field(features, "window_ms") or 0),
    }
    if not verdict["confirmed"]:
        payload["reason"] = "below microburst threshold"
        _remember(payload)
        return payload

    if not _allow(device_token):
        payload.update({"confirmed": False, "reason": "rate-limited"})
        _remember(payload)
        return payload

    applied = mesh_service.apply_local(
        session,
        verdict["node"],
        verdict["depth_mm"],
        source="acoustic",
        ttl_s=config.ACOUSTIC_TTL_S,
    )
    payload["packet"] = applied["packet"]
    payload["mesh"] = applied["report"]
    payload["ttl_s"] = config.ACOUSTIC_TTL_S
    payload["advisory"] = "ACOUSTIC MICROBURST · HYDRO REROUTE ARMED"
    _remember(payload)
    return payload


def _remember(payload: Dict[str, Any]) -> None:
    with _LOCK:
        _LAST.clear()
        _LAST.update(payload)
        _LAST["at"] = round(time.time(), 3)


def status() -> Dict[str, Any]:
    with _LOCK:
        last = dict(_LAST)
    return {
        "thresholds": {
            "rain_index": config.ACOUSTIC_RAIN_THRESHOLD,
            "flatness_ceiling": config.ACOUSTIC_FLATNESS_CEILING,
            "pressure_drop_hpa": config.ACOUSTIC_PRESSURE_DROP_HPA,
            "max_depth_mm": config.ACOUSTIC_MAX_DEPTH_MM,
        },
        "last": last or None,
        "raw_audio_accepted": False,
        "feature_fields": list(FEATURE_FIELDS),
    }


def reset() -> None:
    with _LOCK:
        _LAST.clear()
        _BUCKETS.clear()
