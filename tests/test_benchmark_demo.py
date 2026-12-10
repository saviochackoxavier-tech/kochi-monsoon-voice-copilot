"""Gauge benchmark, quota fallback and the deterministic judge demo."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app import config
from app.services import demo_service, gauge_service

VISION_JSON = {"water_depth_cm": 22.5, "confidence": 0.91, "gauge_id": "MG-04"}


def _labels(root: Path, rows: list[dict]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for row in rows:
        (root / row["file"]).write_bytes(b"\xff\xd8frame")
    (root / "labels.json").write_text(
        json.dumps({"units": "cm", "synthetic": True, "frames": rows}), encoding="utf-8"
    )


def _reader(depth: float, *, confidence: float = 0.92):
    async def read(frame, feed):
        return {
            "water_depth_cm": depth,
            "confidence": confidence,
            "gauge_id": "TEST",
        }

    return read


def test_benchmark_grades_exact_reads_at_full_score(tmp_path, monkeypatch) -> None:
    _labels(
        tmp_path,
        [
            {"file": "a.jpg", "feed_id": "mullassery-sluice", "water_depth_cm": 22.0, "condition": "clear"},
            {"file": "b.jpg", "feed_id": "thevara-canal", "water_depth_cm": 41.0, "condition": "night"},
        ],
    )
    monkeypatch.setattr(config, "GAUGE_BENCHMARK_DIR", tmp_path)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")

    report = asyncio.run(gauge_service.benchmark(extractor=_reader(22.0)))
    assert report["frames"] == 2
    assert report["graded"] == 2
    assert report["verified"] is True
    assert report["dataset_synthetic"] is True
    # One frame is exact, the other is 19 cm out; the table must show both.
    assert report["rows"][0]["error_cm"] == 0.0
    assert report["rows"][1]["error_cm"] == 19.0
    assert report["max_abs_error_cm"] == 19.0


def test_benchmark_is_unverified_without_a_key(tmp_path, monkeypatch) -> None:
    _labels(
        tmp_path,
        [{"file": "a.jpg", "feed_id": "thevara-canal", "water_depth_cm": 41.0, "condition": "rain"}],
    )
    monkeypatch.setattr(config, "GAUGE_BENCHMARK_DIR", tmp_path)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")

    report = asyncio.run(gauge_service.benchmark())
    assert report["verified"] is False
    assert report["graded"] == 0
    assert report["accuracy_score"] is None
    assert report["rows"][0]["status"] == "no-key"


def test_accuracy_score_maps_error_to_the_ten_point_scale() -> None:
    assert gauge_service.accuracy_score(0.5) == 10.0
    assert gauge_service.accuracy_score(3.0) == 6.0
    assert gauge_service.accuracy_score(9.0) == 1.0


def test_shipped_benchmark_dataset_is_labelled_and_complete() -> None:
    frames = gauge_service.benchmark_frames()
    assert len(frames) >= 9
    assert {row["condition"] for row in frames} == {"clear", "night", "rain"}
    for row in frames:
        assert (config.GAUGE_BENCHMARK_DIR / row["file"]).exists()


def test_http_429_is_classified_as_a_quota_stop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}})

    async def scenario():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            await gauge_service.extract_with_gemini(
                b"\xff\xd8frame",
                gauge_service.feeds()[0],
                api_key="test-key",
                client=http,
            )

    with pytest.raises(gauge_service.VisionQuotaExceeded):
        asyncio.run(scenario())


def test_quota_stop_keeps_the_seeded_baseline(client, monkeypatch) -> None:
    from app import database

    feed = gauge_service.feeds()[0]
    monkeypatch.setattr(
        config,
        "CAMERA_FEEDS_JSON",
        json.dumps([{"id": feed["id"], "label": feed["label"], "node": feed["node"], "url": "http://cam/a"}]),
    )

    with database.session_scope() as session:
        gauge_service.ingest(session, feed, 18.0, 0.95)

    async def fetcher(url):
        return b"\xff\xd8frame"

    async def quota(frame, target):
        raise gauge_service.VisionQuotaExceeded("vision quota or rate limit reached (HTTP 429)")

    async def scenario(session):
        return await gauge_service.scan_once(session, fetcher=fetcher, extractor=quota)

    with database.session_scope() as session:
        report = asyncio.run(scenario(session))

    assert report["fallbacks"] == 1
    assert report["accepted"] == 0
    row = report["results"][0]
    assert row["status"] == "fallback"
    assert row["source"] == "seeded-baseline"
    assert row["reading"]["depth_cm"] == 18.0


def test_demo_script_is_ordered_and_deterministic() -> None:
    first = demo_service.script()
    second = demo_service.script()
    assert first == second
    ids = [step["id"] for step in first["steps"]]
    assert len(ids) == len(set(ids))
    times = [step["at_ms"] for step in first["steps"]]
    assert times == sorted(times)
    assert times[0] == 0
    assert first["synthetic"] is True
    assert {step["action"] for step in first["steps"]} >= {"vehicle", "gauge", "route", "twin", "brief"}


def test_demo_routes_are_locked_when_disabled(client) -> None:
    assert client.post("/api/v1/demo/start").status_code == 403
    assert client.post("/api/v1/demo/step/gauge").status_code == 403


def test_demo_start_and_gauge_step_reroute_the_corridor(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "DEMO_ENABLED", True)

    started = client.post("/api/v1/demo/start")
    assert started.status_code == 200
    body = started.json()
    assert body["armed"] is True
    assert body["gauge"]["water_depth_cm"] == 24.0
    assert client.get("/api/v1/demo/script").status_code == 200

    assert client.post("/api/v1/demo/step/backflow").json()["applied"]
    gauge = client.post("/api/v1/demo/step/gauge").json()
    assert gauge["synthetic"] is True
    assert gauge["applied"]["accepted"] is True
    assert gauge_service.overlay_mm() == {"MG Road": 240}

    matrix = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "vehicle": "scooter"},
    ).json()
    assert "MG Road" not in matrix["properties"]["summary"]["path"]
    assert matrix["properties"]["summary"]["advisory"] == "HYDRO-CLEARANCE DETOUR ACTIVE"
    assert client.post("/api/v1/demo/step/nope").status_code == 403


def test_diagnostics_reports_live_configuration(client) -> None:
    payload = client.get("/api/v1/diagnostics").json()
    assert payload["gemini"]["api_key_configured"] is False
    assert payload["gemini"]["vision_model"] == config.VISION_MODEL
    assert payload["gemini"]["live_rtt_target_ms"] == 1500
    assert payload["demo"]["enabled"] is False
    assert payload["vision"]["benchmark"]["frames"] >= 9
    assert payload["client"]["fps"] is None


def test_voice_smoke_without_a_key_degrades_instead_of_failing(client) -> None:
    response = client.post("/api/v1/voice/smoke")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["rtt_ms"] is None
    assert "GEMINI_API_KEY" in body["reason"]
