"""Offline snapshot seed and zero-PII civic telemetry contract."""

from __future__ import annotations

import csv
import io
import json

from app.core import graph

FORBIDDEN = (
    "127.0.0.1",
    "reporter",
    "test_client",
    "user-agent",
    "session",
    "cookie",
    "phone",
    "photo",
    "gps",
    "client_ip",
    "caller",
)


def _matrix(client, origin: str = "Edappally", destination: str = "Thevara") -> dict:
    response = client.get(
        "/api/v1/risk/matrix", params={"origin": origin, "destination": destination}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_chart_snapshot_seeds_the_offline_engine(client) -> None:
    response = client.get("/api/v1/chart/snapshot")
    assert response.status_code == 200
    snapshot = response.json()

    assert snapshot["thresholds"]["hazard"] == 0.70
    assert snapshot["thresholds"]["impassable"] == 0.85
    model = snapshot["risk_model"]
    assert model["susceptibility"] == 0.55
    assert model["waterlogging_factor"] == 6.0
    assert snapshot["graph"]["edges"]
    assert len(snapshot["graph"]["nodes"]) == len(graph.NODES)
    assert snapshot["graph"]["aliases"]["mg road"] == "MG Road"
    for node in snapshot["graph"]["nodes"]:
        assert {"name", "lat", "lon", "susceptibility", "elevation_m", "corridor"} <= set(node)
    assert "water_level_m" in snapshot["tide"]
    assert "rainfall_24h_mm" in snapshot["rainfall"]
    assert snapshot["generated_at"].endswith("Z")
    assert response.headers["cache-control"].startswith("public")

    serialized = json.dumps(snapshot)
    for token in FORBIDDEN:
        assert token not in serialized


def test_telemetry_suppresses_small_groups_and_stays_pii_free(client) -> None:
    matrix = _matrix(client)
    _matrix(client)

    body = client.get("/api/v1/civic/telemetry").json()
    assert body["type"] == "FeatureCollection"
    assert body["properties"]["k_anonymity"] == 3
    assert body["properties"]["pii"] == "none"
    # Two queries is below k=3: nothing may leak yet.
    assert body["features"] == []

    _matrix(client)
    body = client.get("/api/v1/civic/telemetry").json()
    assert len(body["features"]) == 1
    feature = body["features"][0]
    assert feature["geometry"]["type"] == "LineString"
    properties = feature["properties"]
    assert properties["queries"] == 3
    assert properties["corridor"] == "Edappally\u2013Thevara"
    assert properties["risk_level"] in {"low", "moderate", "high", "severe"}
    assert 0.0 <= properties["detour_share"] <= 1.0
    assert properties["avg_minutes"] >= 0.0
    assert properties["path"][0] == "Edappally"
    assert properties["path"][-1] == "Thevara"
    assert matrix["properties"]["summary"]["path"] == properties["path"]

    allowed = {
        "corridor",
        "origin",
        "destination",
        "queries",
        "risk_level",
        "detour_share",
        "avg_minutes",
        "window_hours",
        "path_label",
        "path",
    }
    assert set(properties) == allowed

    # Coordinates must be charted node centres, never a commuter position.
    node_points = {(round(n.lon, 6), round(n.lat, 6)) for n in graph.NODES.values()}
    for lon, lat in feature["geometry"]["coordinates"]:
        assert (round(lon, 6), round(lat, 6)) in node_points

    serialized = json.dumps(body)
    for token in FORBIDDEN:
        assert token not in serialized


def test_telemetry_csv_schema_and_content_type(client) -> None:
    for _ in range(3):
        _matrix(client)

    response = client.get("/api/v1/civic/telemetry", params={"format": "csv"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["cache-control"].startswith("public")

    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0] == [
        "corridor",
        "origin",
        "destination",
        "path",
        "queries",
        "risk_level",
        "detour_share",
        "avg_minutes",
        "window_hours",
    ]
    assert len(rows) == 2
    assert rows[1][0] == "Edappally\u2013Thevara"
    assert rows[1][4] == "3"
    assert rows[1][8] == "24"
    for token in FORBIDDEN:
        assert token not in response.text


def test_telemetry_window_and_format_validation(client) -> None:
    assert client.get("/api/v1/civic/telemetry", params={"format": "xml"}).status_code == 422
    assert client.get("/api/v1/civic/telemetry", params={"window_hours": 0}).status_code == 422
    assert client.get("/api/v1/civic/telemetry", params={"window_hours": 9999}).status_code == 422

    body = client.get("/api/v1/civic/telemetry", params={"window_hours": 6}).json()
    assert body["properties"]["window_hours"] == 6
