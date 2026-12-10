"""Hydro-sonar hazard relay: echo summaries become signed mesh deltas.

The 18 kHz chirp and its recording never leave the device.  The browser posts
distance, confidence, SNR and a noise index; this service applies the safety
gates, maps the obstacle class to a wading depth and relays it through the same
deterministic mesh merge as any other flood delta.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Any, Deque, Dict, Mapping, Optional

from sqlalchemy.orm import Session

from app import config
from app.core import graph
from app.services import mesh_service

OBSTACLE_MM: Dict[str, int] = {"pothole": 180, "manhole": 320, "debris": 220}
MIN_ECHO_M = 0.15
MAX_ECHO_M = 3.5

_LOCK = threading.Lock()
_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_LAST: Dict[str, Any] = {}


class SonarRejected(ValueError):
    """An echo that must not steer a route."""


def _field(data: Any, name: str) -> Any:
    if isinstance(data, Mapping):
        return data.get(name)
    return getattr(data, name, None)


def _allow(device_token: str) -> bool:
    now = time.monotonic()
    with _LOCK:
        bucket = _BUCKETS[device_token]
        while bucket and now - bucket[0] > config.SONAR_RATE_WINDOW_S:
            bucket.popleft()
        if len(bucket) >= config.SONAR_RATE_LIMIT:
            return False
        bucket.append(now)
        return True


def classify(data: Any) -> Dict[str, Any]:
    distance = float(_field(data, "distance_m") or 0.0)
    confidence = float(_field(data, "confidence") or 0.0)
    noise = float(_field(data, "noise_index") or 0.0)
    snr = float(_field(data, "snr_db") or 0.0)
    obstacle = str(_field(data, "obstacle_type") or "pothole")
    reasons = []
    if not MIN_ECHO_M <= distance <= MAX_ECHO_M:
        reasons.append("echo outside the water column")
    if confidence < config.SONAR_CONFIDENCE_FLOOR:
        reasons.append("below confidence floor")
    if noise > config.SONAR_NOISE_CEILING:
        reasons.append("engine/rain noise dominates")
    if snr < 6.0:
        reasons.append("echo below noise floor")
    if obstacle not in OBSTACLE_MM:
        reasons.append("unknown obstacle class")
    return {
        "flagged": not reasons,
        "reasons": reasons,
        "obstacle_type": obstacle,
        "distance_m": round(distance, 3),
        "confidence": round(confidence, 3),
        "noise_index": round(noise, 3),
        "snr_db": round(snr, 2),
        "depth_mm": OBSTACLE_MM.get(obstacle, 0),
    }


def observe(session: Session, data: Any) -> Dict[str, Any]:
    token = str(_field(data, "device_token") or "")
    try:
        node = graph.resolve_node(str(_field(data, "node") or "")).name
    except graph.UnknownNodeError as exc:
        raise SonarRejected(f"{_field(data, 'node')!r} is not a charted node") from exc

    verdict = classify(data)
    payload = dict(verdict)
    payload["node"] = node
    if not verdict["flagged"]:
        payload["reason"] = "; ".join(verdict["reasons"])
        _remember(payload)
        return payload
    if not _allow(token):
        payload.update({"flagged": False, "reason": "rate-limited"})
        _remember(payload)
        return payload

    applied = mesh_service.apply_local(
        session,
        node,
        verdict["depth_mm"],
        source="sonar",
        ttl_s=config.SONAR_TTL_S,
    )
    payload["packet"] = applied["packet"]
    payload["mesh"] = applied["report"]
    payload["advisory"] = "SUBMERGED HAZARD · SONAR ECHO RELAYED"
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
        "chirp_hz": 18000,
        "speed_of_sound_m_s": 343.0,
        "min_echo_m": MIN_ECHO_M,
        "max_echo_m": MAX_ECHO_M,
        "confidence_floor": config.SONAR_CONFIDENCE_FLOOR,
        "noise_ceiling": config.SONAR_NOISE_CEILING,
        "obstacle_depth_mm": dict(OBSTACLE_MM),
        "raw_audio_uploaded": False,
        "last": last or None,
    }


def reset() -> None:
    with _LOCK:
        _LAST.clear()
        _BUCKETS.clear()
