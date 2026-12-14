"""PDF incident log and WhatsApp text integrity."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import re
import zlib

from app.services import brief_service, risk_service, transit_service
from hazard_brief import pdf_generator, whatsapp_alert


def _pdf_text(payload: bytes) -> bytes:
    """Return the page content streams decoded (ReportLab uses A85 + Flate)."""
    chunks = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", payload, re.S):
        raw = match.group(1).strip(b"\r\n")
        candidates = [raw]
        if raw.endswith(b"~>"):
            try:
                candidates.append(base64.a85decode(raw, adobe=True))
            except ValueError:
                pass
        for candidate in candidates:
            try:
                chunks.append(zlib.decompress(candidate))
                break
            except zlib.error:
                continue
        else:
            chunks.append(raw)
    return b"\n".join(chunks)


def make_context() -> dict:
    tide = {
        "water_level_m": 1.4,
        "predicted_level_m": 1.55,
        "station": "Cochin Port",
        "source": "synthetic-surge",
        "degraded": False,
        "observed_at": "2026-06-01T03:00:00Z",
    }
    rainfall = {
        "rainfall_24h_mm": 288.5,
        "intensity_mm_per_hr": 120.0,
        "station": "Ernakulam",
        "source": "synthetic-surge",
        "degraded": False,
    }
    matrix = risk_service.build_matrix("Edappally", "Thevara", 1.4, 288.5, tide, rainfall)
    hazards = [
        f["properties"] for f in matrix["features"] if f["properties"]["kind"] == "hazard-vector"
    ]
    hazards.sort(key=lambda item: item["risk_index"], reverse=True)
    at = dt.datetime(2026, 6, 1, 7, 5, tzinfo=dt.timezone.utc)
    return {
        "brief_no": "KCH-20260601-0705",
        "issued_at": "2026-06-01T07:05:00Z",
        "origin": "Edappally",
        "destination": "Thevara",
        "tide": tide,
        "rainfall": rainfall,
        "summary": matrix["properties"]["summary"],
        "hazards": hazards,
        "transit": {
            "ksrtc": transit_service.ksrtc_schedule("Edappally", "Thevara", at),
            "watermetro": transit_service.watermetro_schedule("Edappally", "Thevara", at),
        },
        "helpline": "0484 242 0000",
    }


def test_pdf_is_single_page_a4() -> None:
    payload = pdf_generator.build_pdf(make_context())
    assert payload.startswith(b"%PDF-")
    assert b"%%EOF" in payload[-2048:]
    counts = [int(m.group(1)) for m in re.finditer(rb"/Count (\d+)", payload)]
    assert counts and max(counts) == 1
    page_objects = re.findall(rb"/Type\s*/Page[^s]", payload)
    assert len(page_objects) == 1


def test_pdf_carries_the_route_decision() -> None:
    payload = pdf_generator.build_pdf(make_context())
    text = _pdf_text(payload)
    assert b"KCH-20260601-0705" in text
    assert b"SOUTH RAILWAY STATION" in text
    assert b"MARITIME INCIDENT LOG" in text


def test_pdf_handles_empty_register() -> None:
    context = make_context()
    context["hazards"] = []
    context["transit"] = {"ksrtc": {"departures": []}, "watermetro": {"departures": []}}
    payload = pdf_generator.build_pdf(context)
    assert payload.startswith(b"%PDF-")


def test_whatsapp_brief_is_plain_ascii() -> None:
    text = whatsapp_alert.build_whatsapp_text(make_context())
    assert text.isascii()
    for char in ("*", "_", "~", "`", "#"):
        assert char not in text
    assert "KOCHI MONSOON ADVISORY" in text
    assert "EDAPPALLY TO THEVARA" in text
    assert "SEVERE" in text
    assert "KSRTC LOW FLOOR" in text
    assert "WATER METRO" in text
    assert "0484 242 0000" in text


def test_whatsapp_handles_missing_payloads() -> None:
    text = whatsapp_alert.build_whatsapp_text(
        {
            "origin": "Edappally",
            "destination": "Thevara",
            "summary": {"path": [], "level": "low"},
            "tide": {},
            "rainfall": {},
            "hazards": [],
            "transit": {"ksrtc": {}, "watermetro": {}},
        }
    )
    assert "NO CHARTED ROUTE" in text
    assert "NONE REPORTED ON CHARTED NODES" in text
    assert "TIMETABLES UNAVAILABLE, CALL CONTROL" in text


def test_brief_context_matches_the_chart_matrix(monkeypatch) -> None:
    tide = {
        "water_level_m": 1.26,
        "predicted_level_m": 1.40,
        "station": "Cochin Port",
        "source": "synthetic-surge",
        "degraded": False,
    }
    rainfall = {
        "rainfall_24h_mm": 96.0,
        "intensity_mm_per_hr": 18.0,
        "station": "Ernakulam",
        "source": "synthetic-surge",
        "degraded": False,
    }

    async def fake_readings(lat: float = 9.97, lon: float = 76.29):
        return tide, rainfall

    monkeypatch.setattr(brief_service, "readings", fake_readings)
    at = dt.datetime(2026, 6, 1, 7, 5, tzinfo=dt.timezone.utc)
    context = asyncio.run(
        brief_service.build_context(
            "Edappally",
            "Thevara",
            at,
            vehicle="scooter",
            amphibious=True,
            backflow_mm=340.0,
        )
    )
    matrix = risk_service.build_matrix(
        "Edappally",
        "Thevara",
        1.26,
        96.0,
        tide,
        rainfall,
        vehicle_id="scooter",
        amphibious=True,
        backflow_mm=340.0,
    )
    summary = matrix["properties"]["summary"]
    assert summary["advisory"] == "HYDRO-CLEARANCE DETOUR ACTIVE"
    assert context["summary"]["advisory"] == summary["advisory"]
    assert context["summary"]["path"] == summary["path"]
    assert context["summary"]["route_minutes"] == summary["route_minutes"]


def test_sanitize_strips_markdown_and_blank_runs() -> None:
    dirty = "**KOCHI**\n\n\n\n_surge_ `now` ~~soon~~\n"
    clean = whatsapp_alert.sanitize(dirty)
    assert clean == "KOCHI\n\nsurge now soon\n"
