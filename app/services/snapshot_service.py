"""One compact payload that lets the PWA route entirely offline."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict

from sqlalchemy.orm import Session

from app import config
from app.core import graph, vehicles
from app.core import water as water_network
from app.services import (
    brief_service,
    canal_service,
    gauge_service,
    hydro_service,
    mesh_service,
    risk_service,
    scenario,
    waterlogging_service,
)


async def build(session: Session) -> Dict[str, Any]:
    tide, rain = await brief_service.readings()
    overlay = waterlogging_service.node_waterlogging(session)
    clusters = waterlogging_service.cluster_summary(session)
    issued = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )

    backflow = scenario.backflow_mm()
    depths = hydro_service.node_depths(
        float(tide["water_level_m"]),
        float(rain["rainfall_24h_mm"]),
        overlay,
        backflow,
        mesh_service.flood_mm(),
        gauge_service.overlay_mm(),
    )
    canals = canal_service.compute(tide, rain, backflow)

    return {
        "generated_at": issued,
        "tide": {
            "water_level_m": round(float(tide["water_level_m"]), 3),
            "predicted_level_m": round(float(tide.get("predicted_level_m", tide["water_level_m"])), 3),
            "station": tide.get("station", "Cochin Port"),
            "source": tide.get("source", "unknown"),
            "observed_at": tide.get("observed_at", issued),
            "degraded": bool(tide.get("degraded")),
        },
        "rainfall": {
            "rainfall_24h_mm": round(float(rain["rainfall_24h_mm"]), 2),
            "intensity_mm_per_hr": round(float(rain["intensity_mm_per_hr"]), 2),
            "station": rain.get("station", "Ernakulam"),
            "source": rain.get("source", "unknown"),
            "degraded": bool(rain.get("degraded")),
        },
        "thresholds": {
            "hazard": config.HAZARD_THRESHOLD,
            "impassable": config.IMPASSABLE_THRESHOLD,
        },
        "risk_model": dict(risk_service.RISK_MODEL),
        "graph": {
            "nodes": [
                {
                    "name": node.name,
                    "lat": node.lat,
                    "lon": node.lon,
                    "susceptibility": node.susceptibility,
                    "elevation_m": node.elevation_m,
                    "corridor": node.corridor,
                }
                for node in graph.NODES.values()
            ],
            "edges": [[a, b, minutes] for a, b, minutes in graph.EDGES],
            "aliases": dict(graph.ALIASES),
        },
        "waterlogging": {
            name: {
                "index": round(float(item["index"]), 4),
                "corroborations": item["corroborations"],
                "depth_class": item["depth_class"],
            }
            for name, item in overlay.items()
        },
        "pins": {
            "active_clusters": len(clusters),
            "confirmed_clusters": sum(1 for item in clusters if item["confirmed"]),
        },
        "vehicles": vehicles.table(),
        "water": water_network.network(),
        "canals": canals,
        "hydro": {
            "backflow_mm": round(backflow, 1),
            "datum_m": hydro_service.TIDE_DATUM_M,
            "depths_mm": depths,
            "clearance": {"scooter": 150, "hatchback": 220, "sedan": 260, "suv": 550},
        },
    }
