"""Surge risk model and the GeoJSON routing matrix.

Loop 8 extends the matrix with three layers while keeping the original chart
output intact for clients that do not opt in:

* vehicle hydro-clearance pruning (node and edge wading limits),
* a 45-minute forward canal-backflow / sluice-lock physics curve,
* an amphibious dry-road + Water Metro stitch.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping

from app import config
from app.core import graph, vehicles
from app.core import water as water_network
from app.core.geo import clamp, feature_collection, line_feature, offset_point, point_feature
from app.services import canal_service, gauge_service, hydro_service, mesh_service

HAZARD_BEARING_DEG = 312.0
HAZARD_LENGTH_M = 260.0

#: Weights shared with the offline PWA engine so both compute the same index.
RISK_MODEL = {
    "susceptibility": 0.55,
    "tide": 0.28,
    "rain": 0.30,
    "tide_base_m": 0.60,
    "tide_span_m": 1.0,
    "rain_span_mm": 300.0,
    "tide_clamp": 1.2,
    "rain_clamp": 1.3,
    "waterlogging_factor": 6.0,
    "waterlogging_floor": 0.10,
    "hazard_bearing_deg": HAZARD_BEARING_DEG,
    "hazard_length_m": HAZARD_LENGTH_M,
}


def node_risk(node: graph.ChartNode, tide_m: float, rainfall_24h: float) -> float:
    model = RISK_MODEL
    tide_component = clamp(
        (float(tide_m) - model["tide_base_m"]) / model["tide_span_m"], 0.0, model["tide_clamp"]
    )
    rain_component = clamp(
        float(rainfall_24h) / model["rain_span_mm"], 0.0, model["rain_clamp"]
    )
    index = (
        model["susceptibility"] * node.susceptibility
        + model["tide"] * tide_component
        + model["rain"] * rain_component
    )
    return round(clamp(index, 0.0, 1.0), 4)


def risk_level(index: float) -> str:
    if index >= config.IMPASSABLE_THRESHOLD:
        return "severe"
    if index >= config.HAZARD_THRESHOLD:
        return "high"
    if index >= 0.50:
        return "moderate"
    return "low"


def risk_table(tide_m: float, rainfall_24h: float) -> Dict[str, float]:
    return {name: node_risk(node, tide_m, rainfall_24h) for name, node in graph.NODES.items()}


def _hazard_vector(node: graph.ChartNode, index: float) -> dict:
    tip_lat, tip_lon = offset_point(node.lat, node.lon, HAZARD_BEARING_DEG, HAZARD_LENGTH_M)
    return line_feature(
        [[round(node.lon, 6), round(node.lat, 6)], [round(tip_lon, 6), round(tip_lat, 6)]],
        {
            "kind": "hazard-vector",
            "node": node.name,
            "risk_index": index,
            "risk_level": risk_level(index),
            "corridor": node.corridor,
            "bearing_deg": HAZARD_BEARING_DEG,
            "length_m": HAZARD_LENGTH_M,
        },
    )


def waterlogging_penalties(waterlogging: Mapping[str, float] | None) -> Dict[str, float]:
    """Turn corroborated waterlogging pressure into per-edge multipliers.

    Only confirmed clusters reach this mapping, so a single unverified report
    can never steer a route.
    """
    if not waterlogging:
        return {}
    penalties: Dict[str, float] = {}
    for name, index in waterlogging.items():
        value = float(index)
        if value >= RISK_MODEL["waterlogging_floor"]:
            penalties[name] = round(
                1.0 + RISK_MODEL["waterlogging_factor"] * value * value, 3
            )
    return penalties


def build_matrix(
    origin: str,
    destination: str,
    tide_m: float,
    rainfall_24h: float,
    tide_meta: Mapping[str, Any] | None = None,
    rainfall_meta: Mapping[str, Any] | None = None,
    now: dt.datetime | None = None,
    waterlogging: Mapping[str, float] | None = None,
    vehicle_id: str = "any",
    amphibious: bool = False,
    backflow_mm: float = 0.0,
) -> dict:
    start = graph.resolve_node(origin)
    end = graph.resolve_node(destination)
    vehicle = vehicles.resolve_vehicle(vehicle_id)

    risks = risk_table(tide_m, rainfall_24h)
    penalties = waterlogging_penalties(waterlogging)
    depths = hydro_service.node_depths(
        tide_m,
        rainfall_24h,
        waterlogging,
        backflow_mm,
        mesh_service.flood_mm(),
        gauge_service.overlay_mm(),
    )
    clearance_blocked = hydro_service.over_limit(depths, vehicle)
    blocked = graph.blocked_nodes(risks, clearance_blocked)

    road_plan = graph.route(
        start.name,
        end.name,
        risks,
        edge_penalties=penalties,
        blocked_extra=clearance_blocked,
    )

    stitched = None
    if amphibious:
        stitched = water_network.plan(start.name, end.name, blocked, penalties)

    use_water = bool(
        stitched
        and (
            not road_plan["reachable"]
            or (road_plan["minutes"] is not None and stitched["minutes"] < road_plan["minutes"])
        )
    )

    if use_water:
        mode = "amphibious"
        chosen_path = stitched["path"]
        chosen_minutes = stitched["minutes"]
        chosen_coords = [[round(lon, 6), round(lat, 6)] for lon, lat in stitched["coords"]]
    else:
        mode = "road"
        chosen_path = road_plan["path"]
        chosen_minutes = road_plan["minutes"]
        chosen_coords = graph.coords(chosen_path)

    water_minutes = stitched["water_minutes"] if use_water else 0.0
    wait_minutes = stitched["wait_minutes"] if use_water else 0.0
    amphibious_legs = stitched["legs"] if use_water else []

    direct_path = road_plan["direct_path"]
    direct_minutes = road_plan["direct_minutes"]
    avoided = [name for name in direct_path if name in blocked]

    features: List[dict] = []
    for name, node in graph.NODES.items():
        index = risks[name]
        depth = depths[name]
        features.append(
            point_feature(
                node.lat,
                node.lon,
                {
                    "kind": "node",
                    "node": name,
                    "corridor": node.corridor,
                    "elevation_m": node.elevation_m,
                    "risk_index": index,
                    "risk_level": risk_level(index),
                    "hazard": index >= config.HAZARD_THRESHOLD,
                    "impassable": index >= config.IMPASSABLE_THRESHOLD,
                    "depth_mm": depth,
                    "wading_mm": vehicle.wading_mm,
                    "passable": depth <= vehicle.wading_mm,
                },
            )
        )

    hazards = [
        _hazard_vector(graph.NODES[name], risks[name])
        for name in graph.NODES
        if risks[name] >= config.HAZARD_THRESHOLD
    ]
    features.extend(hazards)

    if chosen_path:
        features.append(
            line_feature(
                chosen_coords,
                {
                    "kind": "route",
                    "label": "ADVISED",
                    "minutes": chosen_minutes,
                    "path": chosen_path,
                    "detour_active": bool(avoided) or mode == "amphibious",
                    "mode": mode,
                    "impassable": False,
                    "hazard": False,
                },
            )
        )

    transfers = []
    if use_water:
        for leg in stitched["legs"]:
            if leg["type"] != "water":
                continue
            features.append(
                line_feature(
                    leg["path"],
                    {
                        "kind": "water-leg",
                        "service": leg["service"],
                        "from": leg["from"],
                        "to": leg["to"],
                        "minutes": leg["minutes"],
                        "wait_min": leg["wait_min"],
                        "impassable": False,
                        "hazard": False,
                    },
                )
            )
        for transfer in stitched["transfers"]:
            terminal = water_network.TERMINALS[transfer["terminal"]]
            feature = point_feature(
                terminal.lat,
                terminal.lon,
                {
                    "kind": "transfer-node",
                    "terminal": terminal.name,
                    "node": terminal.node,
                    "service": "WATER METRO",
                },
            )
            features.append(feature)
            transfers.append(feature["properties"])

    if avoided:
        features.append(
            line_feature(
                graph.coords(direct_path),
                {
                    "kind": "direct",
                    "label": "DIRECT CORRIDOR FLOODED",
                    "minutes": direct_minutes,
                    "path": direct_path,
                    "impassable": True,
                    "hazard": True,
                },
            )
        )

    hydro = hydro_service.describe(depths, vehicle, chosen_path)
    hydro["canal_backflow_mm"] = round(max(0.0, float(backflow_mm)), 1)
    canal = canal_service.compute(
        tide_meta or {"water_level_m": tide_m},
        rainfall_meta or {"rainfall_24h_mm": rainfall_24h},
        backflow_mm,
        now,
    )

    clearance_avoided = [name for name in avoided if name in clearance_blocked]
    if not chosen_path:
        advisory = "NO WADING-SAFE CORRIDOR"
    elif mode == "amphibious":
        advisory = "AMPHIBIOUS PONTOON HOP ACTIVE"
    elif clearance_avoided:
        advisory = "HYDRO-CLEARANCE DETOUR ACTIVE"
    elif avoided:
        advisory = "SURGE DETOUR ACTIVE"
    else:
        advisory = "DIRECT CORRIDOR OPEN"

    issued = now or dt.datetime.now(dt.timezone.utc)
    summary = {
        "level": risk_level(risks[end.name]),
        "max_risk": max(risks.values()),
        "origin_risk": risks[start.name],
        "destination_risk": risks[end.name],
        "route_minutes": chosen_minutes,
        "direct_minutes": direct_minutes,
        "detour_minutes": (
            None
            if chosen_minutes is None
            else round(max(0.0, float(chosen_minutes) - direct_minutes), 1)
        ),
        "detour_active": bool(avoided) or mode == "amphibious",
        "avoided": avoided,
        "path": chosen_path,
        "advisory": advisory,
        "penalty_fallback": road_plan["penalty_fallback"],
        "hazard_nodes": [f["properties"]["node"] for f in hazards],
        "waterlogging_nodes": sorted(penalties),
        "waterlogging_detour": bool(penalties) and chosen_path != direct_path,
        "waterlogging_penalties": penalties,
        "mode": mode,
        "reachable": bool(chosen_path),
        "water_minutes": water_minutes,
        "wait_minutes": wait_minutes,
        "path_max_depth_mm": hydro["path_max_depth_mm"],
        "wading_mm": vehicle.wading_mm,
        "clearance_margin_mm": hydro["clearance_margin_mm"],
        "sluice_lock_in_min": canal["sluice"]["lock_in_min"],
        "canal_overflow_in_min": canal["sluice"]["overflow_in_min"],
    }

    return feature_collection(
        features,
        {
            "origin": start.name,
            "destination": end.name,
            "generated_at": issued.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "tide": dict(tide_meta or {"water_level_m": tide_m}),
            "rainfall": dict(rainfall_meta or {"rainfall_24h_mm": rainfall_24h}),
            "summary": summary,
            "vehicle": {
                "id": vehicle.id,
                "label": vehicle.label,
                "wading_mm": vehicle.wading_mm,
                "battery": vehicle.battery,
                "class": vehicle.class_name,
            },
            "hydro": hydro,
            "canal": canal,
            "sluice": canal["sluice"],
            "amphibious": {
                "enabled": bool(amphibious),
                "used": use_water,
                "legs": amphibious_legs,
                "water_minutes": water_minutes,
                "wait_minutes": wait_minutes,
                "transfers": transfers,
            },
            "thresholds": {
                "hazard": config.HAZARD_THRESHOLD,
                "impassable": config.IMPASSABLE_THRESHOLD,
            },
        },
    )
