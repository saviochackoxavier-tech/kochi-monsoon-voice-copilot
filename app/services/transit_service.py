"""Deterministic KSRTC / Water Metro fallback timetables."""

from __future__ import annotations

import datetime as dt
import math
from typing import Dict, List

KSRTC = {
    "service": "KSRTC LOW FLOOR",
    "operator": "Kerala State Road Transport Corporation",
    "corridor": "Edappally Depot - Thevara",
    "first": "05:40",
    "interval_min": 20,
    "travel_min": 45,
    "departures_shown": 3,
}

WATER_METRO = {
    "service": "WATER METRO",
    "operator": "Kochi Water Metro Ltd",
    "corridor": "Thevara Terminal - Ernakulam Jetty",
    "first": "06:00",
    "interval_min": 30,
    "travel_min": 18,
    "departures_shown": 3,
}


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _clock(total_minutes: int) -> str:
    total_minutes %= 24 * 60
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def next_departures(
    at: dt.datetime,
    first: str,
    interval_min: int,
    travel_min: int,
    count: int = 3,
) -> List[Dict[str, object]]:
    now_minutes = at.hour * 60 + at.minute
    first_minutes = _minutes(first)
    if now_minutes <= first_minutes:
        departure = first_minutes
    else:
        step = math.ceil((now_minutes - first_minutes) / interval_min)
        departure = first_minutes + step * interval_min

    rows = []
    for service_index in range(count):
        dep = departure + service_index * interval_min
        rows.append(
            {
                "departure": _clock(dep),
                "arrival": _clock(dep + travel_min),
                "wait_min": dep - now_minutes,
                "vehicle": "electric-hybrid" if travel_min < 25 else "low-floor",
                "status": "FALLBACK TIMETABLE",
            }
        )
    return rows


def ksrtc_schedule(origin: str, destination: str, at: dt.datetime) -> dict:
    return {
        "service": KSRTC["service"],
        "operator": KSRTC["operator"],
        "corridor": KSRTC["corridor"],
        "origin": origin,
        "destination": destination,
        "generated_at": at.replace(microsecond=0).isoformat(),
        "departures": next_departures(
            at, KSRTC["first"], KSRTC["interval_min"], KSRTC["travel_min"], KSRTC["departures_shown"]
        ),
        "source": "static-fallback",
        "notes": "Fallback timetable - live KSRTC feed not configured",
    }


def watermetro_schedule(origin: str, destination: str, at: dt.datetime) -> dict:
    return {
        "service": WATER_METRO["service"],
        "operator": WATER_METRO["operator"],
        "corridor": WATER_METRO["corridor"],
        "origin": origin,
        "destination": destination,
        "generated_at": at.replace(microsecond=0).isoformat(),
        "departures": next_departures(
            at,
            WATER_METRO["first"],
            WATER_METRO["interval_min"],
            WATER_METRO["travel_min"],
            WATER_METRO["departures_shown"],
        ),
        "source": "static-fallback",
        "notes": "Fallback timetable - high tide may suspend jetty landings",
    }
