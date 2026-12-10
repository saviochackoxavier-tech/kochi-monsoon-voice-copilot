"""Hydro-clearance, sluice countdown and amphibious stitch in a real browser."""

from __future__ import annotations

pytestmark = __import__("pytest").mark.e2e

HYDRO_EVENT = {
    "water_level_m": 1.22,
    "predicted_level_m": 1.42,
    "rainfall_24h_mm": 120.0,
    "intensity_mm_per_hr": 40.0,
    "canal_backflow_mm": 250.0,
}

SLUICE_JS = """
() => {
  const bar = document.querySelector("#sluice-bar");
  const time = document.querySelector("#sluice-time");
  const label = document.querySelector("#sluice-label");
  return {
    hidden: bar.hidden,
    state: bar.getAttribute("data-state"),
    time: time.textContent,
    label: label.textContent,
    font: getComputedStyle(time).fontFamily,
    weight: getComputedStyle(time).fontWeight,
    color: getComputedStyle(time).color,
  };
}
"""

MATRIX_JS = """
() => {
  const matrix = window.__kochi.matrix;
  return {
    properties: matrix.properties,
    kinds: matrix.features.map((feature) => feature.properties.kind),
    renderMode: window.__kochi.lastComputeMode,
    computeMs: window.__kochi.lastComputeMs,
  };
}
"""


def inject(api, payload: dict | None = None) -> None:
    response = api.post("/api/v1/sim/scenario", json=payload or HYDRO_EVENT)
    assert response.status_code == 200, response.text


def plot(track, origin: str, destination: str, vehicle: str) -> dict:
    track.page.select_option("#vehicle", vehicle)
    track.plot(origin, destination)
    return track.page.evaluate(MATRIX_JS)


def test_sluice_countdown_bar_reports_the_lock_and_overflow(desktop, api) -> None:
    inject(api)
    desktop.plot()

    bar = desktop.page.evaluate(SLUICE_JS)
    assert bar["hidden"] is False
    assert bar["state"] == "hazard"
    assert "GATE LOCKS" in bar["time"]
    assert "25 MIN" in bar["time"]
    assert "MULLASSERY CANAL" in bar["label"]
    assert "OVERFLOW IN 25 MIN" in bar["label"]
    assert "monospace" in bar["font"].lower()
    assert int(bar["weight"]) >= 700

    desktop.assert_clean_console()


def test_ev_scooter_and_suv_get_distinct_safe_routes_in_the_browser(desktop, api) -> None:
    inject(api)

    scooter = plot(desktop, "Edappally", "Thevara", "scooter")
    scooter_props = scooter["properties"]
    scooter_path = scooter_props["summary"]["path"]
    assert scooter_props["vehicle"]["wading_mm"] == 150
    assert scooter_props["hydro"]["safe"] is True
    assert scooter_props["hydro"]["path_max_depth_mm"] <= 150
    assert "MG Road" not in scooter_path
    assert "Marine Drive" in scooter_path
    assert scooter_props["summary"]["advisory"] == "HYDRO-CLEARANCE DETOUR ACTIVE"
    assert "150 MM" in desktop.page.text_content("#clearance-note")

    assert "HYDRO-CLEARANCE DETOUR ACTIVE" in desktop.page.text_content("#route-status").upper()

    suv = plot(desktop, "Edappally", "Thevara", "suv")
    suv_props = suv["properties"]
    suv_path = suv_props["summary"]["path"]
    assert suv_props["vehicle"]["wading_mm"] == 550
    assert suv_props["hydro"]["safe"] is True
    assert 150 < suv_props["hydro"]["path_max_depth_mm"] <= 550
    assert "MG Road" in suv_path
    assert suv_path != scooter_path
    assert suv_props["summary"]["route_minutes"] < scooter_props["summary"]["route_minutes"]

    # The chart still draws a single advised route plus the orange hazard layer.
    assert desktop.page.locator("path.route-line").count() == 1
    assert desktop.page.locator("path.hazard-vector").count() >= 1
    stroke = desktop.page.eval_on_selector(
        "path.hazard-vector", "el => getComputedStyle(el).stroke"
    )
    assert stroke == "rgb(255, 69, 0)"

    desktop.assert_clean_console()


def test_amphibious_water_metro_transfer_renders(desktop, api) -> None:
    result = plot(desktop, "Vyttila", "Fort Kochi", "suv")
    properties = result["properties"]
    summary = properties["summary"]

    assert summary["mode"] == "amphibious"
    assert properties["amphibious"]["used"] is True
    assert properties["amphibious"]["water_minutes"] == 18.0
    assert summary["route_minutes"] == 28.0
    assert result["kinds"].count("water-leg") == 1
    assert result["kinds"].count("transfer-node") == 2
    assert desktop.page.locator("path.water-line").count() == 1
    assert desktop.page.locator("path.route-line").count() == 1

    line = desktop.page.text_content("#multimodal-line").upper()
    assert "WATER METRO" in line
    assert "VYT TILA" not in line
    assert "VYTTILA" in line
    assert "FORT KOCHI" in line
    assert "CROSSING 18 MIN" in line
    assert "WAIT 10 MIN" in line
    assert "AMPHIBIOUS PONTOON HOP ACTIVE" in desktop.page.text_content("#route-status").upper()

    desktop.assert_clean_console()


def test_mobile_clearance_layout_and_console_are_clean(mobile, api) -> None:
    inject(api)
    result = plot(mobile, "Edappally", "Thevara", "scooter")
    page = mobile.page

    assert result["properties"]["hydro"]["safe"] is True
    assert "MG Road" not in result["properties"]["summary"]["path"]

    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 1, f"horizontal overflow of {overflow}px on a 390px phone"
    cls = page.evaluate("window.__cls")
    assert cls <= 0.05, f"cumulative layout shift {cls} exceeds the mobile budget"

    assert page.locator("#sluice-bar").is_visible()
    assert page.locator("#vehicle").is_visible()
    assert page.locator("#clearance-note").is_visible()
    assert page.locator("#download-pdf").is_visible()
    assert "HYDRO-CLEARANCE DETOUR ACTIVE" in page.text_content("#route-status").upper()

    mobile.assert_clean_console()
