"""Predictive digital twin: 45-minute forward flood propagation.

The forecast reuses the canal physics already shipped for the sluice readout.
Each 5-minute frame projects the canal backpressure head onto chart nodes via
their canal proximity factors, and every frame carries propagation vectors
toward the neighbour whose depth is rising fastest.  The model is pure and
deterministic so the browser scrubber and the tests see identical frames.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional

from app.core import graph
from app.services import canal_service, hydro_service


def _canal_heads(curve: Mapping[str, Any]) -> Dict[int, float]:
    heads: Dict[int, float] = {}
    for canal in curve.get("canals", []):
        for point in canal.get("curve", []):
            heads[point["minute"]] = max(
                heads.get(point["minute"], 0.0), float(point.get("backpressure_m", 0.0))
            )
    return heads


def _vector_for(
    name: str,
    depth: int,
    current_depths: Mapping[str, int],
    next_depths: Mapping[str, int],
) -> Optional[Dict[str, Any]]:
    """Point at the neighbour whose own depth is rising fastest this step."""
    node = graph.NODES[name]
    best_name = None
    best_delta = 0
    for first, second, _minutes in graph.EDGES:
        if first == name:
            neighbour = second
        elif second == name:
            neighbour = first
        else:
            continue
        delta = int(next_depths.get(neighbour, 0)) - int(current_depths.get(neighbour, 0))
        if delta > best_delta:
            best_delta = delta
            best_name = neighbour
    if best_name is None:
        return None
    target = graph.NODES[best_name]
    return {
        "node": name,
        "to_node": best_name,
        "from": [round(node.lon, 6), round(node.lat, 6)],
        "to": [round(target.lon, 6), round(target.lat, 6)],
        "delta_mm": int(best_delta),
        "depth_mm": int(depth),
    }


def frames(
    tide_meta: Mapping[str, Any],
    rainfall_meta: Mapping[str, Any],
    *,
    backflow_mm: float = 0.0,
    waterlogging: Optional[Mapping[str, float]] = None,
    mesh_flood: Optional[Mapping[str, int]] = None,
    gauge_mm: Optional[Mapping[str, int]] = None,
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    curve = canal_service.compute(tide_meta, rainfall_meta, backflow_mm, now)
    heads = _canal_heads(curve)
    base_head = heads.get(0, 0.0)
    tide_current = float(tide_meta.get("water_level_m", 0.0))
    tide_rate = (
        float(tide_meta.get("predicted_level_m", tide_current)) - tide_current
    ) / 60.0
    rainfall = float(rainfall_meta.get("rainfall_24h_mm", 0.0))

    projections: List[Dict[str, Any]] = []
    for minute in range(0, curve.get("horizon_min", 45) + 1, curve.get("step_min", 5)):
        head_extra_mm = max(0.0, heads.get(minute, base_head) - base_head) * 1000.0
        depths = hydro_service.node_depths(
            tide_current + tide_rate * minute,
            rainfall,
            waterlogging,
            max(0.0, float(backflow_mm)) + head_extra_mm,
            mesh_flood,
            gauge_mm,
        )
        projections.append({"minute": minute, "depths": depths})

    frames_out: List[Dict[str, Any]] = []
    for index, frame in enumerate(projections):
        following = (
            projections[index + 1]["depths"]
            if index + 1 < len(projections)
            else frame["depths"]
        )
        vectors = [
            vector
            for name, depth in frame["depths"].items()
            if (vector := _vector_for(name, depth, frame["depths"], following)) is not None
        ]
        crest_node = max(frame["depths"], key=lambda name: frame["depths"][name])
        frames_out.append(
            {
                "minute": frame["minute"],
                "nodes": frame["depths"],
                "vectors": vectors,
                "crest": {
                    "node": crest_node,
                    "depth_mm": int(frame["depths"][crest_node]),
                },
                "canal_head_mm": round(heads.get(frame["minute"], base_head) * 1000.0, 1),
                "locked": any(
                    point["locked"]
                    for canal in curve["canals"]
                    for point in canal["curve"]
                    if point["minute"] == frame["minute"]
                ),
            }
        )

    peak_frame = max(frames_out, key=lambda item: item["crest"]["depth_mm"])
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "horizon_min": curve.get("horizon_min", 45),
        "step_min": curve.get("step_min", 5),
        "model": {
            "speed": "canal backpressure head projected by node proximity",
            "backflow_mm": round(max(0.0, float(backflow_mm)), 1),
            "rainfall_24h_mm": round(rainfall, 1),
            "tide_m": round(tide_current, 3),
            "tide_rate_m_per_min": round(tide_rate, 5),
            "sluice": curve.get("sluice"),
        },
        "frames": frames_out,
        "crest": {
            "node": peak_frame["crest"]["node"],
            "depth_mm": peak_frame["crest"]["depth_mm"],
            "minute": peak_frame["minute"],
        },
        "vectors_total": sum(len(frame["vectors"]) for frame in frames_out),
    }
