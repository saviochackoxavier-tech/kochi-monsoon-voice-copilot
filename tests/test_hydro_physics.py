"""Hydro-clearance, canal-backflow and amphibious-stitch physics."""

from __future__ import annotations

import math
import time

import pytest

from app.core import vehicles
from app.services import canal_service, hydro_service

HYDRO_EVENT = {
    "water_level_m": 1.22,
    "predicted_level_m": 1.42,
    "rainfall_24h_mm": 120.0,
    "intensity_mm_per_hr": 40.0,
    "canal_backflow_mm": 250.0,
}

CANAL_TIDE = {"water_level_m": 1.22, "predicted_level_m": 1.42}
CANAL_RAIN = {"rainfall_24h_mm": 120.0}


def inject(client, payload: dict | None = None) -> None:
    response = client.post("/api/v1/sim/scenario", json=payload or HYDRO_EVENT)
    assert response.status_code == 200, response.text


def matrix(client, **params) -> dict:
    query = {"origin": "Edappally", "destination": "Thevara", **params}
    response = client.get("/api/v1/risk/matrix", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def node_depths(matrix_body: dict) -> dict:
    return {
        feature["properties"]["node"]: feature["properties"]["depth_mm"]
        for feature in matrix_body["features"]
        if feature["properties"].get("kind") == "node"
    }


def test_wading_table_matches_the_field_spec() -> None:
    assert vehicles.resolve_vehicle("scooter").wading_mm == 150
    assert vehicles.resolve_vehicle("hatchback").wading_mm == 220
    assert vehicles.resolve_vehicle("sedan").wading_mm == 260
    assert vehicles.resolve_vehicle("suv").wading_mm == 550
    assert vehicles.resolve_vehicle("ev").battery is True
    assert vehicles.resolve_vehicle("EV Scooter").id == "scooter"


def test_ev_scooter_and_suv_get_distinct_physically_safe_routes(client) -> None:
    inject(client)

    scooter = matrix(client, vehicle="scooter")
    suv = matrix(client, vehicle="suv")
    depths = node_depths(scooter)

    assert scooter["properties"]["vehicle"]["wading_mm"] == 150
    assert suv["properties"]["vehicle"]["wading_mm"] == 550

    scooter_path = scooter["properties"]["summary"]["path"]
    suv_path = suv["properties"]["summary"]["path"]
    assert scooter_path != suv_path, "clearance pruning did not change the route"

    assert "MG Road" not in scooter_path
    assert "Marine Drive" in scooter_path
    assert "MG Road" in suv_path

    for name in scooter_path:
        assert depths[name] <= 150, f"EV scooter routed through {name} at {depths[name]} mm"
    assert scooter["properties"]["hydro"]["safe"] is True
    assert scooter["properties"]["hydro"]["path_max_depth_mm"] <= 150

    assert suv["properties"]["hydro"]["safe"] is True
    assert suv["properties"]["hydro"]["path_max_depth_mm"] > 150
    assert suv["properties"]["hydro"]["path_max_depth_mm"] <= 550
    assert suv["properties"]["summary"]["route_minutes"] < scooter["properties"]["summary"]["route_minutes"]

    assert scooter["properties"]["summary"]["advisory"] == "HYDRO-CLEARANCE DETOUR ACTIVE"
    assert scooter["properties"]["hydro"]["pruned_edges"]
    assert scooter["properties"]["hydro"]["canal_backflow_mm"] == 250.0


@pytest.mark.parametrize("vehicle_id,limit", [("scooter", 150), ("hatchback", 220), ("sedan", 260)])
@pytest.mark.parametrize("backflow_mm", [180.0, 250.0, 300.0])
def test_low_clearance_routes_never_cross_water_above_the_limit(
    client, vehicle_id: str, limit: int, backflow_mm: float
) -> None:
    inject(
        client,
        {
            **HYDRO_EVENT,
            "canal_backflow_mm": backflow_mm,
            "water_level_m": 1.24,
            "predicted_level_m": 1.38,
        },
    )
    body = matrix(client, vehicle=vehicle_id)
    summary = body["properties"]["summary"]
    depths = node_depths(body)

    if not summary["reachable"]:
        assert body["properties"]["hydro"]["safe"] is False
        return

    assert body["properties"]["hydro"]["safe"] is True
    for name in summary["path"]:
        assert depths[name] <= limit, f"{vehicle_id} crossed {name} at {depths[name]} mm"
    assert body["properties"]["hydro"]["path_max_depth_mm"] <= limit


def test_canal_backpressure_curve_and_sluice_lock_are_mathematically_exact() -> None:
    canal = canal_service.compute(CANAL_TIDE, CANAL_RAIN, 250.0)
    mullassery = canal["canals"][0]
    tp = canal["canals"][1]

    assert canal["horizon_min"] == 45
    assert canal["step_min"] == 5
    assert len(mullassery["curve"]) == 10
    assert [point["minute"] for point in mullassery["curve"]] == list(range(0, 46, 5))

    rate = (CANAL_TIDE["predicted_level_m"] - CANAL_TIDE["water_level_m"]) / 60.0
    expected_lock = math.ceil((mullassery["gate_crest_m"] - CANAL_TIDE["water_level_m"]) / rate / 5) * 5
    assert expected_lock == 25
    assert mullassery["lock_in_min"] == expected_lock
    assert canal_service.lead_time_accuracy(expected_lock, mullassery["lock_in_min"]) == 0

    assert mullassery["locked"] is False
    assert [point["locked"] for point in mullassery["curve"][:5]] == [False] * 5
    assert all(point["locked"] for point in mullassery["curve"][5:])

    # At minute 45 the tide forecast reaches 1.37 m (predicted is the 60-min mark).
    horizon_tide = CANAL_TIDE["water_level_m"] + rate * 45
    reference = horizon_tide - 0.10
    expected_backpressure = (
        0.9 * 0.250
        + 0.080
        + 0.65 * (horizon_tide - mullassery["gate_crest_m"])
        + (mullassery["gate_crest_m"] - reference)
    )
    assert mullassery["curve"][-1]["backpressure_m"] == pytest.approx(expected_backpressure, abs=2e-3)
    assert mullassery["curve"][-1]["level_m"] == pytest.approx(1.651, abs=1e-3)

    assert mullassery["overflow"] is True
    assert mullassery["overflow_in_min"] == expected_lock
    assert mullassery["lead_before_pooling_min"] == 45 - expected_lock
    assert mullassery["lead_before_pooling_min"] > 0
    assert tp["name"] == "THEVARA-PERANDOOR CANAL"


def test_calm_tide_leaves_gravity_drainage_open() -> None:
    canal = canal_service.compute(
        {"water_level_m": 1.18, "predicted_level_m": 1.22},
        {"rainfall_24h_mm": 12.0},
        0.0,
    )
    mullassery = canal["canals"][0]
    assert mullassery["lock_in_min"] is None
    assert mullassery["overflow"] is False
    assert all(point["locked"] is False for point in mullassery["curve"])
    assert canal["sluice"]["locked"] is False


def test_amphibious_stitch_is_accurate_and_under_400ms(client) -> None:
    started = time.perf_counter()
    body = matrix(client, origin="Vyttila", destination="Fort Kochi", amphibious="true", vehicle="suv")
    elapsed_ms = (time.perf_counter() - started) * 1000

    properties = body["properties"]
    summary = properties["summary"]
    assert summary["mode"] == "amphibious"
    assert summary["reachable"] is True
    assert properties["amphibious"]["used"] is True
    assert properties["amphibious"]["water_minutes"] == 18.0
    assert properties["amphibious"]["wait_minutes"] == 10.0
    assert summary["route_minutes"] == 28.0
    assert summary["water_minutes"] == 18.0
    assert summary["wait_minutes"] == 10.0
    assert summary["advisory"] == "AMPHIBIOUS PONTOON HOP ACTIVE"

    legs = properties["amphibious"]["legs"]
    assert [leg["type"] for leg in legs] == ["road", "water", "road"]
    assert legs[1]["from"] == "Vyttila"
    assert legs[1]["to"] == "Fort Kochi"
    assert legs[1]["service"] == "WATER METRO"
    assert legs[1]["minutes"] + legs[1]["wait_min"] == summary["route_minutes"]

    assert len(properties["amphibious"]["transfers"]) == 2
    kinds = [feature["properties"].get("kind") for feature in body["features"]]
    assert kinds.count("water-leg") == 1
    assert kinds.count("transfer-node") == 2
    assert kinds.count("route") == 1

    water_leg = next(
        feature for feature in body["features"] if feature["properties"]["kind"] == "water-leg"
    )
    assert water_leg["geometry"]["coordinates"][0] == pytest.approx([76.3200, 9.9678])

    assert elapsed_ms < 400, f"amphibious route took {elapsed_ms:.0f} ms"


def test_amphibious_off_keeps_the_all_road_route(client) -> None:
    road = matrix(client, origin="Vyttila", destination="Fort Kochi")
    assert road["properties"]["summary"]["mode"] == "road"
    assert road["properties"]["summary"]["route_minutes"] == 29.0
    assert road["properties"]["amphibious"]["used"] is False


def test_amphibious_route_latency_p95_stays_under_400ms(client) -> None:
    samples = []
    for _ in range(40):
        started = time.perf_counter()
        body = matrix(client, origin="Vyttila", destination="Fort Kochi", amphibious="true")
        samples.append((time.perf_counter() - started) * 1000)
        assert body["properties"]["summary"]["mode"] == "amphibious"
    samples.sort()
    p95 = samples[int(len(samples) * 0.95) - 1]
    print(f"amphibious p95 {p95:.1f} ms, max {samples[-1]:.1f} ms")
    assert p95 < 400, f"amphibious p95 {p95:.0f} ms exceeds the 400 ms budget"


def test_unknown_vehicle_and_malformed_amphibious_flag_are_rejected(client) -> None:
    response = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "vehicle": "hovercraft"},
    )
    assert response.status_code == 400
    assert "wading table" in response.json()["detail"]

    response = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "amphibious": "maybe"},
    )
    assert response.status_code == 422


