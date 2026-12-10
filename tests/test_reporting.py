"""Verified crowdsourced reporting: validation, dedupe, clustering, reweighting."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from app import config, database
from app.services import reporting, waterlogging_service
from app.services.rate_limit import SlidingWindowLimiter
from tests.support import MG_ROAD, png_data_url


def submit(client, *, reporter="citizen_a", lat=MG_ROAD[0], lon=MG_ROAD[1],
           depth="waist", photo=None, note=None):
    return client.post(
        "/api/v1/hazards/reports",
        json={
            "lat": lat,
            "lon": lon,
            "depth_class": depth,
            "reporter": reporter,
            "photo": photo or png_data_url(reporter),
            "note": note,
        },
    )


def matrix(client, origin="Edappally", destination="Thevara"):
    response = client.get(
        "/api/v1/risk/matrix", params={"origin": origin, "destination": destination}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_report_requires_chart_gps_and_real_photo(client):
    missing_photo = client.post(
        "/api/v1/hazards/reports",
        json={"lat": 9.97, "lon": 76.29, "reporter": "citizen_a"},
    )
    assert missing_photo.status_code == 422

    fake_photo = submit(client, photo="data:image/png;base64," + "A" * 120)
    assert fake_photo.status_code == 422
    assert "photo" in fake_photo.json()["detail"].lower()

    off_chart = submit(client, lat=10.75, lon=76.29)
    assert off_chart.status_code == 422
    assert "chart" in off_chart.json()["detail"].lower()

    assert submit(client, reporter="citizen_ok", photo=png_data_url("ok")).status_code == 201


def test_report_photo_size_limit(client, monkeypatch):
    monkeypatch.setattr(config, "HAZARD_MAX_PHOTO_BYTES", 40)
    response = submit(client)
    assert response.status_code == 413


def test_report_is_rate_limited(client):
    for index in range(config.HAZARD_RATE_LIMIT):
        response = submit(client, reporter=f"citizen_{index}")
        assert response.status_code == 201, response.text

    limited = submit(client, reporter="citizen_overflow", photo=png_data_url("overflow"))
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1


def test_duplicate_reporter_within_cluster_is_rejected(client):
    assert submit(client, reporter="citizen_dup", photo=png_data_url("dup1")).status_code == 201
    duplicate = submit(client, reporter="citizen_dup", photo=png_data_url("dup2"))
    assert duplicate.status_code == 409
    assert "duplicate" in duplicate.json()["detail"].lower()


def test_duplicate_photo_hash_is_rejected(client):
    shared = png_data_url("shared")
    assert submit(client, reporter="citizen_p1", photo=shared).status_code == 201
    duplicate = submit(client, reporter="citizen_p2", photo=shared)
    assert duplicate.status_code == 409
    assert "photo" in duplicate.json()["detail"].lower()


def test_one_report_does_not_reweight_the_chart(client):
    baseline = matrix(client)["properties"]["summary"]
    assert baseline["waterlogging_nodes"] == []
    assert "MG Road" in baseline["path"]

    created = submit(client)
    assert created.status_code == 201
    assert created.json()["confirmed"] is False

    after = matrix(client)["properties"]["summary"]
    assert after["path"] == baseline["path"]
    assert after["waterlogging_nodes"] == []


def test_two_corroborating_reports_reroute_around_the_flood(client):
    first = submit(client, reporter="citizen_alpha", photo=png_data_url("alpha"))
    assert first.status_code == 201
    body = first.json()
    assert body["corroborations"] == 1
    assert body["confirmed"] is False
    assert body["route_recalculated"] is False

    second = submit(client, reporter="citizen_beta", photo=png_data_url("beta"))
    assert second.status_code == 201
    confirmed = second.json()
    assert confirmed["corroborations"] == 2
    assert confirmed["confirmed"] is True
    assert confirmed["route_recalculated"] is True
    assert confirmed["depth_class"] == "waist"
    assert confirmed["depth_cm"] == 75.0

    summary = matrix(client)["properties"]["summary"]
    assert "MG Road" in summary["waterlogging_nodes"]
    assert summary["waterlogging_detour"] is True
    assert "MG Road" not in summary["path"]
    assert "South Railway Station" not in summary["path"]
    assert summary["path"] != [
        "Edappally",
        "Kaloor",
        "MG Road",
        "South Railway Station",
        "Thevara",
    ]
    assert summary["waterlogging_penalties"]["MG Road"] > 1

    clusters = client.get("/api/v1/hazards/clusters").json()
    assert clusters["count"] == 1
    assert clusters["confirmed"] == 1
    assert clusters["clusters"][0]["corroborations"] == 2


def test_cluster_is_closed_at_one_hundred_and_fifty_metres(client):
    # ~260 m north of MG Road: outside the clustering radius.
    assert submit(client, reporter="citizen_north", lat=MG_ROAD[0] + 0.00235).status_code == 201
    assert submit(client, reporter="citizen_south", lat=MG_ROAD[0]).status_code == 201

    clusters = client.get("/api/v1/hazards/clusters").json()
    assert clusters["count"] == 2
    assert clusters["confirmed"] == 0


def test_clusters_decay_after_thirty_minutes(client):
    assert submit(client, reporter="citizen_a", photo=png_data_url("a")).status_code == 201
    assert submit(client, reporter="citizen_b", photo=png_data_url("b")).status_code == 201

    future = dt.datetime.utcnow() + dt.timedelta(minutes=31)
    from app.database import get_session

    session = next(get_session())
    try:
        assert reporting.active_clusters(session, future) == []
        assert waterlogging_service.node_waterlogging(session, future) == {}
        # Still live at 29 minutes.
        assert reporting.active_clusters(session, dt.datetime.utcnow() + dt.timedelta(minutes=29))
    finally:
        session.close()


def test_qa_purge_requires_simulation_mode(client, monkeypatch):
    monkeypatch.setattr(config, "SIMULATION_ENABLED", False)
    assert client.delete("/api/v1/hazards/reports").status_code == 403


# --------------------------------------------------------------------------- #
# limiter unit behaviour
# --------------------------------------------------------------------------- #


def test_limiter_window_and_retry_after() -> None:
    now = {"t": 100.0}
    limiter = SlidingWindowLimiter(2, 60, clock=lambda: now["t"])
    assert limiter.check("k")[0] is True
    assert limiter.check("k")[0] is True
    allowed, retry_after = limiter.check("k")
    assert allowed is False
    assert 59 <= retry_after <= 61

    now["t"] += 61
    assert limiter.check("k")[0] is True


def test_limiter_evicts_stale_keys() -> None:
    now = {"t": 0.0}
    limiter = SlidingWindowLimiter(1, 10, max_keys=16, clock=lambda: now["t"])
    for index in range(60):
        now["t"] += 11
        limiter.check(f"key-{index}")
    assert limiter.size() <= 16
    limiter.reset()
    assert limiter.size() == 0
