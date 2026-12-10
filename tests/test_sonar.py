"""Hydro-sonar observations: safety gates, relaying and routing effect."""

from __future__ import annotations

import pytest

from app import config
from app.services import mesh_service, sonar_service

OBSERVATION = {
    "node": "MG Road",
    "distance_m": 0.85,
    "confidence": 0.82,
    "noise_index": 0.18,
    "snr_db": 21.5,
    "obstacle_type": "manhole",
    "chirp_hz": 18000,
    "device_token": "sonar-device-a",
}


def test_clean_echo_is_flagged_with_an_obstacle_depth() -> None:
    verdict = sonar_service.classify(OBSERVATION)
    assert verdict["flagged"] is True
    assert verdict["distance_m"] == 0.85
    assert verdict["depth_mm"] == sonar_service.OBSTACLE_MM["manhole"]


@pytest.mark.parametrize(
    "patch,reason",
    [
        ({"confidence": 0.2}, "confidence"),
        ({"noise_index": 0.95}, "noise"),
        ({"snr_db": 1.0}, "noise floor"),
        ({"distance_m": 0.01}, "water column"),
    ],
)
def test_noise_and_weak_echoes_are_filtered(patch: dict, reason: str) -> None:
    verdict = sonar_service.classify({**OBSERVATION, **patch})
    assert verdict["flagged"] is False
    assert any(reason in item for item in verdict["reasons"])


def test_observation_relays_a_signed_delta_and_reroutes(client) -> None:
    response = client.post("/api/v1/sonar/observations", json=OBSERVATION)
    assert response.status_code == 200
    payload = response.json()
    assert payload["flagged"] is True
    assert payload["node"] == "MG Road"
    assert payload["mesh"]["accepted"] == 1
    assert mesh_service.flood_mm()["MG Road"] == sonar_service.OBSTACLE_MM["manhole"]
    assert "packet" in payload

    matrix = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "vehicle": "scooter"},
    ).json()["properties"]
    assert "MG Road" not in matrix["summary"]["path"]
    assert matrix["summary"]["advisory"] == "HYDRO-CLEARANCE DETOUR ACTIVE"


def test_rejected_echo_never_touches_routing_state(client) -> None:
    response = client.post(
        "/api/v1/sonar/observations", json={**OBSERVATION, "noise_index": 0.9}
    ).json()
    assert response["flagged"] is False
    assert "packet" not in response
    assert mesh_service.flood_mm() == {}


def test_unknown_node_is_a_400(client) -> None:
    response = client.post(
        "/api/v1/sonar/observations", json={**OBSERVATION, "node": "Atlantis"}
    )
    assert response.status_code == 400


def test_raw_audio_payload_is_refused(client) -> None:
    response = client.post(
        "/api/v1/sonar/observations", json={**OBSERVATION, "recording": "AAAA"}
    )
    assert response.status_code == 422


def test_device_rate_limit_stops_a_ping_flood(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "SONAR_RATE_LIMIT", 1)
    sonar_service.reset()
    assert client.post("/api/v1/sonar/observations", json=OBSERVATION).json()["flagged"] is True
    limited = client.post("/api/v1/sonar/observations", json=OBSERVATION).json()
    assert limited["flagged"] is False
    assert limited["reason"] == "rate-limited"


def test_status_documents_the_chirp_and_privacy(client) -> None:
    status = client.get("/api/v1/sonar/status").json()
    assert status["chirp_hz"] == 18000
    assert status["raw_audio_uploaded"] is False
    assert status["speed_of_sound_m_s"] == 343.0
    assert set(status["obstacle_depth_mm"]) == {"pothole", "manhole", "debris"}


def test_last_flagged_observation_is_queryable_by_the_voice_tool(client) -> None:
    client.post("/api/v1/sonar/observations", json=OBSERVATION)
    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "en", "vehicle": "suv"})
        ws.receive_json()
        ws.send_json({"type": "text", "text": "Any submerged hazard near MG Road?"})
        events = [ws.receive_json() for _ in range(3)]
    result = events[2]["result"]
    assert result["intent"] == "sonar"
    assert result["flagged"] is True
    assert result["obstacle_type"] == "manhole"
