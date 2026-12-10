"""Synthetic monsoon surge injection, available only in QA mode."""

from __future__ import annotations

import datetime as dt
import threading
from typing import Any, Dict, Optional

from app import config


class SimulationDisabled(RuntimeError):
    """Raised when the harness tries to inject a scenario in production mode."""


# Reentrant: apply()/reset() call snapshot() while holding the guard.
_LOCK = threading.RLock()
_STATE: Dict[str, Any] = {
    "tide": None,
    "rainfall": None,
    "canal_backflow_mm": None,
    "upstream": "ok",
    "applied_at": None,
}


def _now_iso() -> str:
    return (
        dt.datetime.now(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def assert_enabled() -> None:
    if not config.SIMULATION_ENABLED:
        raise SimulationDisabled("synthetic surge injection is disabled")


def apply(payload: Dict[str, Any]) -> Dict[str, Any]:
    assert_enabled()
    tide = None
    rainfall = None

    if payload.get("water_level_m") is not None:
        tide = {
            "water_level_m": float(payload["water_level_m"]),
            "predicted_level_m": float(
                payload.get("predicted_level_m", float(payload["water_level_m"]) + 0.15)
            ),
            "station": "Cochin Port",
            "source": "synthetic-surge",
        }
    if payload.get("rainfall_24h_mm") is not None:
        rainfall = {
            "rainfall_24h_mm": float(payload["rainfall_24h_mm"]),
            "intensity_mm_per_hr": float(payload.get("intensity_mm_per_hr", 0.0)),
            "station": "Ernakulam",
            "source": "synthetic-surge",
        }

    backflow = payload.get("canal_backflow_mm")
    with _LOCK:
        _STATE["tide"] = tide
        _STATE["rainfall"] = rainfall
        _STATE["canal_backflow_mm"] = None if backflow is None else float(backflow)
        _STATE["upstream"] = payload.get("upstream", "ok")
        _STATE["applied_at"] = _now_iso()
        return snapshot()


def reset() -> Dict[str, Any]:
    with _LOCK:
        _STATE["tide"] = None
        _STATE["rainfall"] = None
        _STATE["canal_backflow_mm"] = None
        _STATE["upstream"] = "ok"
        _STATE["applied_at"] = None
        return snapshot()


def snapshot() -> Dict[str, Any]:
    with _LOCK:
        return {
            "tide": dict(_STATE["tide"]) if _STATE["tide"] else None,
            "rainfall": dict(_STATE["rainfall"]) if _STATE["rainfall"] else None,
            "canal_backflow_mm": _STATE["canal_backflow_mm"],
            "upstream": _STATE["upstream"],
            "applied_at": _STATE["applied_at"],
            "enabled": config.SIMULATION_ENABLED,
        }


def applied_at() -> Optional[str]:
    """Stable timestamp for the active synthetic scenario, if any."""
    return snapshot()["applied_at"]


def tide_override() -> Optional[Dict[str, Any]]:
    return snapshot()["tide"]


def rainfall_override() -> Optional[Dict[str, Any]]:
    return snapshot()["rainfall"]


def backflow_mm() -> float:
    value = snapshot()["canal_backflow_mm"]
    return 0.0 if value is None else float(value)


def upstream_mode() -> str:
    return str(snapshot()["upstream"])