def test_snapshot_carries_the_hydro_and_multimodal_layers(client) -> None:
    inject(client)
    snapshot = client.get("/api/v1/chart/snapshot").json()

    assert set(snapshot["vehicles"]) >= {"scooter", "hatchback", "sedan", "suv", "any"}
    assert snapshot["vehicles"]["scooter"]["wading_mm"] == 150
    assert snapshot["vehicles"]["suv"]["wading_mm"] == 550
    assert snapshot["water"]["boarding_wait_min"] == 6.0
    assert len(snapshot["water"]["terminals"]) == 6
    assert snapshot["canals"]["sluice"]["canal"] == "MULLASSERY CANAL"
    assert snapshot["hydro"]["backflow_mm"] == 250.0
    assert snapshot["hydro"]["depths_mm"]["MG Road"] > snapshot["hydro"]["depths_mm"]["Kakkanad"]
    assert len(snapshot["canals"]["canals"][0]["curve"]) == 10


def test_unreachable_clearance_is_reported_as_no_safe_corridor(client) -> None:
    inject(
        client,
        {
            "water_level_m": 2.5,
            "predicted_level_m": 2.5,
            "rainfall_24h_mm": 600.0,
            "intensity_mm_per_hr": 180.0,
            "canal_backflow_mm": 600.0,
        },
    )
    body = matrix(client, vehicle="scooter")
    properties = body["properties"]
    summary = properties["summary"]

    assert summary["reachable"] is False
    assert summary["route_minutes"] is None
    assert properties["hydro"]["safe"] is False
    assert properties["hydro"]["reachable"] is False
    assert summary["advisory"] == "NO WADING-SAFE CORRIDOR"
    kinds = [feature["properties"].get("kind") for feature in body["features"]]
    assert "route" not in kinds
