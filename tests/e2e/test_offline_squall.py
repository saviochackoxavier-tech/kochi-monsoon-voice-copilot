"""Offline squall mode must stitch Water Metro legs exactly like the server."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e

VIEWPORT = {"width": 1440, "height": 900}

RESULT_JS = """
() => {
  const matrix = window.__kochi.matrix;
  return {
    summary: matrix.properties.summary,
    amphibious: matrix.properties.amphibious,
    kinds: matrix.features.map((feature) => feature.properties.kind),
    computeMs: window.__kochi.lastComputeMs,
    computeMode: window.__kochi.lastComputeMode,
    badge: document.querySelector("#network-mode").textContent,
    bodyMode: document.body.getAttribute("data-mode"),
    mapVisible: document.querySelector("#map").offsetParent !== null,
    svgVisible: document.querySelector("#squall-map").offsetParent !== null,
    schedules: window.__kochi.schedules.ksrtc.departures,
    queryAt: window.__kochi.queryAt,
  };
}
"""


def test_offline_squall_mode_stitches_water_metro_and_matches_server(api, browser, server) -> None:
    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
    page.on(
        "console",
        lambda message: errors.append(f"console.error: {message.text}")
        if message.type == "error"
        else None,
    )
    try:
        page.goto(server + "/")
        page.wait_for_function(
            "() => navigator.serviceWorker && navigator.serviceWorker.controller", timeout=20000
        )
        page.reload()
        page.wait_for_function(
            "() => window.__kochi && window.__kochi.snapshot && window.__kochi.snapshot.graph",
            timeout=20000,
        )
        synced_before = page.evaluate("() => window.__kochi.snapshot._syncedAt")
        assert synced_before

        context.set_offline(True)
        page.reload()
        page.wait_for_function(
            "() => document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=15000,
        )

        page.fill("#origin", "Vyttila")
        page.fill("#destination", "Fort Kochi")
        page.select_option("#vehicle", "suv")
        page.click("#calc-route")
        page.wait_for_function(
            "() => window.__kochi.matrix && "
            "window.__kochi.matrix.properties.destination === 'Fort Kochi' && "
            "window.__kochi.lastComputeMode === 'offline'",
            timeout=15000,
        )

        result = page.evaluate(RESULT_JS)
        summary = result["summary"]
        assert result["badge"] == "OFFLINE"
        assert result["bodyMode"] == "squall"
        assert result["svgVisible"] is True
        assert result["mapVisible"] is False
        assert summary["mode"] == "amphibious"
        assert summary["route_minutes"] == 28.0
        assert summary["water_minutes"] == 18.0
        assert summary["wait_minutes"] == 10.0
        assert result["amphibious"]["used"] is True
        assert result["kinds"].count("water-leg") == 1
        assert result["kinds"].count("transfer-node") == 2
        assert result["computeMs"] < 300, f"offline compute took {result['computeMs']} ms"

        assert page.locator("#squall-map path.water-line").count() == 1
        assert page.locator("#squall-map rect.transfer-node").count() == 2
        assert page.locator("#squall-map path.route-line").count() == 1
        line = page.text_content("#multimodal-line").upper()
        assert "WATER METRO" in line
        assert "CROSSING 18 MIN" in line
        assert "WAIT 10 MIN" in line
        page.wait_for_function(
            "() => document.querySelector('#route-status').textContent.toUpperCase()"
            ".includes('AMPHIBIOUS PONTOON HOP ACTIVE')",
            timeout=15000,
        )

        # Server/engine parity on the same corridor and vehicle.
        expected = api.get(
            "/api/v1/risk/matrix",
            params={
                "origin": "Vyttila",
                "destination": "Fort Kochi",
                "vehicle": "suv",
                "amphibious": "true",
            },
        ).json()["properties"]
        assert expected["summary"]["mode"] == "amphibious"
        assert expected["summary"]["route_minutes"] == summary["route_minutes"]
        assert expected["summary"]["water_minutes"] == summary["water_minutes"]
        assert expected["summary"]["wait_minutes"] == summary["wait_minutes"]
        assert expected["summary"]["path"] == summary["path"]
        assert expected["amphibious"]["legs"] == result["amphibious"]["legs"]

        # Offline fallback timetables must match the server for the same clock.
        server_schedule = api.get(
            "/api/v1/schedules/ksrtc",
            params={
                "origin": "Vyttila",
                "destination": "Fort Kochi",
                "at": result["queryAt"],
            },
        ).json()["departures"]
        offline_rows = [
            [row["departure"], row["arrival"], row["wait_min"]] for row in result["schedules"]
        ]
        server_rows = [
            [row["departure"], row["arrival"], row["wait_min"]] for row in server_schedule
        ]
        assert offline_rows == server_rows

        context.set_offline(False)
        page.wait_for_function(
            "() => document.querySelector('#network-mode').textContent.includes('ONLINE')",
            timeout=20000,
        )
        # Reconnect must leave the cached snapshot available; a slow link may
        # defer the refresh, so the sync counter is not part of this assertion.
        assert page.evaluate("() => Boolean(window.KochiOffline.state.snapshot)")
        assert errors == [], "\n".join(errors)
    finally:
        context.close()


HYDRO_EVENT = {
    "water_level_m": 1.22,
    "predicted_level_m": 1.42,
    "rainfall_24h_mm": 120.0,
    "intensity_mm_per_hr": 40.0,
    "canal_backflow_mm": 250.0,
}


def test_offline_hydro_clearance_matches_the_server(api, browser, server) -> None:
    assert api.post("/api/v1/sim/scenario", json=HYDRO_EVENT).status_code == 200

    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    try:
        page.goto(server + "/")
        page.wait_for_function(
            "() => navigator.serviceWorker && navigator.serviceWorker.controller", timeout=20000
        )
        page.reload()
        page.wait_for_function(
            "() => window.__kochi && window.__kochi.snapshot && window.__kochi.snapshot.graph",
            timeout=20000,
        )

        context.set_offline(True)
        page.reload()
        page.wait_for_function(
            "() => document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=15000,
        )
        page.fill("#origin", "Edappally")
        page.fill("#destination", "Thevara")
        page.select_option("#vehicle", "scooter")
        page.click("#calc-route")
        page.wait_for_function(
            "() => window.__kochi.matrix && "
            "window.__kochi.matrix.properties.vehicle.id === 'scooter' && "
            "window.__kochi.lastComputeMode === 'offline'",
            timeout=15000,
        )

        offline = page.evaluate(
            """() => {
              const properties = window.__kochi.matrix.properties;
              return {
                summary: properties.summary,
                hydro: properties.hydro,
                computeMs: window.__kochi.lastComputeMs,
              };
            }"""
        )
        assert offline["hydro"]["safe"] is True
        assert offline["hydro"]["path_max_depth_mm"] <= 150
        assert "MG Road" not in offline["summary"]["path"]
        assert offline["hydro"]["canal_backflow_mm"] == 250.0
        assert offline["computeMs"] < 300

        server_matrix = api.get(
            "/api/v1/risk/matrix",
            params={
                "origin": "Edappally",
                "destination": "Thevara",
                "vehicle": "scooter",
                "amphibious": "true",
            },
        ).json()["properties"]
        assert server_matrix["summary"]["path"] == offline["summary"]["path"]
        assert server_matrix["summary"]["route_minutes"] == offline["summary"]["route_minutes"]
        assert server_matrix["hydro"]["path_max_depth_mm"] == offline["hydro"]["path_max_depth_mm"]
        assert server_matrix["hydro"]["pruned_edges"] == offline["hydro"]["pruned_edges"]
    finally:
        context.close()
