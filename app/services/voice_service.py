"""Bilingual (English / Malayalam / Manglish) commute intent extraction.

The Gemini Live model is asked to call the tools declared here; when no API key
is configured the same parser and tools answer typed turns, so the voice
journey is complete and testable without the cloud model.
"""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from app import config, database
from app.core import graph, vehicles
from app.core import water as water_network
from app.services import (
    brief_service,
    gauge_service,
    hydro_service,
    mesh_service,
    risk_service,
    scenario,
    sonar_service,
    twin_service,
    waterlogging_service,
)

#: Canonical node -> surface forms (English, Manglish and Malayalam stems).
NODE_PHRASES: Dict[str, Tuple[str, ...]] = {
    "Edappally": ("edappally", "edapally", "എടപ്പള്ളി", "എടപ്പള്ളിയിൽ"),
    "Kaloor": ("kaloor", "കലൂർ", "കലൂരിൽ"),
    "MG Road": ("mg road", "m.g. road", "mgr", "എം.ജി. റോഡ്", "എംജി റോഡ്", "എം.ജി.റോഡ്"),
    "South Railway Station": (
        "south railway station",
        "south railway",
        "ernakulam south",
        "ദക്ഷിണ റെയിൽവേ",
        "സൗത്ത് റെയിൽവേ",
    ),
    "Marine Drive": (
        "marine drive",
        "high court",
        "മറൈൻ ഡ്രൈവ്",
        "മറൈൻ ഡ്രൈവ",
        "ഹൈക്കോടതി",
    ),
    "Thevara": ("thevara", "തേവര", "തേവരയിൽ"),
    "Vyttila": ("vyttila", "vytilla", "വൈറ്റില", "വൈറ്റിലയിൽ", "വൈറ്റിലയിൽനിന്ന്"),
    "Kundannoor": ("kundannoor", "kundanoor", "കുണ്ടന്നൂർ", "കുണ്ടന്നൂരിൽ"),
    "Fort Kochi": (
        "fort kochi",
        "fort cochin",
        "ഫോർട്ട് കൊച്ചി",
        "ഫോർട്ട് കൊച്ചിയിൽ",
        "ഫോർട്ട് കൊച്ചിയിലേക്ക്",
    ),
    "Kakkanad": ("kakkanad", "infopark", "കാക്കനാട്", "കാക്കനാട്ടിൽ"),
}

VEHICLE_PHRASES: Dict[str, Tuple[str, ...]] = {
    "scooter": ("scooter", "two wheeler", "two-wheeler", "bike", "2w", "ev", "സ്കൂട്ടർ", "ബൈക്ക്"),
    "hatchback": ("hatchback", "hatch", "ഹാച്ച്ബാക്ക്"),
    "sedan": ("sedan", "car", "കാർ", "സെഡാൻ"),
    "suv": ("suv", "jeep", "എസ്‌യുവി", "ജീപ്പ്"),
    "bus": ("bus", "ബസ്"),
}

ML_NAMES: Dict[str, str] = {
    "Edappally": "എടപ്പള്ളി",
    "Kaloor": "കലൂർ",
    "MG Road": "എം.ജി. റോഡ്",
    "South Railway Station": "ദക്ഷിണ റെയിൽവേ സ്റ്റേഷൻ",
    "Marine Drive": "മറൈൻ ഡ്രൈവ്",
    "Thevara": "തേവര",
    "Vyttila": "വൈറ്റില",
    "Kundannoor": "കുണ്ടന്നൂർ",
    "Fort Kochi": "ഫോർട്ട് കൊച്ചി",
    "Kakkanad": "കാക്കനാട്",
}

