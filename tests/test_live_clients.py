"""Live IMD / INCOIS / drainage clients and the tide source chain."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app import config
from app.services import live_clients, rainfall_service, tide_service
from app.services.errors import UpstreamUnavailable


class _FakeResponse:
    def __init__(self, payload=None, text="", status_code=200, content_type="application/json"):
        self._payload = payload
        self.text = text
        self.status_code = status_code
        self.headers = {"content-type": content_type}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.invalid")
            raise httpx.HTTPStatusError(
                "bad status", request=request, response=httpx.Response(self.status_code)
            )

    def json(self):
        return self._payload


class _FakeClient:
    response = _FakeResponse({})
    calls = []
    error = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, params=None, headers=None):
        _FakeClient.calls.append({"url": url, "params": params, "headers": headers or {}})
        if _FakeClient.error is not None:
            raise _FakeClient.error
        return _FakeClient.response


@pytest.fixture()
def fake_httpx(monkeypatch):
    _FakeClient.calls = []
    _FakeClient.error = None
    _FakeClient.response = _FakeResponse({})
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: _FakeClient())
    yield _FakeClient
    _FakeClient.calls = []
    _FakeClient.error = None


# --------------------------------------------------------------------------- #
# IMD
# --------------------------------------------------------------------------- #


def test_imd_parser_reads_daily_rainfall() -> None:
    parsed = live_clients.parse_imd_payload(
        {"data": [{"Date": "2026-06-01", "Station_Name": "Kochi", "Rainfall": "12.4 mm"}]}
    )
    assert parsed["rainfall_24h_mm"] == 12.4
    assert parsed["intensity_mm_per_hr"] == 0.52


def test_imd_parser_ignores_probability_fields() -> None:
    parsed = live_clients.parse_imd_payload(
        {"forecast": [{"rainfall_probability": "95", "rainfall_mm": 8}]}
    )
    assert parsed["rainfall_24h_mm"] == 8


def test_imd_parser_rejects_payloads_without_rainfall() -> None:
    with pytest.raises(UpstreamUnavailable):
        live_clients.parse_imd_payload({"data": [{"Temperature": 29}]})


def test_imd_client_sends_bearer_token(fake_httpx, monkeypatch) -> None:
    monkeypatch.setattr(config, "IMD_TOKEN", "imd-secret")
    fake_httpx.response = _FakeResponse({"data": [{"Rainfall": 21.0}]})
    reading = asyncio.run(live_clients.fetch_imd_rainfall("43353"))
    assert reading["rainfall_24h_mm"] == 21.0
    assert reading["source"] == "imd-cityforecast"
    assert fake_httpx.calls[0]["headers"]["Authorization"] == "Bearer imd-secret"
    assert fake_httpx.calls[0]["params"] == {"id": "43353"}


def test_imd_client_wraps_http_errors(fake_httpx) -> None:
    fake_httpx.error = httpx.ConnectTimeout("slow")
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(live_clients.fetch_imd_rainfall())


def test_rainfall_prefers_imd_then_falls_back_to_open_meteo(fake_httpx, monkeypatch) -> None:
    monkeypatch.setattr(config, "IMD_TOKEN", "imd-secret")
    fake_httpx.error = httpx.ConnectError("imd down")
    monkeypatch.setattr(
        live_clients,
        "fetch_imd_rainfall",
        lambda *a, **k: _raise(UpstreamUnavailable("imd down")),
    )
    fake_httpx.error = None
    fake_httpx.response = _FakeResponse({"hourly": {"precipitation": [0.0, 1.0, 2.0]}})
    reading = asyncio.run(rainfall_service.fetch_latest_rainfall(9.97, 76.29))
    assert reading["source"] == "open-meteo"
    assert reading["rainfall_24h_mm"] == 3.0


async def _raise(exc: BaseException):
    raise exc


# --------------------------------------------------------------------------- #
# INCOIS
# --------------------------------------------------------------------------- #


def test_incois_parser_handles_json_envelope() -> None:
    body = '{"data": [{"t": "2026-06-01 03:00", "v": "1.432", "s": "1.450"}]}'
    reading = live_clients.parse_incois_payload(body, "application/json")
    assert reading["water_level_m"] == 1.432
    assert reading["predicted_level_m"] == 1.45
    assert reading["observed_at"] == "2026-06-01T03:00Z"
    assert reading["source"] == "incois-pat"


def test_incois_parser_handles_csv_table() -> None:
    body = "time,water_level_m\n2026-06-01T00:00:00,1.10\n2026-06-01T03:00:00,1.38\n"
    reading = live_clients.parse_incois_payload(body, "text/csv")
    assert reading["water_level_m"] == 1.38
    assert reading["observed_at"].startswith("2026-06-01T03:00:00")


def test_incois_parser_accepts_flat_object() -> None:
    reading = live_clients.parse_incois_payload('{"water_level_m": 1.22}', "application/json")
    assert reading["water_level_m"] == 1.22


@pytest.mark.parametrize("body", ["", "time,level\n", "{}", "not json at all"])
def test_incois_parser_rejects_unusable_payloads(body) -> None:
    with pytest.raises(UpstreamUnavailable):
        live_clients.parse_incois_payload(body, "application/json")


def test_tide_prefers_configured_incois_source(fake_httpx, monkeypatch) -> None:
    monkeypatch.setattr(config, "INCOIS_ENDPOINT", "https://incois.example/tides")
    fake_httpx.response = _FakeResponse(
        text='{"data": [{"t": "2026-06-01 03:00", "v": "1.36"}]}'
    )
    reading = asyncio.run(tide_service.fetch_live_water_level())
    assert reading["source"] == "incois-pat"
    assert reading["water_level_m"] == 1.36
    assert tide_service.cached_reading()["water_level_m"] == 1.36


def test_tide_falls_back_to_noaa_when_incois_fails(fake_httpx, monkeypatch) -> None:
    monkeypatch.setattr(config, "INCOIS_ENDPOINT", "https://incois.example/tides")
    monkeypatch.setattr(
        live_clients,
        "fetch_incois_tide",
        lambda: _raise(UpstreamUnavailable("incois down")),
    )
    fake_httpx.response = _FakeResponse({"data": [{"t": "2026-06-01 03:00", "v": "1.42"}]})
    reading = asyncio.run(tide_service.fetch_live_water_level())
    assert reading["source"] == "noaa-coops"
    assert reading["water_level_m"] == 1.42


# --------------------------------------------------------------------------- #
# drainage
# --------------------------------------------------------------------------- #


def test_drainage_parser_normalises_and_filters() -> None:
    logs = live_clients.parse_drainage_payload(
        {
            "logs": [
                {"lat": 9.97, "lon": 76.29, "depth_cm": 62, "reporter": "corp"},
                {"lat": 999, "lon": 76.29, "depth_cm": 10},
                {"latitude": "9.98", "longitude": "76.30", "water_level": 900},
            ]
        }
    )
    assert len(logs) == 2
    assert logs[0]["depth_cm"] == 62.0
    assert logs[1]["depth_cm"] == 500.0
    assert logs[1]["reporter"] == "drainage-feed"


def test_drainage_client_requires_configuration() -> None:
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(live_clients.fetch_drainage_logs())


def test_drainage_client_fetches_logs(fake_httpx, monkeypatch) -> None:
    monkeypatch.setattr(config, "DRAINAGE_ENDPOINT", "https://corp.example/drainage")
    fake_httpx.response = _FakeResponse({"logs": [{"lat": 9.97, "lon": 76.29, "depth_cm": 40}]})
    logs = asyncio.run(live_clients.fetch_drainage_logs())
    assert len(logs) == 1
    assert logs[0]["depth_cm"] == 40.0
