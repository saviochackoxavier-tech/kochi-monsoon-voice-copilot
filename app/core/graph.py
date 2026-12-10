"""Static Kochi road chart and the flood-aware shortest-path router."""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Mapping, Optional, Tuple

from app import config


class UnknownNodeError(KeyError):
    """Raised when a commuter names a node that is not on the chart."""


@dataclass(frozen=True)
class ChartNode:
    name: str
    lat: float
    lon: float
    susceptibility: float
    elevation_m: float
    corridor: str


NODES: Dict[str, ChartNode] = {
    n.name: n
    for n in (
        ChartNode("Edappally", 10.0261, 76.3080, 0.40, 4.2, "NH-66 NORTH"),
        ChartNode("Kaloor", 9.9975, 76.2913, 0.55, 2.8, "KALOOR JUNCTION"),
        ChartNode("MG Road", 9.9723, 76.2859, 0.88, 1.4, "MG ROAD"),
        ChartNode("South Railway Station", 9.9680, 76.2890, 0.86, 1.2, "SOUTH STATION"),
        ChartNode("Marine Drive", 9.9810, 76.2790, 0.30, 2.1, "BACKWATER PROMENADE"),
        ChartNode("Thevara", 9.9420, 76.2890, 0.36, 2.6, "THEVARA JUNCTION"),
        ChartNode("Vyttila", 9.9678, 76.3200, 0.66, 2.0, "VYTTILA HUB"),
        ChartNode("Kundannoor", 9.9580, 76.3150, 0.48, 3.1, "KUNDANNOOR"),
        ChartNode("Fort Kochi", 9.9658, 76.2424, 0.25, 1.8, "FORT KOCHI JETTY"),
        ChartNode("Kakkanad", 10.0159, 76.3419, 0.42, 3.8, "KAKKANAD INFOPARK"),
    )
}

# name: (a, b, free-flow minutes)
EDGES: List[Tuple[str, str, float]] = [
    ("Edappally", "Kaloor", 9.0),
    ("Kaloor", "MG Road", 5.0),
    ("MG Road", "South Railway Station", 3.0),
    ("South Railway Station", "Thevara", 8.0),
    ("Kaloor", "Marine Drive", 8.0),
    ("Marine Drive", "Thevara", 12.0),
    # Longer harbour-hub detour: never the direct corridor under calm water.
    ("Edappally", "Vyttila", 9.0),
    ("Vyttila", "Kundannoor", 8.0),
    ("Kundannoor", "Thevara", 10.0),
    ("Marine Drive", "Fort Kochi", 14.0),
    ("Thevara", "Fort Kochi", 11.0),
    # Eastern Infopark corridor: never the direct Edappally-Thevara route.
    ("Edappally", "Kakkanad", 14.0),
    ("Kakkanad", "Vyttila", 12.0),
]

ALIASES: Dict[str, str] = {
    "edappally": "Edappally",
    "edapally": "Edappally",
    "kaloor": "Kaloor",
    "mg road": "MG Road",
    "m.g. road": "MG Road",
    "mgr": "MG Road",
    "south": "South Railway Station",
    "south railway": "South Railway Station",
    "south railway station": "South Railway Station",
    "ernakulam south": "South Railway Station",
    "marine drive": "Marine Drive",
    "thevara": "Thevara",
    "vyttila": "Vyttila",
    "kundannoor": "Kundannoor",
    "fort kochi": "Fort Kochi",
    "kakkanad": "Kakkanad",
    "infopark": "Kakkanad",
}

_ADJ: Dict[str, List[Tuple[str, float]]] = {name: [] for name in NODES}
for _a, _b, _w in EDGES:
    _ADJ[_a].append((_b, _w))
    _ADJ[_b].append((_a, _w))


def resolve_node(name: object) -> ChartNode:
    if not isinstance(name, str) or not name.strip():
        raise UnknownNodeError("node name is required")
    key = " ".join(name.strip().lower().split())
    canonical = ALIASES.get(key)
    if canonical is None:
        for node_name in NODES:
            if node_name.lower() == key:
                canonical = node_name
                break
    if canonical is None:
        raise UnknownNodeError(f"{name!r} is not a charted node")
    return NODES[canonical]