MANGLISH_MARKERS = ("ninnu", "ninnum", "vare", "vandi", "ethra", "minute", "engane", "pokan")
SONAR_WORDS = ("sonar", "submerged", "echo", "pothole", "manhole", "debris")
ROUTE_WORDS = ("route", "commute", "reach", "travel", "drive", "എങ്ങനെ", "പോക", "റൂട്ട്", "യാത്ര")
BRIEF_WORDS = ("brief", "hazard", "report", "ബ്രീഫ്", "റിപ്പോർട്ട്")
CLEARANCE_WORDS = (
    "clearance",
    "wading",
    "limit",
    "depth",
    "flood",
    "pass",
    "safe",
    "submerged",
    "വെള്ളം",
    "ആഴം",
    "പരിധി",
)

#: Gemini Live function declarations.  Uppercase type names are what the Live
#: API expects in ``tools[].functionDeclarations``.
VOICE_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "plot_commute_route",
        "description": (
            "Plot the flood-safe Kochi commute between two charted nodes and return "
            "minutes, mode, advisory plus Water Metro crossing and wait."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "origin": {"type": "STRING", "description": "Start chart node, e.g. Vyttila"},
                "destination": {"type": "STRING", "description": "End chart node, e.g. Fort Kochi"},
                "vehicle": {
                    "type": "STRING",
                    "description": "scooter, hatchback, sedan, suv or bus",
                },
            },
            "required": ["origin", "destination"],
        },
    },
    {
        "name": "vehicle_wading_limit",
        "description": "Report a vehicle's wading limit and which chart nodes are deeper right now.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "vehicle": {"type": "STRING", "description": "scooter, hatchback, sedan, suv or bus"}
            },
            "required": ["vehicle"],
        },
    },
    {
        "name": "civic_hazard_brief",
        "description": "Issue the civic hazard brief for a corridor: surge class, peak risk and advisories.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "origin": {"type": "STRING"},
                "destination": {"type": "STRING"},
            },
            "required": ["origin", "destination"],
        },
    },
    {
        "name": "gauge_water_height",
        "description": "Report the latest CCTV staff-gauge reading at a charted node.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"node": {"type": "STRING"}},
            "required": ["node"],
        },
    },
    {
        "name": "flood_forecast",
        "description": "Project the 45-minute flood crest and canal expansion for the chart.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"minutes": {"type": "NUMBER"}},
        },
    },
    {
        "name": "submerged_hazard",
        "description": "Report the latest sonar-flagged submerged obstacle, if any.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"node": {"type": "STRING"}},
        },
    },
]

TOOL_NAMES = tuple(tool["name"] for tool in VOICE_TOOLS)

_HELP_EN = (
    "Ask for a route, a wading limit or a hazard brief. For example: "
    "'Vyttila to Fort Kochi in a scooter'."
)
_HELP_ML = (
    "റൂട്ട്, വാഹന പരിധി അല്ലെങ്കിൽ ഹാസാർഡ് ബ്രീഫ് ചോദിക്കാം. ഉദാഹരണം: "
    "'വൈറ്റിലയിൽ നിന്ന് ഫോർട്ട് കൊച്ചിയിലേക്ക് സ്കൂട്ടർ'."
)
_HELP_MANGLISH = (
    "Route, wading limit allenkil hazard brief chodikkam. Example: "
    "'Vyttila ninnu Fort Kochi vare scooter'."
)

_LATENCIES: List[float] = []


def normalize(text: str) -> str:
    folded = unicodedata.normalize("NFC", str(text or "")).lower()
    folded = re.sub(r"[.,;:!?\"'()\[\]]", " ", folded)
    return re.sub(r"\s+", " ", folded).strip()


def detect_language(text: str) -> str:
    if re.search(r"[\u0d00-\u0d7f]", str(text or "")):
        return "ml"
    folded = normalize(text)
    if any(marker in folded for marker in MANGLISH_MARKERS):
        return "manglish"
    return "en"


def _mentions(text: str) -> List[Tuple[int, str]]:
    found: List[Tuple[int, str]] = []
    for node, phrases in NODE_PHRASES.items():
        for phrase in phrases:
            index = text.find(phrase)
            if index >= 0:
                found.append((index, node))
                break
    found.sort()
    return found


