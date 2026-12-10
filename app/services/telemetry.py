"""Anonymized corridor bottleneck telemetry for KMC / DDMA dashboards.

Only chart-level facts are persisted: hour bucket, charted origin/destination,
the advised path, risk class and trip minutes.  No client address, callsign,
photo, position or session identifier ever reaches this table, and exports
suppress any group with fewer than ``TELEMETRY_K`` queries.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from typing import Any, Dict, Iterable, List, Tuple

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app import config
from app.core import graph
from app.core.geo import feature_collection, line_feature
from app.models import CorridorObservation

_RANK = {"low": 0, "moderate": 1, "high": 2, "severe": 3}

#: The only property keys allowed out of this module.
EXPORT_FIELDS = (
    "corridor",
    "origin",
    "destination",
    "path",
    "queries",
    "risk_level",
    "detour_share",
    "avg_minutes",
    "window_hours",
)


def _hour_bucket(now: dt.datetime | None = None) -> str:
    stamp = now or dt.datetime.utcnow()
    return stamp.strftime("%Y-%m-%dT%H")


def record_matrix(session: Session, matrix: Dict[str, Any], now: dt.datetime | None = None) -> None:
    """Increment the anonymized aggregate for one routed query."""
    properties = matrix.get("properties") or {}
    summary = properties.get("summary") or {}
    path = summary.get("path") or []
    origin = properties.get("origin")
    destination = properties.get("destination")
    if not path or not origin or not destination:
        return

    values = {
        "hour_bucket": _hour_bucket(now),
        "origin": str(origin)[:64],
        "destination": str(destination)[:64],
        "path_key": ">".join(str(name) for name in path)[:512],
        "risk_level": str(summary.get("level") or "low")[:16],
        "detour": bool(summary.get("detour_active") or summary.get("waterlogging_detour")),
        "minutes": float(summary.get("route_minutes") or 0.0),
        "queries": 1,
    }
    statement = sqlite_insert(CorridorObservation).values(**values)
    statement = statement.on_conflict_do_update(
        index_elements=[
            CorridorObservation.hour_bucket,
            CorridorObservation.origin,
            CorridorObservation.destination,
            CorridorObservation.path_key,
            CorridorObservation.risk_level,
            CorridorObservation.detour,
        ],
        set_={"queries": CorridorObservation.__table__.c.queries + 1},
    )
    session.execute(statement)
    session.commit()


def aggregate(
    session: Session,
    window_hours: int = 24,
    now: dt.datetime | None = None,
    k: int | None = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Aggregate observations, suppressing groups below k-anonymity."""
    minimum = int(k if k is not None else config.TELEMETRY_K)
    end = now or dt.datetime.utcnow()
    cutoff = (end - dt.timedelta(hours=max(1, int(window_hours)))).strftime("%Y-%m-%dT%H")
    rows = session.execute(
        select(CorridorObservation).where(CorridorObservation.hour_bucket >= cutoff)
    ).scalars()

    groups: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for row in rows:
        key = (row.origin, row.destination, row.path_key)
        bucket = groups.setdefault(
            key,
            {
                "origin": row.origin,
                "destination": row.destination,
                "path": row.path_key.split(">"),
                "queries": 0,
                "detour_queries": 0,
                "minutes_total": 0.0,
                "risk_level": "low",
                "risk_rank": -1,
            },
        )
        count = int(row.queries or 0)
        bucket["queries"] += count
        bucket["minutes_total"] += float(row.minutes or 0.0) * count
        if row.detour:
            bucket["detour_queries"] += count
        rank = _RANK.get(str(row.risk_level).lower(), 0)
        if rank > bucket["risk_rank"]:
            bucket["risk_rank"] = rank
            bucket["risk_level"] = str(row.risk_level).lower()

    items: List[Dict[str, Any]] = []
    suppressed = 0
    for bucket in groups.values():
        if bucket["queries"] < minimum:
            suppressed += 1
            continue
        queries = bucket["queries"]
        items.append(
            {
                "corridor": f"{bucket['origin']}\u2013{bucket['destination']}",
                "origin": bucket["origin"],
                "destination": bucket["destination"],
                "path": bucket["path"],
                "queries": queries,
                "risk_level": bucket["risk_level"],
                "detour_share": round(bucket["detour_queries"] / queries, 3),
                "avg_minutes": round(bucket["minutes_total"] / queries, 1),
                "window_hours": int(window_hours),
            }
        )
    items.sort(key=lambda item: (-item["queries"], item["corridor"]))
    return items, suppressed


def to_geojson(
    items: Iterable[Dict[str, Any]],
    window_hours: int,
    suppressed: int,
    now: dt.datetime | None = None,
) -> Dict[str, Any]:
    features = []
    for item in items:
        coordinates = [
            [round(graph.NODES[name].lon, 6), round(graph.NODES[name].lat, 6)]
            for name in item["path"]
            if name in graph.NODES
        ]
        if len(coordinates) < 2:
            continue  # pragma: no cover - every advised path has an edge
        features.append(
            line_feature(
                coordinates,
                {**item, "path_label": " > ".join(item["path"])},
            )
        )
    issued = (now or dt.datetime.utcnow()).replace(microsecond=0).isoformat() + "Z"
    return feature_collection(
        features,
        {
            "generated_at": issued,
            "window_hours": int(window_hours),
            "k_anonymity": int(config.TELEMETRY_K),
            "suppressed_groups": suppressed,
            "coordinate_basis": "charted node centres - never commuter positions",
            "source": "kochi-commute-forecaster",
            "pii": "none",
        },
    )


def to_csv(items: Iterable[Dict[str, Any]], window_hours: int) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "corridor",
            "origin",
            "destination",
            "path",
            "queries",
            "risk_level",
            "detour_share",
            "avg_minutes",
            "window_hours",
        ]
    )
    for item in items:
        writer.writerow(
            [
                item["corridor"],
                item["origin"],
                item["destination"],
                " > ".join(item["path"]),
                item["queries"],
                item["risk_level"],
                item["detour_share"],
                item["avg_minutes"],
                int(window_hours),
            ]
        )
    return buffer.getvalue()
