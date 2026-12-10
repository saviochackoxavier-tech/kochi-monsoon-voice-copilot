"""Deterministic judge demo: a 90-second monsoon crisis walkthrough.

The script is a pure constant so a recorded run is reproducible.  Each step
that changes the chart has a server effect applied only when the browser asks
for that step, and every applied value is flagged synthetic.  Nothing here is
scheduled by the server: the browser owns the clock, so a stalled tab slows the
walkthrough instead of desynchronising it.
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app import config
from app.services import gauge_service, scenario

#: Ground truth for the demo gauge reading, in centimetres.
DEMO_GAUGE = {"feed_id": "mullassery-sluice", "water_depth_cm": 24.0, "confidence": 0.97}

SCRIPT: List[Dict[str, Any]] = [
    {
        "at_ms": 0,
        "id": "boot",
        "title": "MONSOON CRISIS · CHART 0484",
        "subtitle": "Edappally to Thevara on an EV scooter. Edge weights load from the live chart.",
        "action": "open",
        "server": False,
    },
    {
        "at_ms": 7000,
        "id": "vehicle",
        "title": "EV SCOOTER · 150 MM WADING LIMIT",
        "subtitle": "The strictest vehicle in the fleet sets the safety bar.",
        "action": "vehicle",
        "payload": {"vehicle": "scooter"},
        "server": False,
    },
    {
        "at_ms": 16000,
        "id": "backflow",
        "title": "MULLASSERY CANAL BACKFLOW · TIDE 1.26 M",
        "subtitle": "Sluice gates hold. Canal head rises 340 mm and pushes into MG Road.",
        "action": "backflow",
        "server": True,
    },
    {
        "at_ms": 30000,
        "id": "gauge",
        "title": "CCTV STAFF GAUGE · MG ROAD · 24 CM",
        "subtitle": "Gemini Vision reads the painted gauge. 240 mm now sits above the scooter limit.",
        "action": "gauge",
        "server": True,
    },
    {
        "at_ms": 44000,
        "id": "reroute",
        "title": "HYDRO-CLEARANCE DETOUR ACTIVE",
        "subtitle": "The chart drops MG Road and re-plots the corridor through the backwater edge.",
        "action": "route",
        "payload": {"origin": "Edappally", "destination": "Thevara"},
        "server": False,
    },
    {
        "at_ms": 58000,
        "id": "metro",
        "title": "FALLBACK TIMETABLES · KSRTC + WATER METRO",
        "subtitle": "The detour drawer carries both timetables and the printed Water Metro wait.",
        "action": "metro",
        "server": False,
    },
    {
        "at_ms": 70000,
        "id": "twin",
        "title": "DIGITAL TWIN · NEXT 45 MINUTES",
        "subtitle": "Scrub forward: the crest propagates toward the neighbour rising fastest.",
        "action": "twin",
        "server": False,
    },
    {
        "at_ms": 80000,
        "id": "brief",
        "title": "CIVIC BRIEF · PDF + WHATSAPP",
        "subtitle": "The same snapshot leaves as a printable log and a one-message alert.",
        "action": "brief",
        "server": False,
    },
    {
        "at_ms": 87000,
        "id": "end",
        "title": "WALKTHROUGH COMPLETE",
        "subtitle": "Detour, twin crest and civic brief all left from one deterministic chart state.",
        "action": "end",
        "server": False,
    },
]

_STATE: Dict[str, Any] = {"started_at": None, "runs": 0, "last_step": None}
_STEP_INDEX = {step["id"]: step for step in SCRIPT}


class DemoUnavailable(RuntimeError):
    """The judge demo is not enabled on this deployment."""


def _now() -> str:
    return (
        dt.datetime.now(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def script() -> Dict[str, Any]:
    speed = config.DEMO_SPEED
    steps = [dict(step, at_ms=int(round(step["at_ms"] * speed))) for step in SCRIPT]
    return {
        "duration_ms": int(round(config.DEMO_SECONDS * 1000 * speed)),
        "speed": speed,
        "steps": steps,
        "synthetic": True,
        "deterministic": True,
        "notice": "Demo steps inject synthetic canal and gauge values. Every such step is labelled.",
    }


def start(session: Optional[Session] = None) -> Dict[str, Any]:
    """Reset the demo scenario and return the script the browser will run."""
    if not config.DEMO_ENABLED:
        raise DemoUnavailable("judge demo is not enabled (set KOCHI_DEMO=1)")
    # Start from the same canal baseline every run so two recordings look
    # identical.  Gauge rows are append-only: the demo never deletes readings.
    scenario.reset()
    _STATE.update({"started_at": time.time(), "runs": int(_STATE.get("runs") or 0) + 1, "last_step": None})
    payload = script()
    payload.update({"armed": True, "started_at": _now(), "gauge": dict(DEMO_GAUGE)})
    return payload


def apply_step(session: Session, step_id: str) -> Dict[str, Any]:
    """Apply the one server-side effect of a step, if it has one."""
    if not config.DEMO_ENABLED:
        raise DemoUnavailable("judge demo is not enabled (set KOCHI_DEMO=1)")
    step = _STEP_INDEX.get(step_id)
    if step is None:
        raise DemoUnavailable(f"unknown demo step {step_id!r}")
    applied: Dict[str, Any] = {}
    if step_id == "backflow":
        applied = scenario.apply(
            {
                "water_level_m": 1.26,
                "predicted_level_m": 1.40,
                "rainfall_24h_mm": 96.0,
                "intensity_mm_per_hr": 18.0,
                "canal_backflow_mm": 340.0,
            }
        )
    elif step_id == "gauge":
        feed = gauge_service.feed_by_id(DEMO_GAUGE["feed_id"])
        if feed is None:
            raise DemoUnavailable(f"demo feed {DEMO_GAUGE['feed_id']!r} is not registered")
        applied = gauge_service.ingest(
            session,
            feed,
            DEMO_GAUGE["water_depth_cm"],
            DEMO_GAUGE["confidence"],
            source="demo-gauge",
        )
    _STATE["last_step"] = step_id
    return {
        "step": step_id,
        "applied": applied,
        "synthetic": True,
        "at": _now(),
    }


def state() -> Dict[str, Any]:
    return {
        "enabled": config.DEMO_ENABLED,
        "duration_ms": config.DEMO_SECONDS * 1000,
        "steps": len(SCRIPT),
        "started_at": _STATE.get("started_at"),
        "runs": _STATE.get("runs", 0),
        "last_step": _STATE.get("last_step"),
    }


def reset() -> None:
    _STATE.update({"started_at": None, "last_step": None})
