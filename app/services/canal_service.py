"""Predictive canal-backflow and sluice-gate lag physics.

Vembanad's gravity outfalls stop draining the moment the harbour tide rises
above the sluice crest.  The canal then fills from the upstream catchment and
rain, and overflow can arrive before the surface-pooling peak.  Both canals are
integrated forward on a 5-minute grid for a 45-minute horizon.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, Mapping, Optional

from app.services.hydro_service import CANAL_PROXIMITY

HORIZON_MIN = 45
STEP_MIN = 5
POOLING_PEAK_MIN = 45
BACKFLOW_HEAD_FACTOR = 0.9

CANALS: Dict[str, Dict[str, Any]] = {
    "mullassery": {
        "name": "MULLASSERY CANAL",
        "gate": "MULLASSERY SLUICE",
        "gate_crest_m": 1.30,
        "overflow_crest_m": 1.45,
        "lag_min": 25,
        "nodes": list(CANAL_PROXIMITY["mullassery"]),
    },
    "thevara-perandoor": {
        "name": "THEVARA-PERANDOOR CANAL",
        "gate": "TP SLUICE",
        "gate_crest_m": 1.42,
        "overflow_crest_m": 1.60,
        "lag_min": 30,
        "nodes": list(CANAL_PROXIMITY["thevara-perandoor"]),
    },
}


def _forecast_tide(current: float, predicted: float, minute: int) -> float:
    """Linear harbour-tide forecast across the 45-minute sluice window."""
    rate = (float(predicted) - float(current)) / 60.0
    return float(current) + rate * minute


def _rain_inflow_m(rainfall_24h: float) -> float:
    return min(0.25, max(0.0, (float(rainfall_24h) - 40.0) / 1000.0))


def _open_level(tide_m: float) -> float:
    """Gravity drainage: the canal tracks the harbour slightly lower."""
    return max(0.30, tide_m - 0.10)


def _canal_level(
    tide_m: float,
    gate_crest_m: float,
    backflow_m: float,
    rain_inflow_m: float,
) -> float:
    if tide_m < gate_crest_m:
        return _open_level(tide_m)
    # Gates shut: upstream head accumulates above the crest.
    return (
        gate_crest_m
        + BACKFLOW_HEAD_FACTOR * backflow_m
        + rain_inflow_m
        + 0.65 * (tide_m - gate_crest_m)
    )


def _canal_curve(
    config: Mapping[str, Any],
    current: float,
    predicted: float,
    rain_inflow_m: float,
    backflow_m: float,
) -> Dict[str, Any]:
    gate = float(config["gate_crest_m"])
    overflow = float(config["overflow_crest_m"])
    points = []
    lock_min: Optional[int] = None
    overflow_min: Optional[int] = None

    for minute in range(0, HORIZON_MIN + 1, STEP_MIN):
        tide = _forecast_tide(current, predicted, minute)
        locked = tide >= gate
        level = _canal_level(tide, gate, backflow_m, rain_inflow_m)
        reference = _open_level(tide)
        backpressure = max(0.0, level - reference) if locked else 0.0
        if locked and lock_min is None:
            lock_min = minute
        if level >= overflow and overflow_min is None:
            overflow_min = minute
        points.append(
            {
                "minute": minute,
                "tide_m": round(tide, 3),
                "level_m": round(level, 3),
                "backpressure_m": round(backpressure, 3),
                "locked": locked,
                "overflow": level >= overflow,
            }
        )

    lead = None
    if overflow_min is not None:
        lead = max(0, POOLING_PEAK_MIN - overflow_min)
    return {
        "id": str(config["name"]).lower().replace(" ", "-"),
        "name": config["name"],
        "gate": config["gate"],
        "gate_crest_m": gate,
        "overflow_crest_m": overflow,
        "lanes": config["nodes"],
        "lag_min": config["lag_min"],
        "lock_in_min": lock_min,
        "locked": lock_min == 0,
        "overflow_in_min": overflow_min,
        "overflow": overflow_min is not None,
        "lead_before_pooling_min": lead,
        "backpressure_m": round(BACKFLOW_HEAD_FACTOR * backflow_m, 3),
        "curve": points,
    }


def compute(
    tide_meta: Mapping[str, Any],
    rainfall_meta: Mapping[str, Any],
    backflow_mm: float = 0.0,
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    current = float(tide_meta.get("water_level_m", 0.0))
    predicted = float(tide_meta.get("predicted_level_m", current))
    rain_inflow = _rain_inflow_m(float(rainfall_meta.get("rainfall_24h_mm", 0.0)))
    backflow = max(0.0, float(backflow_mm)) / 1000.0

    canals = [
        _canal_curve(config, current, predicted, rain_inflow, backflow)
        for config in CANALS.values()
    ]
    primary = canals[0]
    issued = (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0)
    return {
        "generated_at": issued.isoformat().replace("+00:00", "Z"),
        "horizon_min": HORIZON_MIN,
        "step_min": STEP_MIN,
        "pooling_peak_min": POOLING_PEAK_MIN,
        "backflow_mm": round(max(0.0, float(backflow_mm)), 1),
        "rain_inflow_m": round(rain_inflow, 3),
        "canals": canals,
        "sluice": {
            "canal": primary["name"],
            "gate": primary["gate"],
            "lock_in_min": primary["lock_in_min"],
            "locked": primary["locked"],
            "overflow_in_min": primary["overflow_in_min"],
            "lead_before_pooling_min": primary["lead_before_pooling_min"],
            "overflow": primary["overflow"],
            "horizon_min": HORIZON_MIN,
        },
    }


def lead_time_accuracy(expected_min: float, actual_min: Optional[int]) -> float:
    """Absolute error in minutes between an analytic crossing and the grid."""
    if actual_min is None:
        return math.inf
    return abs(float(actual_min) - float(expected_min))
