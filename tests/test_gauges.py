"""CCTV staff-gauge pipeline: structured extraction, gates and routing effect."""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest

from app import config
from app.services import gauge_service

FEED = gauge_service.feeds()[0]
VISION_JSON = {"water_depth_cm": 22.5, "confidence": 0.91, "gauge_id": "MG-04"}


def _reader(reading=None, *, error=None):
    async def read(frame, feed):
        if error:
            raise error
        return dict(reading or VISION_JSON)

    return read


def test_vision_response_parses_into_a_reading() -> None:
    parsed = gauge_service.parse_vision_text(json.dumps(VISION_JSON))
    assert parsed == VISION_JSON


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        json.dumps({"confidence": 0.9}),
        json.dumps({"water_depth_cm": 900, "confidence": 0.9}),
        json.dumps({"water_depth_cm": 10, "confidence": 2.0}),
        json.dumps([1, 2, 3]),
    ],
)
def test_unusable_vision_payloads_are_rejected(payload: str) -> None:
    with pytest.raises(gauge_service.VisionUnavailable):
        gauge_service.parse_vision_text(payload)


def test_vision_request_carries_the_frame_and_schema() -> None:
    payload = gauge_service.vision_request(b"\xff\xd8frame", FEED, api_key="k", model="m")
    parts = payload["contents"][0]["parts"]
    assert parts[0]["inline_data"]["data"] == base64.b64encode(b"\xff\xd8frame").decode()
    assert FEED["label"] in parts[1]["text"]
    assert payload["generationConfig"]["responseSchema"] == gauge_service.VISION_SCHEMA
    assert payload["generationConfig"]["temperature"] == 0


def test_gemini_response_text_is_extracted_through_the_client() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "generateContent" in str(request.url)
        body = json.loads(request.content)
        assert body["contents"][0]["parts"][0]["inline_data"]["data"]
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json.dumps(VISION_JSON)}]}}]},
        )

    async def scenario():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            return await gauge_service.extract_with_gemini(
                b"\xff\xd8frame", FEED, api_key="test-key", client=http
            )

    assert asyncio.run(scenario()) == VISION_JSON


def test_extraction_requires_a_key() -> None:
    async def scenario():
        await gauge_service.extract_with_gemini(b"frame", FEED, api_key="")

    with pytest.raises(gauge_service.VisionUnavailable, match="GEMINI_API_KEY"):
        asyncio.run(scenario())


def test_ingested_frame_updates_the_depth_overlay(client) -> None:
    from app import database

    with database.session_scope() as session:
        result = asyncio.run(
            gauge_service.ingest_frame(
                session, FEED["id"], b"\xff\xd8frame", extractor=_reader()
            )
        )
    assert result["accepted"] is True
    assert result["node"] == "MG Road"
    assert result["depth_mm"] == 225
    assert gauge_service.overlay_mm() == {"MG Road": 225}


def test_low_confidence_reading_never_reaches_the_overlay(client) -> None:
    from app import database

    with database.session_scope() as session:
        result = asyncio.run(
            gauge_service.ingest_frame(
                session,
                FEED["id"],
                b"frame",
                extractor=_reader({**VISION_JSON, "confidence": 0.2}),
            )
        )
    assert result["accepted"] is False
    assert gauge_service.overlay_mm() == {}


def test_empty_frame_and_unknown_feed_are_rejected(client) -> None:
    from app import database

    with database.session_scope() as session:
        with pytest.raises(gauge_service.GaugeRejected, match="empty frame"):
            asyncio.run(gauge_service.ingest_frame(session, FEED["id"], b""))
        with pytest.raises(gauge_service.GaugeRejected, match="unknown camera feed"):
            asyncio.run(gauge_service.ingest_frame(session, "no-such-feed", b"frame"))


def test_synthetic_gauge_ingest_updates_the_matrix_and_snapshot(client) -> None:
    response = client.post(
        "/api/v1/cameras/ingest",
        json={"feed_id": FEED["id"], "water_depth_cm": 22.0},
    )
    assert response.status_code == 200
    assert response.json()["accepted"] is True

    matrix = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "vehicle": "scooter"},
    ).json()
    properties = matrix["properties"]
    assert "MG Road" not in properties["summary"]["path"]
    assert properties["summary"]["advisory"] == "HYDRO-CLEARANCE DETOUR ACTIVE"
    depths = {
        feature["properties"]["node"]: feature["properties"]["depth_mm"]
        for feature in matrix["features"]
        if feature["properties"]["kind"] == "node"
    }
    assert depths["MG Road"] >= 220

    snapshot = client.get("/api/v1/chart/snapshot").json()
    assert snapshot["hydro"]["depths_mm"]["MG Road"] >= 220
    assert snapshot["hydro"]["depths_mm"] == depths


def test_camera_status_and_readings_report_the_feed_without_urls(client) -> None:
    client.post("/api/v1/cameras/ingest", json={"feed_id": FEED["id"], "water_depth_cm": 12})
    status = client.get("/api/v1/cameras/status").json()
    feed = next(item for item in status["feeds"] if item["id"] == FEED["id"])
    assert feed["stream_configured"] is False
    assert status["vision_configured"] == bool(config.GEMINI_API_KEY)
    assert status["overlay_mm"] == {"MG Road": 120}
    readings = client.get("/api/v1/cameras/readings").json()
    assert readings["readings"][0]["depth_cm"] == 12.0
    assert readings["readings"][0]["source"] == "synthetic-gauge"


def test_scan_without_stream_urls_is_a_clean_noop(client) -> None:
    report = client.post("/api/v1/cameras/scan").json()
    assert report["feeds"] == len(gauge_service.feeds())
    assert report["accepted"] == 0
    assert {row["status"] for row in report["results"]} == {"no-stream"}


def test_scan_with_a_fake_stream_and_extractor_reads_every_feed(monkeypatch) -> None:
    from app import database

    monkeypatch.setattr(
        config,
        "CAMERA_FEEDS_JSON",
        json.dumps(
            [
                {"id": "cam-a", "label": "CAM A", "node": "MG Road", "url": "http://cam/a"},
                {"id": "cam-b", "label": "CAM B", "node": "Thevara", "url": "http://cam/b"},
            ]
        ),
    )

    async def fetcher(url):
        return b"\xff\xd8synthetic"

    async def scenario(session):
        return await gauge_service.scan_once(session, fetcher=fetcher, extractor=_reader())

    with database.session_scope() as session:
        report = asyncio.run(scenario(session))
    assert report["feeds"] == len(gauge_service.feeds())
    assert report["accepted"] == len(gauge_service.feeds())
    assert all(row["status"] == "read" for row in report["results"])


def test_confidence_gate_is_configurable(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "VISION_MIN_CONFIDENCE", 0.99)
    response = client.post(
        "/api/v1/cameras/ingest",
        json={"feed_id": FEED["id"], "water_depth_cm": 15, "confidence": 0.9},
    ).json()
    assert response["accepted"] is False
    assert "confidence" in response["reason"]
