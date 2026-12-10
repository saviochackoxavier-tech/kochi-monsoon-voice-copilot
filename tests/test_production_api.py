"""Production hardening surface: status, signed webhooks, headers, guards."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from app import config


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_system_status_exposes_breaker_and_cache_health(client) -> None:
    response = client.get("/api/v1/system/status")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert set(["tide", "rainfall", "imd", "incois"]).issubset(body["upstreams"])
    assert body["cache"]["tide"]["ttl_s"] > 0
    assert body["scheduler"]["enabled"] is False  # disabled by the test harness
    assert body["sources"]["webhook_configured"] is True
    assert "secret" not in json.dumps(body).lower()


def test_security_headers_are_applied(client) -> None:
    response = client.get("/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_signed_drainage_webhook_stores_verified_reports(client) -> None:
    payload = {
        "source": "kochi-corporation",
        "logs": [{"lat": 9.9723, "lon": 76.2859, "depth_cm": 55, "reporter": "drainage-feed"}],
    }
    body = json.dumps(payload).encode()
    response = client.post(
        "/api/v1/webhooks/drainage",
        content=body,
        headers={
            "content-type": "application/json",
            "x-kochi-signature": _sign(body, config.WEBHOOK_SECRET),
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["stored"] == 1

    nearby = client.get(
        "/api/v1/waterlogging/nearby", params={"lat": 9.9723, "lon": 76.2859, "radius_m": 300}
    ).json()
    assert nearby["count"] == 1
    assert nearby["reports"][0]["verified"] is True


def test_webhook_rejects_bad_signature(client) -> None:
    body = b'{"logs": []}'
    response = client.post(
        "/api/v1/webhooks/drainage",
        content=body,
        headers={"content-type": "application/json", "x-kochi-signature": "sha256=deadbeef"},
    )
    assert response.status_code == 401


def test_webhook_rejects_unsigned_and_oversized_payloads(client) -> None:
    assert client.post("/api/v1/webhooks/drainage", content=b'{"logs": []}').status_code == 401

    body = b"{" + b" " * (config.WEBHOOK_MAX_BYTES + 10) + b"}"
    response = client.post(
        "/api/v1/webhooks/drainage",
        content=body,
        headers={"x-kochi-signature": _sign(body, config.WEBHOOK_SECRET)},
    )
    assert response.status_code == 413


def test_webhook_rejects_malformed_json_with_valid_signature(client) -> None:
    body = b"{not json"
    response = client.post(
        "/api/v1/webhooks/drainage",
        content=body,
        headers={"x-kochi-signature": _sign(body, config.WEBHOOK_SECRET)},
    )
    assert response.status_code == 422


def test_webhook_returns_503_when_secret_is_unset(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "WEBHOOK_SECRET", "")
    response = client.post("/api/v1/webhooks/drainage", content=b'{"logs": []}')
    assert response.status_code == 503


def test_drainage_logs_require_admin_token(client) -> None:
    assert client.get("/api/v1/drainage/logs").status_code == 401
    authorised = client.get(
        "/api/v1/drainage/logs", headers={"x-kochi-admin-token": config.ADMIN_TOKEN}
    )
    assert authorised.status_code == 200
    # Feed is unconfigured in tests: degrade instead of erroring.
    assert authorised.json()["degraded"] is True


def test_drainage_logs_locked_when_no_admin_token(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "ADMIN_TOKEN", "")
    assert client.get("/api/v1/drainage/logs").status_code == 503


def test_waterlogging_matrix_reports_every_charted_node(client) -> None:
    client.post(
        "/api/v1/waterlogging/report",
        json={"lat": 9.9723, "lon": 76.2859, "depth_cm": 80, "reporter": "citizen", "verified": True},
    )
    from app.core import graph

    matrix = client.get("/api/v1/waterlogging/matrix").json()
    assert len(matrix["nodes"]) == len(graph.NODES)
    mg_road = next(item for item in matrix["nodes"] if item["node"] == "MG Road")
    assert mg_road["reports"] >= 1
    assert mg_road["waterlogging_index"] > 0
    assert client.get("/api/v1/waterlogging/matrix").json()["generated_at"] == matrix["generated_at"]


def test_tide_live_serves_cache_without_touching_upstream(client) -> None:
    from app.services import tide_service

    tide_service.prime_cache(
        {
            "water_level_m": 1.29,
            "predicted_level_m": 1.31,
            "station": "Cochin Port",
            "source": "noaa-coops",
            "observed_at": "2026-06-01T03:00Z",
        }
    )
    body = client.get("/api/v1/tide/live").json()
    assert body["water_level_m"] == 1.29


def test_production_guard_refuses_simulation(monkeypatch) -> None:
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "SIMULATION_ENABLED", True)
    with pytest.raises(RuntimeError):
        config.production_guard()


def test_production_guard_allows_a_hardened_config(monkeypatch, caplog) -> None:
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "SIMULATION_ENABLED", False)
    monkeypatch.setattr(config, "WEBHOOK_SECRET", "")
    config.production_guard()  # warns, does not crash the boot
    assert any("WEBHOOK_SECRET" in record.message for record in caplog.records)
