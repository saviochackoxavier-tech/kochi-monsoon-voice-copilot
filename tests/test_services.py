"""Risk model, router, transit timings, upstream ingestion and the ledger."""

from __future__ import annotations

import asyncio
import datetime as dt

import httpx
import pytest

from app import config
from app.core import graph
from app.services import rainfall_service, risk_service, scenario, tide_service, transit_service
from app.services.waterlogging_service import create_report, nearby_reports
from app.schemas import WaterloggingReportIn


EXTREME_TIDE = 1.4
EXTREME_RAIN = 288.5


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.invalid")
            raise httpx.HTTPStatusError("bad status", request=request, response=httpx.Response(self.status_code))

    def json(self):
        return self._payload


class _FakeClient:
    payload = {}
    calls = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, params=None):
        _FakeClient.calls.append((url, params))
        if isinstance(_FakeClient.payload, Exception):
            raise _FakeClient.payload
        return _FakeResponse(_FakeClient.payload)


@pytest.fixture()
def fake_httpx(monkeypatch):
    _FakeClient.calls = []

    def factory(*args, **kwargs):
        return _FakeClient()

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    yield _FakeClient
    _FakeClient.payload = {}


# --------------------------------------------------------------------- risk


def test_risk_index_monotonic_in_tide_and_rain() -> None:
    node = graph.NODES["MG Road"]
    calm = risk_service.node_risk(node, 0.8, 5.0)
    rising = risk_service.node_risk(node, 1.4, 5.0)
    surge = risk_service.node_risk(node, 1.4, 288.5)
    assert calm < rising < surge


def test_risk_index_is_clamped() -> None:
    node = graph.NODES["MG Road"]
    assert 0.0 <= risk_service.node_risk(node, 99.0, 9999.0) <= 1.0


@pytest.mark.parametrize(
    "index,level",
    [
        (0.95, "severe"),
        (0.85, "severe"),
        (0.84, "high"),
        (0.70, "high"),
        (0.69, "moderate"),
        (0.50, "moderate"),
        (0.49, "low"),
        (0.0, "low"),
    ],
)
def test_risk_levels(index, level) -> None:
    assert risk_service.risk_level(index) == level


def test_extreme_matrix_reroutes_around_flooded_corridors() -> None:
    matrix = risk_service.build_matrix("Edappally", "Thevara", EXTREME_TIDE, EXTREME_RAIN)
    summary = matrix["properties"]["summary"]
    assert summary["detour_active"] is True
    assert "MG Road" in summary["avoided"]
    assert "South Railway Station" in summary["avoided"]
    assert "Marine Drive" in summary["path"]
    assert summary["route_minutes"] > summary["direct_minutes"]
    assert summary["level"] == "high"

    kinds = {}
    for feature in matrix["features"]:
        kinds.setdefault(feature["properties"]["kind"], []).append(feature)
    assert len(kinds["node"]) == len(graph.NODES)
    assert len(kinds["hazard-vector"]) >= 5
    assert len(kinds["route"]) == 1
    assert len(kinds["direct"]) == 1

    hazard = kinds["hazard-vector"][0]["properties"]
    assert hazard["risk_level"] in {"high", "severe"}
    assert hazard["bearing_deg"] == risk_service.HAZARD_BEARING_DEG


def test_calm_matrix_keeps_direct_corridor() -> None:
    matrix = risk_service.build_matrix("Edappally", "Thevara", 1.0, 12.0)
    summary = matrix["properties"]["summary"]
    assert summary["detour_active"] is False
    assert summary["avoided"] == []
    assert summary["path"] == [
        "Edappally",
        "Kaloor",
        "MG Road",
        "South Railway Station",
        "Thevara",
    ]
    assert all(f["properties"]["kind"] != "direct" for f in matrix["features"])


def test_matrix_aliases_and_unknown_nodes() -> None:
    assert risk_service.build_matrix("m.g. road", "thevara", 1.0, 5.0)["properties"]["origin"] == "MG Road"
    with pytest.raises(graph.UnknownNodeError):
        graph.resolve_node("Atlantis")
    with pytest.raises(graph.UnknownNodeError):
        graph.resolve_node("")


def test_route_penalty_fallback_when_every_path_is_blocked() -> None:
    risks = {name: 0.99 for name in graph.NODES}
    plan = graph.route("Edappally", "Thevara", risks)
    assert plan["penalty_fallback"] is True
    assert plan["path"][0] == "Edappally"
    assert plan["path"][-1] == "Thevara"


def test_shortest_path_same_node() -> None:
    assert graph.shortest_path("Kaloor", "Kaloor") == (["Kaloor"], 0.0)


# ------------------------------------------------------------------ transit


def test_next_departures_before_first_service() -> None:
    at = dt.datetime(2026, 6, 1, 5, 0, tzinfo=dt.timezone.utc)
    rows = transit_service.next_departures(at, "05:40", 20, 45, 3)
    assert [r["departure"] for r in rows] == ["05:40", "06:00", "06:20"]
    assert rows[0]["arrival"] == "06:25"


def test_next_departures_rounds_up_to_the_next_service() -> None:
    at = dt.datetime(2026, 6, 1, 6, 7, tzinfo=dt.timezone.utc)
    rows = transit_service.next_departures(at, "05:40", 20, 45, 2)
    assert [r["departure"] for r in rows] == ["06:20", "06:40"]
    assert rows[0]["wait_min"] == 13


