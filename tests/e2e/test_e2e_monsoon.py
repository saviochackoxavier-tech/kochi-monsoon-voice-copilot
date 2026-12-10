"""End-to-end monsoon surge scenarios against the real backend.

Each scenario injects the 120 mm/hr Ernakulam cloudburst + 1.4 m Cochin Port
high tide through the backend, then drives the chart in a real browser.
"""

from __future__ import annotations

import re
import time

import pytest

pytestmark = pytest.mark.e2e

EXTREME = {
    "water_level_m": 1.4,
    "predicted_level_m": 1.55,
    "rainfall_24h_mm": 288.5,
    "intensity_mm_per_hr": 120.0,
}

TIMEOUT_SURGE = {**EXTREME, "upstream": "timeout"}

FALLBACK_TIMINGS = ("/api/v1/schedules/ksrtc", "/api/v1/schedules/watermetro")


def inject(api, payload: dict | None = None) -> dict:
    response = api.post("/api/v1/sim/scenario", json=payload or EXTREME)
    assert response.status_code == 200, response.text
    return response.json()


def test_desktop_extreme_surge_reroutes_around_edappally_corridors(desktop, api) -> None:
    inject(api)
    desktop.plot()

    page = desktop.page
    assert page.title().startswith("Kochi Maritime")

    status = page.text_content("#route-status").upper()
    assert "SURGE DETOUR ACTIVE" in status

    # #FF4500 hazard vectors for every node past the hazard threshold.
    vectors = page.locator("path.hazard-vector")
    assert vectors.count() >= 6
    stroke = page.eval_on_selector("path.hazard-vector", "el => getComputedStyle(el).stroke")
    assert stroke == "rgb(255, 69, 0)"
    assert page.locator("path.route-line").count() == 1

    avoided = page.text_content("#avoided-list").upper()
    assert "MG ROAD" in avoided
    assert "SOUTH RAILWAY STATION" in avoided

    assert re.search(r"\b29 MIN\b", page.text_content("#advisory-line").upper())

    drawer = page.text_content("#drawer").upper()
    assert "KSRTC LOW FLOOR" in drawer
    assert "WATER METRO" in drawer
    assert page.locator("#ksrtc-body tr").count() == 3
    assert page.locator("#metro-body tr").count() == 3

    desktop.assert_clean_console()


def test_mobile_extreme_surge_keeps_vectors_legible_and_layout_stable(mobile, api) -> None:
    inject(api)
    mobile.plot()

    page = mobile.page
    assert page.locator("path.hazard-vector").count() >= 6

    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 1, f"horizontal overflow of {overflow}px on a 390px phone"

    cls = page.evaluate("window.__cls")
    assert cls <= 0.05, f"cumulative layout shift {cls} exceeds the mobile budget"

    assert page.locator("#drawer").is_visible()
    assert page.locator("#download-pdf").is_visible()
    assert "SURGE DETOUR ACTIVE" in page.text_content("#route-status").upper()

    mobile.assert_clean_console()


def test_fallback_timings_sync_exactly_with_the_api(mobile, api) -> None:
    inject(api)
    mobile.plot()
    page = mobile.page

    query_at = page.evaluate("window.__kochi.queryAt")
    assert isinstance(query_at, str) and query_at

    rows = page.eval_on_selector_all(
        "#ksrtc-body tr", "rows => rows.map(r => [r.dataset.departure, r.dataset.arrival, r.dataset.service])"
    )
    assert rows, "KSRTC fallback drawer is empty"

    params = {"origin": "Edappally", "destination": "Thevara", "at": query_at}
    for path, body_id in (
        ("/api/v1/schedules/ksrtc", "#ksrtc-body"),
        ("/api/v1/schedules/watermetro", "#metro-body"),
    ):
        payload = api.get(path, params=params).json()
        expected = [
            [row["departure"], row["arrival"], payload["service"]]
            for row in payload["departures"]
        ]
        actual = page.eval_on_selector_all(
            f"{body_id} tr",
            "rows => rows.map(r => [r.dataset.departure, r.dataset.arrival, r.dataset.service])",
        )
        assert actual == expected, f"{path} render drifted from the payload"

    assert page.locator("#metro-body tr").count() >= 1
    mobile.assert_clean_console()


def test_pdf_hazard_brief_has_valid_binary_structure(desktop, api) -> None:
    inject(api)
    desktop.plot()
    page = desktop.page

    api_pdf = api.get(
        "/api/v1/brief/pdf", params={"origin": "Edappally", "destination": "Thevara"}
    )
    assert api_pdf.status_code == 200
    assert api_pdf.headers["content-type"] == "application/pdf"
    api_bytes = api_pdf.content
    assert api_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in api_bytes[-2048:]

    with page.expect_download() as download_info:
        page.click("#download-pdf")
    download = download_info.value
    downloaded = download.path()
    assert downloaded is not None

    from pathlib import Path

    payload = Path(downloaded).read_bytes()
    assert payload.startswith(b"%PDF-")
    assert payload.strip().endswith(b"%%EOF")
    assert len(payload) > 4000
    assert b"/Count 1" in payload
    assert re.search(rb"/Type\s*/Page[^s]", payload)

    download.cancel()
    desktop.assert_clean_console()


def test_whatsapp_hazard_brief_text_is_uncorrupted(desktop, api) -> None:
    inject(api)
    desktop.plot()
    page = desktop.page

    page.click("#prep-whatsapp")
    page.wait_for_selector("#whatsapp-preview:not([hidden])")

    preview = page.text_content("#whatsapp-preview")
    query_at = page.evaluate("window.__kochi.queryAt")
    assert preview == api.get(
        "/api/v1/brief/whatsapp",
        params={"origin": "Edappally", "destination": "Thevara", "at": query_at},
    ).text

    for char in ("*", "_", "~", "`"):
        assert char not in preview
    for token in ("KOCHI MONSOON ADVISORY", "EDAPPALLY TO THEVARA", "0484 242 0000", "SEVERE"):
        assert token in preview.upper()

    desktop.assert_clean_console()


def test_cached_readings_keep_end_to_end_latency_under_budget(desktop, api) -> None:
    inject(api, TIMEOUT_SURGE)
    page = desktop.page

    started = time.perf_counter()
    page.fill("#origin", "Edappally")
    page.fill("#destination", "Thevara")
    page.click("#calc-route")
    page.wait_for_function(
        "() => document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
        timeout=8000,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000
    print(f"degraded route plotted in {elapsed_ms:.0f} ms")

    status = page.text_content("#route-status").upper()
    assert "CACHED READINGS" in status
    assert elapsed_ms < 1500, f"degraded route took {elapsed_ms:.0f} ms"

    assert page.locator("#degraded-banner").is_visible()
    assert page.locator("path.hazard-vector").count() >= 6
    assert "SURGE DETOUR ACTIVE" in status

    desktop.assert_clean_console()
