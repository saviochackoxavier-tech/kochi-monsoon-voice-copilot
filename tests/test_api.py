"""HTTP contract tests for the FastAPI surface."""

from __future__ import annotations

import re

import pytest

EXTREME = {
    "water_level_m": 1.4,
    "predicted_level_m": 1.55,
    "rainfall_24h_mm": 288.5,
    "intensity_mm_per_hr": 120.0,
}


def inject(client, payload=None) -> dict:
    response = client.post("/api/v1/sim/scenario", json=payload or EXTREME)
    assert response.status_code == 200, response.text
    return response.json()


def test_health(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_chart_is_served(client) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "KOCHI MARITIME COMMUTE FORECASTER" in response.text
    assert "manifest.webmanifest" in response.text
    assert "/engine.js" in response.text
    assert "/offline.js" in response.text


def test_static_assets_are_served(client) -> None:
    assert client.get("/styles.css").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/engine.js").status_code == 200
    assert client.get("/offline.js").status_code == 200
    assert client.get("/vendor/leaflet.js").status_code == 200
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/icons/icon-192.png").status_code == 200


def test_tide_live_baseline(client) -> None:
    response = client.get("/api/v1/tide/live")
    assert response.status_code == 200
    body = response.json()
    # Offline CI falls back to the seeded Cochin Port baseline (1.18 m).
    assert -1.0 < body["water_level_m"] < 6.0
    assert isinstance(body["degraded"], bool)
    assert response.headers["cache-control"] == "no-store"


def test_tide_live_extreme_scenario(client) -> None:
    inject(client)
    body = client.get("/api/v1/tide/live").json()
    assert body["water_level_m"] == 1.4
    assert body["source"] == "synthetic-surge"


def test_tide_history(client) -> None:
    inject(client)
    body = client.get("/api/v1/tide/history", params={"hours": 8}).json()
    assert body["hours"] == 8
    assert len(body["samples"]) == 8
    assert body["samples"][-1]["water_level_m"] == 1.4


def test_tide_history_validation(client) -> None:
    assert client.get("/api/v1/tide/history", params={"hours": 0}).status_code == 422
    assert client.get("/api/v1/tide/history", params={"hours": 500}).status_code == 422


def test_rainfall_now(client) -> None:
    inject(client)
    body = client.get("/api/v1/rainfall/now", params={"lat": 9.97, "lon": 76.29}).json()
    assert body["rainfall_24h_mm"] == 288.5
    assert body["intensity_mm_per_hr"] == 120.0


def test_rainfall_rejects_invalid_coordinates(client) -> None:
    assert client.get("/api/v1/rainfall/now", params={"lat": 99, "lon": 76.29}).status_code == 422


def test_waterlogging_report_and_nearby(client) -> None:
    created = client.post(
        "/api/v1/waterlogging/report",
        json={"lat": 9.9723, "lon": 76.2859, "depth_cm": 62, "reporter": "citizen_mg", "verified": True},
    )
    assert created.status_code == 201
    assert created.json()["id"] >= 1

    nearby = client.get(
        "/api/v1/waterlogging/nearby", params={"lat": 9.9723, "lon": 76.2859, "radius_m": 500}
    ).json()
    assert nearby["count"] == 1
    assert nearby["reports"][0]["reporter"] == "citizen_mg"


def test_waterlogging_validation(client) -> None:
    bad = client.post(
        "/api/v1/waterlogging/report",
        json={"lat": 200, "lon": 76.29, "depth_cm": 10, "reporter": "x"},
    )
    assert bad.status_code == 422
    assert client.get("/api/v1/waterlogging/nearby", params={"lat": 9.97, "lon": 76.29}).status_code == 200


def test_risk_matrix_extreme_reroute(client) -> None:
    inject(client)
    response = client.get("/api/v1/risk/matrix", params={"origin": "Edappally", "destination": "Thevara"})
    assert response.status_code == 200
    body = response.json()
    assert body["type"] == "FeatureCollection"
    summary = body["properties"]["summary"]
    assert summary["detour_active"] is True
    assert "MG Road" in summary["avoided"]
    assert "South Railway Station" in summary["avoided"]
    assert body["properties"]["tide"]["water_level_m"] == 1.4
    hazards = [f for f in body["features"] if f["properties"]["kind"] == "hazard-vector"]
    assert len(hazards) >= 5


def test_risk_matrix_unknown_node(client) -> None:
    response = client.get("/api/v1/risk/matrix", params={"origin": "Atlantis", "destination": "Thevara"})
    assert response.status_code == 400
    assert "charted node" in response.json()["detail"]


def test_risk_matrix_alias(client) -> None:
    body = client.get("/api/v1/risk/matrix", params={"origin": "mg road", "destination": "thevara"}).json()
    assert body["properties"]["origin"] == "MG Road"


def test_schedules(client) -> None:
    at = "2026-06-01T07:05:00Z"
    ksrtc = client.get(
        "/api/v1/schedules/ksrtc",
        params={"origin": "Edappally", "destination": "Thevara", "at": at},
    ).json()
    assert ksrtc["departures"][0]["departure"] == "07:20"
    assert ksrtc["source"] == "static-fallback"

    metro = client.get(
        "/api/v1/schedules/watermetro",
        params={"origin": "Edappally", "destination": "Thevara", "at": at},
    ).json()
    assert metro["service"] == "WATER METRO"
    assert metro["departures"][0]["departure"] == "07:30"


def test_schedules_reject_bad_timestamp(client) -> None:
    response = client.get("/api/v1/schedules/ksrtc", params={"at": "not-a-time"})
    assert response.status_code == 400


def test_pdf_brief(client) -> None:
    inject(client)
    response = client.get("/api/v1/brief/pdf", params={"origin": "Edappally", "destination": "Thevara"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert "attachment" in response.headers["content-disposition"]
    assert re.match(r"KCH-\d{8}-\d{4}", response.headers["x-brief-no"])
    payload = response.content
    assert payload.startswith(b"%PDF-")
    assert len(payload) > 4000
    assert b"%%EOF" in payload[-1024:]


def test_whatsapp_brief_is_markdown_free(client) -> None:
    inject(client)
    response = client.get("/api/v1/brief/whatsapp", params={"origin": "Edappally", "destination": "Thevara"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    for char in "*_~`":
        assert char not in text
    assert "EDAPPALLY" in text
    assert "THEVARA" in text
    assert "0484 242 0000" in text
    assert "SEVERE" in text


def test_brief_unknown_node(client) -> None:
    assert client.get("/api/v1/brief/pdf", params={"origin": "Nowhere"}).status_code == 400
    assert client.get("/api/v1/brief/whatsapp", params={"origin": "Nowhere"}).status_code == 400


def test_brief_unknown_vehicle(client) -> None:
    response = client.get("/api/v1/brief/whatsapp", params={"vehicle": "hovercraft"})
    assert response.status_code == 400


def test_brief_uses_the_same_route_as_the_chart(client) -> None:
    inject(client)
    params = {
        "origin": "Edappally",
        "destination": "Thevara",
        "vehicle": "scooter",
        "amphibious": "1",
    }
    matrix = client.get("/api/v1/risk/matrix", params=params)
    assert matrix.status_code == 200
    advisory = matrix.json()["properties"]["summary"]["advisory"]
    assert advisory == "HYDRO-CLEARANCE DETOUR ACTIVE"

    whatsapp = client.get("/api/v1/brief/whatsapp", params=params)
    assert whatsapp.status_code == 200
    assert "ADVISORY : " + advisory in whatsapp.text

    pdf = client.get("/api/v1/brief/pdf", params=params)
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"


def test_upstream_timeout_falls_back_to_cache(client) -> None:
    inject(client, {**EXTREME, "upstream": "timeout"})
    tide = client.get("/api/v1/tide/live").json()
    assert tide["degraded"] is True
    assert tide["water_level_m"] == 1.4

    risk = client.get("/api/v1/risk/matrix", params={"origin": "Edappally", "destination": "Thevara"})
    assert risk.status_code == 200
    assert risk.json()["properties"]["summary"]["detour_active"] is True

    pdf = client.get("/api/v1/brief/pdf", params={"origin": "Edappally", "destination": "Thevara"})
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF-")


def test_simulation_state_and_reset(client) -> None:
    inject(client)
    assert client.get("/api/v1/sim/scenario").json()["tide"]["water_level_m"] == 1.4
    reset = client.delete("/api/v1/sim/scenario").json()
    assert reset["tide"] is None
    assert client.get("/api/v1/tide/live").json()["water_level_m"] == 1.18


def test_simulation_disabled(client, monkeypatch) -> None:
    from app import config

    monkeypatch.setattr(config, "SIMULATION_ENABLED", False)
    response = client.post("/api/v1/sim/scenario", json=EXTREME)
    assert response.status_code == 403
    assert client.delete("/api/v1/sim/scenario").status_code == 403
    assert client.get("/api/v1/sim/scenario").json()["enabled"] is False


@pytest.mark.parametrize("bad", [{"water_level_m": 99}, {"rainfall_24h_mm": -1}, {"upstream": "explode"}])
def test_scenario_validation(client, bad) -> None:
    assert client.post("/api/v1/sim/scenario", json=bad).status_code == 422
