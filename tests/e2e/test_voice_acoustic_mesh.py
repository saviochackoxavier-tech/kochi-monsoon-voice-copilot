"""Browser journeys for the loop-9 instruments.

Voice: a Malayalam typed command must drive the chart through the WS bridge.
Acoustic: an injected FFT/barometer microburst must repaint a hazard reroute.
Mesh: two tabs relay a signed delta offline, flush on reconnection and the
server must accept the retransmission once and then report it as a duplicate.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e

VIEWPORT = {"width": 1440, "height": 900}

READY = (
    "() => Boolean(window.__kochi && window.KochiVoice && "
    "window.__kochiSense && window.__kochiMesh)"
)


def _watch(page) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
    page.on(
        "console",
        lambda message: errors.append(f"console.error: {message.text}")
        if message.type == "error"
        else None,
    )
    return errors


def _open(browser, server):
    context = browser.new_context(
        viewport=VIEWPORT, timezone_id="Asia/Kolkata", locale="en-IN"
    )
    page = context.new_page()
    errors = _watch(page)
    page.goto(server + "/")
    page.wait_for_function(READY, timeout=20000)
    return context, page, errors


def _plot(page, origin: str, destination: str, vehicle: str) -> None:
    page.fill("#origin", origin)
    page.fill("#destination", destination)
    page.select_option("#vehicle", vehicle)
    page.click("#calc-route")
    page.wait_for_function(
        "() => window.__kochi.matrix && "
        "document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
        timeout=15000,
    )


def test_typed_malayalam_command_routes_the_chart(browser, server) -> None:
    context, page, errors = _open(browser, server)
    try:
        assert page.text_content("#voice-mode") == "LOCAL"
        assert page.locator("#voice-wave").is_visible()

        page.fill("#voice-text", "വൈറ്റിലയിൽ നിന്ന് ഫോർട്ട് കൊച്ചിയിലേക്ക് സ്കൂട്ടർ")
        page.click("#voice-send")
        page.wait_for_function(
            "() => document.querySelector('#voice-status').textContent.includes('VOICE ROUTE')",
            timeout=20000,
        )
        page.wait_for_function(
            "() => document.getElementById('origin').value === 'Vyttila' && "
            "document.getElementById('destination').value === 'Fort Kochi' && "
            "document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=20000,
        )
        assert page.input_value("#vehicle") == "scooter"
        assert page.evaluate("() => window.__kochi.lastComputeMode") == "online"

        summary = page.evaluate("() => window.__kochi.matrix.properties.summary")
        assert summary["mode"] == "amphibious"
        assert summary["route_minutes"] == 28.0
        assert summary["water_minutes"] == 18.0

        transcript = page.text_content("#voice-transcript").upper()
        assert "CO-PILOT" in transcript
        assert page.locator(".voice-line").count() >= 2
        assert page.get_attribute("#voice-status", "data-tone") == "hazard"
        assert errors == [], "\n".join(errors)
    finally:
        context.close()


def test_acoustic_microburst_repaints_a_hazard_reroute(browser, server, api) -> None:
    context, page, errors = _open(browser, server)
    try:
        _plot(page, "Edappally", "Thevara", "scooter")
        before = page.evaluate("() => window.__kochi.matrix.properties.summary.path")
        assert "MG Road" in before

        result = page.evaluate(
            """() => window.__kochiSense.inject({
              band_energy_dbfs: [-24.0, -20.0, -18.0, -22.0, -26.0],
              spectral_flatness: 0.71,
              pressure_delta_hpa: -2.4,
              pressure_slope_hpa_s: -0.9,
              window_ms: 750,
              node: "MG Road",
            })"""
        )
        assert result["confirmed"] is True
        assert "packet" in result
        assert "device_token" not in result

        page.wait_for_function(
            "() => { const matrix = window.__kochi.matrix; return matrix && "
            "matrix.properties.summary.path.indexOf('MG Road') === -1; }",
            timeout=20000,
        )
        page.wait_for_function(
            "() => document.querySelector('#route-status').textContent.includes("
            "'HYDRO-CLEARANCE DETOUR ACTIVE')",
            timeout=15000,
        )
        properties = page.evaluate("() => window.__kochi.matrix.properties")
        assert properties["summary"]["path_max_depth_mm"] <= 150
        assert page.get_attribute("#route-status", "data-tone") == "hazard"
        assert "MICROBURST CONFIRMED" in page.text_content("#acoustic-status")
        assert "RELAY DELTA" in page.text_content("#acoustic-readout")
        assert page.get_attribute("#acoustic-bar", "data-state") == "hazard"

        state = api.get("/api/v1/mesh/state").json()
        assert state["nodes"]["MG Road"] >= 1
        assert api.get("/api/v1/acoustic/status").json()["raw_audio_accepted"] is False
        assert errors == [], "\n".join(errors)
    finally:
        context.close()


def test_mesh_relays_offline_and_flushes_without_duplicates(browser, server, api) -> None:
    context = browser.new_context(viewport=VIEWPORT)
    page_a = context.new_page()
    page_b = context.new_page()
    errors = _watch(page_a) + _watch(page_b)
    try:
        for page in (page_a, page_b):
            page.goto(server + "/")
            page.wait_for_function(READY, timeout=20000)
        page_a.wait_for_function(
            "() => Boolean(localStorage.getItem('kochi-mesh-key'))", timeout=15000
        )
        assert page_a.evaluate("() => window.__kochiMesh.deviceId()") != page_b.evaluate(
            "() => window.__kochiMesh.deviceId()"
        )

        context.set_offline(True)
        record = page_a.evaluate(
            "() => window.__kochiMesh.queueDelta({node: 'Thevara', depth_mm: 260, ttl_s: 600})"
        )
        assert record["node"] == "Thevara"
        assert record["depth_mm"] == 260
        assert len(record["packet"]) <= 700  # 60 raw bytes in base64

        page_b.wait_for_function(
            "() => window.__kochiMesh.loadQueue().length === 1", timeout=15000
        )
        peer = page_b.evaluate("() => window.__kochiMesh.loadQueue()[0]")
        assert peer["id"] == record["id"]
        assert peer["packet"] == record["packet"]

        assert page_a.evaluate("() => window.__kochiMesh.flush()") is None
        assert "OFFLINE" in page_a.text_content("#mesh-status")

        context.set_offline(False)
        page_a.wait_for_function(
            "() => document.querySelector('#mesh-status').textContent.includes('SYNCED')",
            timeout=20000,
        )
        state = api.get("/api/v1/mesh/state").json()
        assert state["nodes"]["Thevara"] == 260

        # A retransmission after reconnection is a duplicate, never a second delta.
        replay = api.post(
            "/api/v1/mesh/sync", json={"packets": [record["packet"]]}
        ).json()
        assert replay["report"]["accepted"] == 0
        assert replay["report"]["duplicates"] == 1
        assert replay["state"]["nodes"]["Thevara"] == 260

        assert errors == [], "\n".join(errors)
    finally:
        context.close()