def test_next_departures_wraps_midnight() -> None:
    at = dt.datetime(2026, 6, 1, 23, 55, tzinfo=dt.timezone.utc)
    rows = transit_service.next_departures(at, "05:40", 20, 45, 2)
    assert rows[0]["departure"] == "00:00"
    assert rows[1]["departure"] == "00:20"


def test_schedule_payloads_are_deterministic() -> None:
    at = dt.datetime(2026, 6, 1, 7, 5, tzinfo=dt.timezone.utc)
    first = transit_service.ksrtc_schedule("Edappally", "Thevara", at)
    second = transit_service.ksrtc_schedule("Edappally", "Thevara", at)
    assert first == second
    assert first["source"] == "static-fallback"
    assert len(first["departures"]) == 3

    metro = transit_service.watermetro_schedule("Edappally", "Thevara", at)
    assert metro["departures"][0]["departure"] == "07:30"
    assert metro["service"] == "WATER METRO"


# ------------------------------------------------------------------ ledger


def test_waterlogging_roundtrip(db) -> None:
    from app.database import get_session

    session = next(get_session())
    try:
        create_report(
            session,
            WaterloggingReportIn(lat=9.97, lon=76.29, depth_cm=45, reporter="citizen_1", verified=True),
        )
        create_report(
            session,
            WaterloggingReportIn(lat=10.50, lon=76.90, depth_cm=10, reporter="citizen_far"),
        )
        nearby = nearby_reports(session, 9.97, 76.29, 2500)
        assert len(nearby) == 1
        assert nearby[0]["reporter"] == "citizen_1"
        assert nearby[0]["distance_m"] < 50
    finally:
        session.close()


def test_nearby_reports_tolerates_malformed_centre(db) -> None:
    from app.database import get_session

    session = next(get_session())
    try:
        assert nearby_reports(session, float("nan"), 76.29, 1000) == []
        assert nearby_reports(session, "x", 76.29, 1000) == []
        assert nearby_reports(session, 9.97, 76.29, "big") == []
    finally:
        session.close()


# ----------------------------------------------------------------- upstream


def test_live_tide_parses_noaa_payload(fake_httpx) -> None:
    fake_httpx.payload = {"data": [{"t": "2026-06-01 03:00", "v": "1.432", "s": "1.450"}]}
    reading = asyncio.run(tide_service.fetch_live_water_level())
    assert reading["water_level_m"] == 1.432
    assert reading["predicted_level_m"] == 1.45
    assert reading["source"] == "noaa-coops"
    assert reading["degraded"] is False
    assert reading["observed_at"] == "2026-06-01T03:00Z"


def test_live_tide_empty_feed_raises(fake_httpx) -> None:
    fake_httpx.payload = {"data": []}
    with pytest.raises(tide_service.UpstreamUnavailable):
        asyncio.run(tide_service.fetch_live_water_level())


def test_live_tide_network_error_raises(fake_httpx) -> None:
    fake_httpx.payload = httpx.ConnectError("boom")
    with pytest.raises(tide_service.UpstreamUnavailable):
        asyncio.run(tide_service.fetch_live_water_level())


def test_tide_history_parses_samples(fake_httpx) -> None:
    fake_httpx.payload = {
        "data": [
            {"t": "2026-06-01 01:00", "v": "1.1"},
            {"t": "2026-06-01 02:00", "v": "1.2"},
        ]
    }
    samples = asyncio.run(tide_service.fetch_tide_history(hours=2))
    assert len(samples) == 2
    assert samples[0]["water_level_m"] == 1.1
    assert samples[1]["station"] == "Cochin Port"


def test_rainfall_parses_open_meteo_payload(fake_httpx) -> None:
    fake_httpx.payload = {"hourly": {"precipitation": [0.0, 2.5, 4.0, None]}}
    reading = asyncio.run(rainfall_service.fetch_latest_rainfall(9.97, 76.29))
    assert reading["rainfall_24h_mm"] == 6.5
    assert reading["intensity_mm_per_hr"] == 4.0
    assert reading["source"] == "open-meteo"


def test_rainfall_empty_payload_raises(fake_httpx) -> None:
    fake_httpx.payload = {"hourly": {"precipitation": []}}
    with pytest.raises(tide_service.UpstreamUnavailable):
        asyncio.run(rainfall_service.fetch_latest_rainfall(9.97, 76.29))


def test_simulated_timeout_raises_quickly() -> None:
    scenario.apply({"upstream": "timeout", "water_level_m": 1.4})
    with pytest.raises(tide_service.UpstreamUnavailable):
        asyncio.run(tide_service.fetch_live_water_level())


def test_scenario_overrides_and_cache() -> None:
    scenario.apply({"water_level_m": 1.4, "rainfall_24h_mm": 288.5, "intensity_mm_per_hr": 120.0})
    tide = asyncio.run(tide_service.fetch_live_water_level())
    rain = asyncio.run(rainfall_service.fetch_latest_rainfall(9.97, 76.29))
    assert tide["water_level_m"] == 1.4
    assert rain["rainfall_24h_mm"] == 288.5
    assert tide_service.cached_reading()["degraded"] is True
    assert rainfall_service.cached_reading()["rainfall_24h_mm"] == 288.5


def test_scenario_requires_qa_mode(monkeypatch) -> None:
    monkeypatch.setattr(config, "SIMULATION_ENABLED", False)
    with pytest.raises(scenario.SimulationDisabled):
        scenario.apply({"water_level_m": 1.4})
