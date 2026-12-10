"""Plain-text WhatsApp civic brief: ASCII only, no markdown syntax."""

from __future__ import annotations

import re
from typing import Any, Dict

MARKDOWN_CHARS = ("*", "_", "~", "`")

_COLLAPSE = re.compile(r"\n{3,}")
_SPACES = re.compile(r"[ \t]{2,}")


def sanitize(text: str) -> str:
    """Strip WhatsApp markdown tokens so the alert renders literally."""
    cleaned = text or ""
    for char in MARKDOWN_CHARS:
        cleaned = cleaned.replace(char, "")
    cleaned = cleaned.replace("#", "")
    cleaned = _SPACES.sub(" ", cleaned)
    return _COLLAPSE.sub("\n\n", cleaned).strip() + "\n"


def build_whatsapp_text(context: Dict[str, Any]) -> str:
    tide = context.get("tide", {})
    rainfall = context.get("rainfall", {})
    summary = context.get("summary", {})
    hazards = context.get("hazards", [])[:6]
    transit = context.get("transit", {})
    ksrtc = transit.get("ksrtc", {}).get("departures", [])[:2]
    metro = transit.get("watermetro", {}).get("departures", [])[:2]

    lines = [
        "KOCHI MONSOON ADVISORY",
        f"BRIEF {context.get('brief_no', 'KCH-00000000-0000')}",
        "----------------------------------------",
        f"ROUTE      : {str(context.get('origin', '')).upper()} TO {str(context.get('destination', '')).upper()}",
        f"ISSUED     : {context.get('issued_at', '')}",
        f"TIDE       : {float(tide.get('water_level_m', 0.0)):+.2f} m AT COCHIN PORT",
        f"RAINFALL   : {float(rainfall.get('rainfall_24h_mm', 0.0)):.1f} mm IN 24H",
        f"INTENSITY  : {float(rainfall.get('intensity_mm_per_hr', 0.0)):.1f} mm PER HOUR",
        f"SURGE CLASS: {str(summary.get('level', 'low')).upper()}",
        "----------------------------------------",
        "ADVISED ROUTE",
        " > ".join(summary.get("path", [])) or "NO CHARTED ROUTE",
        f"JOURNEY    : {summary.get('route_minutes', 0)} MIN (DIRECT {summary.get('direct_minutes', 0)} MIN)",
        f"ADVISORY   : {summary.get('advisory', '')}",
        "",
        "FLOODED NODES - DO NOT CROSS",
    ]

    if hazards:
        for hazard in hazards:
            lines.append(
                f"- {str(hazard.get('node', '')).upper()}: "
                f"INDEX {float(hazard.get('risk_index', 0.0)):.2f} "
                f"{str(hazard.get('risk_level', '')).upper()}"
            )
    else:
        lines.append("- NONE REPORTED ON CHARTED NODES")

    lines.extend(["", "FALLBACK TRANSIT"])
    for row in ksrtc:
        lines.append(f"- KSRTC LOW FLOOR {row.get('departure', '')} TO {row.get('arrival', '')}")
    for row in metro:
        lines.append(f"- WATER METRO {row.get('departure', '')} TO {row.get('arrival', '')}")
    if not ksrtc and not metro:
        lines.append("- TIMETABLES UNAVAILABLE, CALL CONTROL")

    lines.extend(
        [
            "",
            "----------------------------------------",
            f"CONTROL HELPLINE {context.get('helpline', '0484 242 0000')}",
            "REPORT WATERLOGGING VIA THE CIVIC CHART",
            "DO NOT CROSS SUBMERGED ROADS",
        ]
    )
    return sanitize("\n".join(lines))
