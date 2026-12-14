"""Shared assembly of the civic hazard brief context (PDF, WhatsApp, alerts)."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional

from app import config
from app.services import rainfall_service, risk_service, tide_service, transit_service


async def readings(lat: float = 9.97, lon: float = 76.29) -> tuple[Dict[str, Any], Dict[str, Any]]:
    results = await asyncio.gather(
        tide_service.current_reading(),
        rainfall_service.current_reading(lat, lon),
        return_exceptions=True,
    )
    tide = results[0] if isinstance(results[0], dict) else tide_service.cached_reading()
    rain = results[1] if isinstance(results[1], dict) else rainfall_service.cached_reading()
    return tide, rain


async def build_context(
    origin: str,
    destination: str,
    at: dt.datetime,
    *,
    waterlogging: Optional[Mapping[str, float]] = None,
    vehicle: str = "any",
    amphibious: bool = False,
    backflow_mm: float = 0.0,
) -> Dict[str, Any]:
    tide, rain = await readings()
    # The chart computes its route with a vehicle, the amphibious stitch and the
    # live canal backflow.  The brief must pass the same three inputs, or the
    # PDF can say "direct" while the chart draws a hydro-clearance detour.
    matrix = risk_service.build_matrix(
        origin,
        destination,
        tide["water_level_m"],
        rain["rainfall_24h_mm"],
        tide,
        rain,
        waterlogging=waterlogging,
        vehicle_id=vehicle,
        amphibious=amphibious,
        backflow_mm=backflow_mm,
    )
    properties = matrix["properties"]
    summary = properties["summary"]
    hazards = [
        feature["properties"]
        for feature in matrix["features"]
        if feature["properties"].get("kind") == "hazard-vector"
    ]
    hazards.sort(key=lambda item: item["risk_index"], reverse=True)

    ksrtc = transit_service.ksrtc_schedule(properties["origin"], properties["destination"], at)
    metro = transit_service.watermetro_schedule(properties["origin"], properties["destination"], at)
    # Issue the brief for the queried instant, not the wall clock: identical
    # requests must produce byte-identical briefs (WhatsApp preview == API).
    issued = at if at.tzinfo is not None else at.replace(tzinfo=dt.timezone.utc)
    issued = issued.astimezone(dt.timezone.utc).replace(microsecond=0)

    return {
        "brief_no": "KCH-" + issued.strftime("%Y%m%d-%H%M"),
        "issued_at": issued.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "origin": properties["origin"],
        "destination": properties["destination"],
        "tide": tide,
        "rainfall": rain,
        "summary": summary,
        "max_risk": summary["max_risk"],
        "level": summary["level"],
        "hazards": hazards,
        "transit": {"ksrtc": ksrtc, "watermetro": metro},
        "helpline": config.HELPLINE,
    }