def _vehicle(text: str) -> Optional[str]:
    for vehicle_id, phrases in VEHICLE_PHRASES.items():
        if any(phrase in text for phrase in phrases):
            return vehicle_id
    return None


def parse_intent(text: str, *, default_vehicle: str = "suv") -> Dict[str, Any]:
    language = detect_language(text)
    folded = normalize(text)
    mentions = _mentions(folded)
    vehicle = _vehicle(folded) or default_vehicle

    wants_brief = any(word in folded for word in BRIEF_WORDS)
    wants_clearance = any(word in folded for word in CLEARANCE_WORDS)
    wants_sonar = any(word in folded for word in SONAR_WORDS)
    intent = "help"
    if len(mentions) >= 2:
        intent = "brief" if wants_brief else "route"
    elif wants_sonar:
        intent = "sonar"
    elif wants_clearance:
        intent = "clearance"
    elif wants_brief:
        intent = "brief"
    elif any(word in folded for word in ROUTE_WORDS):
        intent = "route"

    origin = mentions[0][1] if mentions else None
    destination = mentions[-1][1] if len(mentions) >= 2 else None
    return {
        "intent": intent,
        "language": language,
        "origin": origin,
        "destination": destination,
        "vehicle": vehicle,
        "nodes_heard": [node for _index, node in mentions],
        "text": str(text or "").strip(),
    }


def _pick_language(language: str) -> str:
    return language if language in {"ml", "manglish"} else "en"


def node_name(node: str, language: str) -> str:
    return ML_NAMES.get(node, node) if language == "ml" else node


def help_text(language: str) -> str:
    return {"ml": _HELP_ML, "manglish": _HELP_MANGLISH}.get(language, _HELP_EN)


def spoken(result: Dict[str, Any], language: str) -> str:
    language = _pick_language(language)
    intent = result.get("intent")
    if intent == "route":
        origin = node_name(result["origin"], language)
        destination = node_name(result["destination"], language)
        minutes = result["minutes"]
        label = result["vehicle_label"]
        if language == "ml":
            text = f"{origin}യിൽ നിന്ന് {destination}യിലേക്ക്, {label}. {minutes} മിനിറ്റ്."
            if result["mode"] == "amphibious":
                text += (
                    f" വാട്ടർ മെട്രോ {result['water_minutes']} മിനിറ്റ്, "
                    f"കാത്തിരിപ്പ് {result['wait_minutes']} മിനിറ്റ്."
                )
            elif not result["reachable"]:
                text = f"{origin}യിൽ നിന്ന് {destination}യിലേക്ക് സുരക്ഷിത വഴിയില്ല."
            return text
        if language == "manglish":
            text = f"{origin} ninnu {destination} vare, {label}. {minutes} minute."
            if result["mode"] == "amphibious":
                text += (
                    f" Water Metro {result['water_minutes']} minute, "
                    f"wait {result['wait_minutes']} minute."
                )
            elif not result["reachable"]:
                text = f"{origin} ninnu {destination} vare safe vazhi illa."
            return text
        text = f"{origin} to {destination}, {label}. {minutes} minutes."
        if result["mode"] == "amphibious":
            text += (
                f" Water Metro crossing {result['water_minutes']} minutes, "
                f"wait {result['wait_minutes']} minutes."
            )
        elif not result["reachable"]:
            text = f"No wading-safe corridor from {origin} to {destination}."
        return text
    if intent == "clearance":
        label = result["vehicle_label"]
        limit = result["wading_mm"]
        if language == "ml":
            return f"{label} പരിധി {limit} മില്ലിമീറ്റർ. {len(result['blocked'])} നോഡുകൾ ഇപ്പോൾ ആഴമേറിയതാണ്."
        if language == "manglish":
            return f"{label} limit {limit} millimetre. {len(result['blocked'])} node ippol deep aanu."
        return (
            f"{label} wading limit {limit} millimetres. "
            f"{len(result['blocked'])} chart nodes are deeper right now."
        )
    if intent == "brief":
        if language == "ml":
            return f"ഹാസാർഡ് ബ്രീഫ് {result['brief_no']}. സർജ് ക്ലാസ് {result['level']}."
        if language == "manglish":
            return f"Hazard brief {result['brief_no']}. Surge class {result['level']}."
        return f"Hazard brief {result['brief_no']}. Surge class {result['level']}."
    if intent == "sonar":
        if not result.get("flagged"):
            return "No submerged hazard has been flagged by sonar."
        return (
            f"Sonar echo at {result['node']}: {result['obstacle_type']} "
            f"{result['distance_m']} metres ahead."
        )
    return help_text(language)