def shortest_path(
    start: str,
    end: str,
    blocked: FrozenSet[str] = frozenset(),
    risks: Optional[Mapping[str, float]] = None,
    edge_penalties: Optional[Mapping[str, float]] = None,
) -> Optional[Tuple[List[str], float]]:
    """Dijkstra over free-flow minutes with optional per-node risk penalties.

    ``edge_penalties`` maps an arrival node to a multiplier applied to every
    edge entering it, which is how corroborated crowdsourced flooding slows a
    corridor without making it impassable.
    """
    if start not in NODES or end not in NODES:
        raise UnknownNodeError("both endpoints must be charted nodes")
    if start == end:
        return [start], 0.0

    dist: Dict[str, float] = {start: 0.0}
    previous: Dict[str, str] = {}
    queue: List[Tuple[float, str]] = [(0.0, start)]
    settled: set = set()

    while queue:
        cost, node = heapq.heappop(queue)
        if node in settled:
            continue
        settled.add(node)
        if node == end:
            break
        for neighbour, minutes in _ADJ[node]:
            if neighbour in blocked:
                continue
            factor = 1.0
            if risks is not None:
                factor += 6.0 * float(risks.get(neighbour, 0.0)) ** 2
            if edge_penalties:
                factor *= max(1.0, float(edge_penalties.get(neighbour, 1.0)))
            candidate = cost + minutes * factor
            if candidate < dist.get(neighbour, float("inf")):
                dist[neighbour] = candidate
                previous[neighbour] = node
                heapq.heappush(queue, (candidate, neighbour))

    if end not in dist:
        return None

    path = [end]
    while path[-1] != start:
        path.append(previous[path[-1]])
    path.reverse()
    return path, round(dist[end], 2)


def blocked_nodes(
    risks: Mapping[str, float], extra: FrozenSet[str] = frozenset()
) -> FrozenSet[str]:
    """Surge-impassable nodes plus a caller-supplied hard prune."""
    risk_blocked = {
        name for name, value in risks.items() if value >= config.IMPASSABLE_THRESHOLD
    }
    return frozenset(risk_blocked | set(extra))


def route(
    start: str,
    end: str,
    risks: Mapping[str, float],
    edge_penalties: Optional[Mapping[str, float]] = None,
    blocked_extra: FrozenSet[str] = frozenset(),
) -> dict:
    """Plan a route avoiding surge-impassable and vehicle-incompatible nodes.

    ``blocked_extra`` carries the vehicle hydro-clearance prune.  It is a hard
    constraint: the penalty fallback may re-admit surge risk, but it never sends
    a low-clearance vehicle through water deeper than its wading limit.
    """
    blocked = blocked_nodes(risks, blocked_extra)
    direct = shortest_path(start, end)
    direct_path, direct_minutes = direct if direct else ([start, end], 0.0)

    planned = shortest_path(start, end, blocked, edge_penalties=edge_penalties)
    fallback_used = False
    if planned is None:
        planned = shortest_path(start, end, blocked_extra, risks, edge_penalties)
        fallback_used = True

    if planned is None:
        path: List[str] = []
        minutes: Optional[float] = None
    else:
        path, minutes = planned

    avoided = [name for name in direct_path if name in blocked]
    return {
        "path": path,
        "minutes": None if minutes is None else round(minutes, 1),
        "direct_path": direct_path,
        "direct_minutes": round(direct_minutes, 1),
        "avoided": avoided,
        "blocked": sorted(blocked),
        "detour_active": bool(avoided),
        "penalty_fallback": fallback_used,
        "edge_penalties": dict(edge_penalties or {}),
        "reachable": bool(path),
    }


def coords(path: List[str]) -> List[List[float]]:
    return [[round(NODES[name].lon, 6), round(NODES[name].lat, 6)] for name in path]
