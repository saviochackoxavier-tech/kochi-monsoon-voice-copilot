"""Digital twin: deterministic 45-minute propagation frames."""

from __future__ import annotations

from app.core import graph
from app.services import twin_service

TIDE = {"water_level_m": 1.5, "predicted_level_m": 1.9}
RAIN = {"rainfall_24h_mm": 120.0}


def test_frames_cover_the_45_minute_horizon_in_five_minute_steps() -> None:
    forecast = twin_service.frames(TIDE, RAIN, backflow_mm=300.0)
    minutes = [frame["minute"] for frame in forecast["frames"]]
    assert minutes == list(range(0, 46, 5))
    assert forecast["horizon_min"] == 45
    assert forecast["step_min"] == 5
    assert forecast["crest"]["node"] in graph.NODES


def test_forecast_is_deterministic() -> None:
    first = twin_service.frames(TIDE, RAIN, backflow_mm=380.0)
    second = twin_service.frames(TIDE, RAIN, backflow_mm=380.0)
    assert first["frames"] == second["frames"]
    assert first["crest"] == second["crest"]


def test_frame_zero_matches_the_current_hydro_depths() -> None:
    from app.services import hydro_service

    forecast = twin_service.frames(TIDE, RAIN, backflow_mm=300.0)
    current = hydro_service.node_depths(1.5, 120.0, None, 300.0)
    assert forecast["frames"][0]["nodes"] == current


def test_backflow_grows_the_flood_front_and_vectors_follow_edges() -> None:
    calm = twin_service.frames({"water_level_m": 1.18}, {"rainfall_24h_mm": 42.0})
    surge = twin_service.frames(TIDE, RAIN, backflow_mm=380.0)
    assert surge["frames"][-1]["crest"]["depth_mm"] >= surge["frames"][0]["crest"]["depth_mm"]
    assert surge["vectors_total"] > 0
    assert calm["vectors_total"] == 0  # no canal head, no propagation

    edges = {frozenset((a, b)) for a, b, _m in graph.EDGES}
    for frame in surge["frames"]:
        for vector in frame["vectors"]:
            assert frozenset((vector["node"], vector["to_node"])) in edges
            assert vector["delta_mm"] > 0
            node = graph.NODES[vector["node"]]
            assert vector["from"] == [round(node.lon, 6), round(node.lat, 6)]


def test_api_forecast_trims_to_requested_minutes(client) -> None:
    client.post(
        "/api/v1/sim/scenario",
        json={"water_level_m": 2.0, "rainfall_24h_mm": 120.0, "canal_backflow_mm": 380.0},
    )
    forecast = client.get("/api/v1/twin/forecast", params={"minutes": 15}).json()
    assert [frame["minute"] for frame in forecast["frames"]] == [0, 5, 10, 15]
    assert forecast["requested_minutes"] == 15
    assert forecast["crest"]["node"] in graph.NODES
    assert forecast["model"]["sluice"]["horizon_min"] == 45


def test_api_forecast_rejects_out_of_range_minutes(client) -> None:
    assert client.get("/api/v1/twin/forecast", params={"minutes": 90}).status_code == 422


def test_gauge_and_mesh_depths_are_carried_into_every_frame(client) -> None:
    client.post("/api/v1/cameras/ingest", json={"feed_id": "thevara-canal", "water_depth_cm": 22})
    forecast = client.get("/api/v1/twin/forecast").json()
    assert forecast["frames"][0]["nodes"]["Thevara"] >= 220
    assert forecast["frames"][-1]["nodes"]["Thevara"] >= 220