async def _readings() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    return await brief_service.readings()


def _route_payload(matrix: Dict[str, Any], vehicle: Any) -> Dict[str, Any]:
    properties = matrix["properties"]
    summary = properties["summary"]
    return {
        "intent": "route",
        "origin": properties["origin"],
        "destination": properties["destination"],
        "vehicle": vehicle.id,
        "vehicle_label": vehicle.label,
        "minutes": summary["route_minutes"],
        "mode": summary["mode"],
        "reachable": summary["reachable"],
        "advisory": summary["advisory"],
        "path": summary["path"],
        "water_minutes": summary["water_minutes"],
        "wait_minutes": summary["wait_minutes"],
        "path_max_depth_mm": summary["path_max_depth_mm"],
        "wading_mm": summary["wading_mm"],
        "transfers": properties["amphibious"]["transfers"],
    }


async def run_tool(
    name: str,
    arguments: Dict[str, Any] | None = None,
    *,
    session: Any = None,
    vehicle: str = "suv",
) -> Dict[str, Any]:
    arguments = arguments or {}
    if name == "plot_commute_route":
        origin = str(arguments.get("origin") or "").strip()
        destination = str(arguments.get("destination") or "").strip()
        if not origin or not destination:
            raise ValueError("origin and destination are required")
        chosen = vehicles.resolve_vehicle(arguments.get("vehicle") or vehicle)
        tide, rain = await _readings()
        overlay = waterlogging_service.node_pressure(session, None) if session is not None else None
        matrix = risk_service.build_matrix(
            origin,
            destination,
            tide["water_level_m"],
            rain["rainfall_24h_mm"],
            tide,
            rain,
            waterlogging=overlay,
            vehicle_id=chosen.id,
            amphibious=True,
            backflow_mm=scenario.backflow_mm(),
        )
        payload = _route_payload(matrix, chosen)
        payload["tide_m"] = round(float(tide["water_level_m"]), 3)
        payload["rainfall_24h_mm"] = round(float(rain["rainfall_24h_mm"]), 1)
        return payload
    if name == "vehicle_wading_limit":
        chosen = vehicles.resolve_vehicle(arguments.get("vehicle") or vehicle)
        tide, rain = await _readings()
        depths = hydro_service.node_depths(
            tide["water_level_m"],
            rain["rainfall_24h_mm"],
            None,
            0.0,
            mesh_service.flood_mm(),
            gauge_service.overlay_mm(),
        )
        blocked = sorted(hydro_service.over_limit(depths, chosen))
        return {
            "intent": "clearance",
            "vehicle": chosen.id,
            "vehicle_label": chosen.label,
            "wading_mm": chosen.wading_mm,
            "blocked": blocked,
            "blocked_count": len(blocked),
        }
    if name == "civic_hazard_brief":
        origin = str(arguments.get("origin") or "").strip()
        destination = str(arguments.get("destination") or "").strip()
        if not origin or not destination:
            raise ValueError("origin and destination are required")
        overlay = waterlogging_service.node_pressure(session, None) if session is not None else None
        context = await brief_service.build_context(
            origin,
            destination,
            _now(),
            waterlogging=overlay,
            vehicle=str(arguments.get("vehicle") or vehicle),
            amphibious=True,
            backflow_mm=scenario.backflow_mm(),
        )
        return {
            "intent": "brief",
            "brief_no": context["brief_no"],
            "origin": context["origin"],
            "destination": context["destination"],
            "level": context["level"],
            "max_risk": context["max_risk"],
            "hazards": [item["node"] for item in context["hazards"][:3]],
            "summary": context["summary"],
        }
    if name == "gauge_water_height":
        node = graph.resolve_node(str(arguments.get("node") or "")).name
        reading = gauge_service.latest(session, node) if session is not None else None
        return {
            "intent": "gauge",
            "node": node,
            "depth_cm": reading["depth_cm"] if reading else None,
            "confidence": reading["confidence"] if reading else None,
            "observed_at": reading["observed_at"] if reading else None,
            "available": bool(reading),
        }
    if name == "flood_forecast":
        tide, rain = await _readings()
        forecast = twin_service.frames(
            tide,
            rain,
            backflow_mm=scenario.backflow_mm(),
            waterlogging=waterlogging_service.node_pressure(session, None) if session is not None else None,
            mesh_flood=mesh_service.flood_mm(),
            gauge_mm=gauge_service.overlay_mm(),
        )
        horizon = int(arguments.get("minutes") or forecast["horizon_min"])
        horizon = max(0, min(int(forecast["horizon_min"]), horizon))
        frame = max(
            (item for item in forecast["frames"] if item["minute"] <= horizon),
            key=lambda item: item["crest"]["depth_mm"],
        )
        return {
            "intent": "forecast",
            "minutes": horizon,
            "crest_node": frame["crest"]["node"],
            "crest_mm": frame["crest"]["depth_mm"],
            "crest_minute": frame["minute"],
            "locked": frame["locked"],
            "canal_head_mm": frame["canal_head_mm"],
        }
    if name == "submerged_hazard":
        last = sonar_service.status()["last"]
        wanted = arguments.get("node")
        if wanted:
            wanted = graph.resolve_node(str(wanted)).name
        if not last or not last.get("flagged") or (wanted and last.get("node") != wanted):
            return {
                "intent": "sonar",
                "flagged": False,
                "node": wanted,
                "obstacle_type": None,
            }
        return {
            "intent": "sonar",
            "flagged": True,
            "node": last.get("node"),
            "obstacle_type": last.get("obstacle_type"),
            "distance_m": last.get("distance_m"),
            "confidence": last.get("confidence"),
        }
    raise ValueError(f"unknown tool {name!r}")


