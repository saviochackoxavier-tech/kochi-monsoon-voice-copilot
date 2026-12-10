"""Hydro-clearance model: standing water depth versus vehicle wading limits.

Depths combine three independent sources, all in millimetres:

* tide-driven backwater above the 1.10 m drainage datum,
* rainfall pooling scaled by each charted node's susceptibility,
* confirmed crowdsourced waterlogging pressure,
* canal backflow injected by the hydraulic model or a QA scenario.

Only chart-level nodes are used.  A route is physically safe for a vehicle when
every node it traverses is at or below that vehicle's wading limit.
"""

from __future__ import annotations

from typing import Dict, Mapping, Optional

from app.core import graph
from app.core.vehicles import Vehicle

TIDE_DATUM_M = 1.10
TIDE_MM_PER_M = 250.0
RAIN_START_MM = 40.0
RAIN_MM_FACTOR = 0.35
WATERLOGGING_MM = 300.0
MAX_DEPTH_MM = 900

#: Fraction of a canal's backflow head that surfaces at each charted node.
CANAL_PROXIMITY: Dict[str, Dict[str, float]] = {
    "mullassery": {
        "MG Road": 1.0,
        "South Railway Station": 0.8,
        "Kaloor": 0.25,
    },
    "thevara-perandoor": {
        "Kundannoor": 0.75,
        "Thevara": 0.30,
        "Fort Kochi": 0.15,
    },
}

#: Strongest canal backflow coefficient touching each charted node.
CANAL_FACTORS: Dict[str, float] = {
    name: max(
        (catchments.get(name, 0.0) for catchments in CANAL_PROXIMITY.values()),
        default=0.0,
    )
    for name in graph.NODES
}


def node_depths(
    tide_m: float,
    rainfall_24h: float,
    waterlogging: Optional[Mapping[str, float]] = None,
    backflow_mm: float = 0.0,
    mesh_flood_mm: Optional[Mapping[str, int]] = None,
    gauge_mm: Optional[Mapping[str, int]] = None,
) -> Dict[str, int]:
    tide_mm = max(0.0, float(tide_m) - TIDE_DATUM_M) * TIDE_MM_PER_M
    rain_mm = max(0.0, float(rainfall_24h) - RAIN_START_MM) * RAIN_MM_FACTOR
    pressure = waterlogging or {}
    backflow = max(0.0, float(backflow_mm))
    relayed = mesh_flood_mm or {}
    gauged = gauge_mm or {}

    depths: Dict[str, int] = {}
    for name, node in graph.NODES.items():
        depth = (
            tide_mm
            + rain_mm * node.susceptibility
            + float(pressure.get(name, 0.0)) * WATERLOGGING_MM
            + backflow * CANAL_FACTORS[name]
            + float(relayed.get(name, 0.0))
            + float(gauged.get(name, 0.0))
        )
        depths[name] = int(round(min(MAX_DEPTH_MM, max(0.0, depth))))
    return depths


def over_limit(depths: Mapping[str, int], vehicle: Vehicle) -> frozenset:
    return frozenset(
        name for name, depth in depths.items() if int(depth) > vehicle.wading_mm
    )


def pruned_edges(depths: Mapping[str, int], vehicle: Vehicle) -> list:
    """Every charted edge whose wetter endpoint exceeds the wading limit."""
    wet_nodes = over_limit(depths, vehicle)
    return [
        [first, second]
        for first, second, _minutes in graph.EDGES
        if first in wet_nodes or second in wet_nodes
    ]


def describe(
    depths: Mapping[str, int],
    vehicle: Vehicle,
    path: Optional[list] = None,
) -> Dict[str, object]:
    path = list(path or [])
    path_max = max((int(depths.get(name, 0)) for name in path), default=0)
    margin = vehicle.wading_mm - path_max
    # An empty path is not a safe route; it is an unreachable one.
    safe = bool(path) and path_max <= vehicle.wading_mm
    return {
        "vehicle": vehicle.id,
        "label": vehicle.label,
        "wading_mm": vehicle.wading_mm,
        "battery": vehicle.battery,
        "path_max_depth_mm": path_max,
        "clearance_margin_mm": margin,
        "safe": bool(safe),
        "reachable": bool(path),
        "nodes": [
            {
                "node": name,
                "depth_mm": int(depths.get(name, 0)),
                "passable": int(depths.get(name, 0)) <= vehicle.wading_mm,
            }
            for name in graph.NODES
        ],
        "pruned_edges": pruned_edges(depths, vehicle),
    }
