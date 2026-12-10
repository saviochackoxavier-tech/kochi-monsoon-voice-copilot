"""Acoustic/barometric microburst detection: features in, no audio, reroute out."""

from __future__ import annotations

import pytest

from app import config
from app.services import acoustic_service, mesh_service

QUIET = {
    "band_energy_dbfs": [-82.0, -84.0, -86.0, -88.0, -90.0],
    "spectral_flatness": 0.22,
    "pressure_delta_hpa": 0.1,
    "pressure_slope_hpa_s": 0.02,
    "window_ms": 750,
    "device_token": "rain-sensor-a",
    "node": "MG Road",
}

MICROBURST = {
    "band_energy_dbfs": [-24.0, -20.0, -18.0, -22.0, -26.0],
    "spectral_flatness": 0.71,
    "pressure_delta_hpa": -2.4,
    "pressure_slope_hpa_s": -0.9,
    "window_ms": 750,
    "device_token": "rain-sensor-a",
    "node": "MG Road",
}


def test_quiet_rainfall_is_not_a_microburst() -> None:
    verdict = acoustic_service.classify(QUIET)
    assert verdict["confirmed"] is False
    assert verdict["rain_index"] < config.ACOUSTIC_RAIN_THRESHOLD
    assert verdict["depth_mm"] == 0


def test_loud_flat_spectrum_with_pressure_drop_confirms() -> None:
    verdict = acoustic_service.classify(MICROBURST)
    assert verdict["confirmed"] is True
    assert verdict["rain_index"] >= config.ACOUSTIC_RAIN_THRESHOLD
    assert verdict["intensity_mm_per_h"] > 40
    assert 0 < verdict["depth_mm"] <= config.ACOUSTIC_MAX_DEPTH_MM
    assert verdict["node"] == "MG Road"


def test_loud_spectrum_without_pressure_drop_is_not_confirmed() -> None:
    calm_pressure = dict(MICROBURST, pressure_delta_hpa=0.3, pressure_slope_hpa_s=0.1)
    assert acoustic_service.classify(calm_pressure)["confirmed"] is False


def test_raw_audio_cannot_reach_the_endpoint(client) -> None:
    response = client.post(
        "/api/v1/acoustic/microburst",
        json={**MICROBURST, "audio": "UklGRiQAAABXQVZF"},
    )
    assert response.status_code == 422
    response = client.post(
        "/api/v1/acoustic/microburst",
        json={**MICROBURST, "pcm_base64": "AAAA"},
    )
    assert response.status_code == 422


def test_microburst_emits_a_signed_delta_and_never_echoes_the_device(client) -> None:
    response = client.post("/api/v1/acoustic/microburst", json=MICROBURST)
    assert response.status_code == 200
    payload = response.json()
    assert payload["confirmed"] is True
    assert payload["node"] == "MG Road"
    assert payload["mesh"]["accepted"] == 1
    assert "device_token" not in payload
    assert payload["packet"]
    assert mesh_service.flood_mm()["MG Road"] == payload["depth_mm"]
    assert len(mesh_service.decode(_decode(payload["packet"]), now=payload["mesh"]["state_at"])) > 0


def _decode(encoded: str) -> bytes:
    import base64

    return base64.b64decode(encoded)


def test_microburst_reroutes_a_low_clearance_vehicle(client) -> None:
    before = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "vehicle": "scooter"},
    ).json()["properties"]["summary"]
    assert "MG Road" in before["path"]

    assert client.post("/api/v1/acoustic/microburst", json=MICROBURST).json()["confirmed"]

    after = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "vehicle": "scooter"},
    ).json()["properties"]
    assert "MG Road" not in after["summary"]["path"]
    assert after["summary"]["advisory"] == "HYDRO-CLEARANCE DETOUR ACTIVE"
    assert after["summary"]["path_max_depth_mm"] <= 150


def test_device_rate_limit_stops_a_telemetry_flood(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "ACOUSTIC_RATE_LIMIT", 2)
    acoustic_service.reset()
    assert client.post("/api/v1/acoustic/microburst", json=MICROBURST).json()["confirmed"] is True
    assert client.post("/api/v1/acoustic/microburst", json=MICROBURST).json()["confirmed"] is True
    limited = client.post("/api/v1/acoustic/microburst", json=MICROBURST).json()
    assert limited["confirmed"] is False
    assert limited["reason"] == "rate-limited"


def test_unknown_node_is_rejected(client) -> None:
    response = client.post(
        "/api/v1/acoustic/microburst", json={**MICROBURST, "node": "Atlantis"}
    )
    assert response.status_code == 400


def test_status_documents_that_raw_audio_is_never_accepted(client) -> None:
    status = client.get("/api/v1/acoustic/status").json()
    assert status["raw_audio_accepted"] is False
    assert "band_energy_dbfs" in status["feature_fields"]
    assert "audio" not in status["feature_fields"]


def test_classification_is_deterministic() -> None:
    first = acoustic_service.classify(MICROBURST)
    second = acoustic_service.classify(MICROBURST)
    assert first == second


@pytest.mark.parametrize("delta", [-0.79, -0.80, -3.0, -12.0])
def test_pressure_gate_boundary(delta: float) -> None:
    verdict = acoustic_service.classify(
        {**MICROBURST, "pressure_delta_hpa": delta, "pressure_slope_hpa_s": 0.0}
    )
    assert verdict["confirmed"] is (delta <= -config.ACOUSTIC_PRESSURE_DROP_HPA)
