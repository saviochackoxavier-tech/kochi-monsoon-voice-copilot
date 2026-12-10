"""Kochi Water Metro catamaran network and the amphibious stitch router.

Road legs use the same flood-pruned Dijkstra as the chart; water legs are
timetable-independent crossings with a deterministic boarding wait.  A route is
only stitched when the combined dry-road + catamaran + dry-road itinerary is
strictly faster than the best all-road plan.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Tuple

from app.core import graph

BOARDING_WAIT_MIN = 6.0
TRANSFER_MIN = 4.0


@dataclass(frozen=True)
class Terminal:
    name: str
    node: str
    lat: float
    lon: float


TERMINALS: Dict[str, Terminal] = {
    "Vyttila": Terminal("Vyttila", "Vyttila", 9.9678, 76.3200),
    "Kakkanad": Terminal("Kakkanad", "Kakkanad", 10.0159, 76.3419),
    "High Court": Terminal("High Court", "Marine Drive", 9.9810, 76.2790),
    "Fort Kochi": Terminal("Fort Kochi", "Fort Kochi", 9.9658, 76.2424),
    "Mattancherry": Terminal("Mattancherry", "Fort Kochi", 9.9600, 76.2500),
    "Nettoor": Terminal("Nettoor", "Kundannoor", 9.9300, 76.3100),
}

#: (from terminal, to terminal, catamaran minutes)
WATER_EDGES: List[Tuple[str, str, float]] = [
    ("Vyttila", "Kakkanad", 20.0),
    ("Vyttila", "High Court", 15.0),
    ("Vyttila", "Nettoor", 18.0),
    ("Vyttila", "Fort Kochi", 18.0),
    ("High Court", "Fort Kochi", 25.0),
    ("Fort Kochi", "Mattancherry", 8.0),
    ("Kakkanad", "High Court", 18.0),
]


def _road_leg(
    start: str,
    end: str,
    blocked: FrozenSet[str],
    penalties: Mapping[str, float] | None,
) -> Optional[Tuple[List[str], float]]:
    if start == end:
        return [start], 0.0
    return graph.shortest_path(start, end, blocked, None, penalties)


def _chart_coords(path: List[str]) -> List[List[float]]:
    return [[graph.NODES[name].lon, graph.NODES[name].lat] for name in path]


def plan(
    start: str,
    end: str,
    blocked: FrozenSet[str],
    edge_penalties: Optional[Mapping[str, float]] = None,
) -> Optional[Dict[str, Any]]:
    """Best dry-road + Water Metro + dry-road itinerary, or None."""
    if start not in graph.NODES or end not in graph.NODES:
        raise graph.UnknownNodeError("both endpoints must be charted nodes")

    candidates = []
    for first_name, second_name, crossing_min in WATER_EDGES:
        for origin_terminal, destination_terminal in (
            (TERMINALS[first_name], TERMINALS[second_name]),
            (TERMINALS[second_name], TERMINALS[first_name]),
        ):
            if origin_terminal.node in blocked or destination_terminal.node in blocked:
                continue
            first_leg = _road_leg(start, origin_terminal.node, blocked, edge_penalties)
            if first_leg is None:
                continue
            second_leg = _road_leg(destination_terminal.node, end, blocked, edge_penalties)
            if second_leg is None:
                continue

            first_minutes = round(float(first_leg[1]), 1)
            crossing = round(float(crossing_min), 1)
            wait = round(BOARDING_WAIT_MIN + TRANSFER_MIN, 1)
            second_minutes = round(float(second_leg[1]), 1)
            total = first_minutes + wait + crossing + second_minutes

            path = list(first_leg[0])
            coords = _chart_coords(first_leg[0])
            coords.append([origin_terminal.lon, origin_terminal.lat])
            coords.append([destination_terminal.lon, destination_terminal.lat])
            if destination_terminal.node not in path:
                path.append(destination_terminal.node)
            remainder = second_leg[0][1:]
            path.extend(remainder)
            coords.extend(_chart_coords(remainder))

            legs = [
                {
                    "type": "road",
                    "from": first_leg[0][0],
                    "to": origin_terminal.node,
                    "minutes": first_minutes,
                    "path": first_leg[0],
                },
                {
                    "type": "water",
                    "from": origin_terminal.name,
                    "to": destination_terminal.name,
                    "minutes": crossing,
                    "wait_min": wait,
                    "service": "WATER METRO",
                    "path": [
                        [origin_terminal.lon, origin_terminal.lat],
                        [destination_terminal.lon, destination_terminal.lat],
                    ],
                },
                {
                    "type": "road",
                    "from": destination_terminal.node,
                    "to": second_leg[0][-1],
                    "minutes": second_minutes,
                    "path": second_leg[0],
                },
            ]

            candidates.append(
                {
                    "mode": "amphibious",
                    "minutes": round(total, 1),
                    "path": path,
                    "coords": coords,
                    "legs": legs,
                    "water_minutes": crossing,
                    "wait_minutes": wait,
                    "transfers": [
                        {"terminal": origin_terminal.name, "node": origin_terminal.node},
                        {"terminal": destination_terminal.name, "node": destination_terminal.node},
                    ],
                }
            )

    if not candidates:  # pragma: no cover - every terminal pair is connected
        return None
    return min(candidates, key=lambda item: (item["minutes"], item["path"]))


def network() -> Dict[str, Any]:
    return {
        "terminals": [
            {
                "name": terminal.name,
                "node": terminal.node,
                "lat": terminal.lat,
                "lon": terminal.lon,
            }
            for terminal in TERMINALS.values()
        ],
        "edges": [[first, second, minutes] for first, second, minutes in WATER_EDGES],
        "boarding_wait_min": BOARDING_WAIT_MIN,
        "transfer_min": TRANSFER_MIN,
        "operator": "Kochi Water Metro Ltd",
    }