def _now():
    import datetime as dt

    return dt.datetime.now(dt.timezone.utc)


async def execute_tool_call(
    name: str, arguments: Dict[str, Any] | None, *, vehicle: str = "suv"
) -> Dict[str, Any]:
    """Run one Gemini function call with a short-lived DB session."""
    with database.session_scope() as session:
        return await run_tool(name, arguments, session=session, vehicle=vehicle)


def record_latency(milliseconds: float) -> None:
    _LATENCIES.append(round(float(milliseconds), 1))
    del _LATENCIES[:-50]


def latency_stats() -> Dict[str, Any]:
    samples = sorted(_LATENCIES)
    if not samples:
        return {"samples": 0, "p50_ms": None, "max_ms": None, "budget_ms": config.VOICE_LATENCY_BUDGET_MS}
    p50 = samples[len(samples) // 2]
    return {
        "samples": len(samples),
        "p50_ms": p50,
        "max_ms": samples[-1],
        "budget_ms": config.VOICE_LATENCY_BUDGET_MS,
        "within_budget": p50 <= config.VOICE_LATENCY_BUDGET_MS,
    }


def status() -> Dict[str, Any]:
    return {
        "gemini_configured": bool(config.GEMINI_API_KEY),
        "model": config.GEMINI_LIVE_MODEL,
        "tools": list(TOOL_NAMES),
        "languages": ["en", "ml", "manglish"],
        "latency": latency_stats(),
        "raw_audio_stored": False,
        "water_terminals": [terminal.name for terminal in water_network.TERMINALS.values()],
        "chart_nodes": sorted(graph.NODES),
    }
