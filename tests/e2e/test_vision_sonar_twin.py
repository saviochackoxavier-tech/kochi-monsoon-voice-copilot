"""Browser journeys for the loop-10 instruments.

Gauge: a synthetic staff-gauge read must repaint the risk matrix and the twin.
Sonar: a synthetic 18 kHz echo must correlate to the right range, engine-like
broadband noise must be filtered, and only the clean echo may reroute the chart.
Twin: the 45-minute scrubber must animate future crests on desktop and mobile
without horizontal overflow or console errors.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e

VIEWPORT = {"width": 1440, "height": 900}

READY = (
    "() => Boolean(window.KochiTwin && window.__kochiGauges && "
    "window.__kochiSonar && window.__kochi)"
)

ECHO_SCRIPT = """
() => {
  const rate = 48000;
  const ref = KochiSonar.chirp(rate, 17000, 19000, 8);
  const lag = 588;
  const clean = new Float32Array(3360);
  for (let i = 0; i < ref.length; i += 1) { clean[lag + i] = ref[i] * 0.4; }
  for (let i = 0; i < clean.length; i += 1) { clean[i] += Math.sin(i * 12.9898) * 0.002; }
  const noisy = new Float32Array(3360);
  for (let i = 0; i < noisy.length; i += 1) {
    noisy[i] = Math.sin(i * 78.233) * 0.5 + Math.cos(i * 3.7) * 0.3;
  }
  return {
    clean: KochiSonar.analyse(ref, clean, rate),
    noisy: KochiSonar.analyse(ref, noisy, rate),
  };
}
"""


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


def _plot(page, origin: str = "Edappally", destination: str = "Thevara", vehicle: str = "scooter") -> None:
    page.fill("#origin", origin)
    page.fill("#destination", destination)
    page.select_option("#vehicle", vehicle)
    page.click("#calc-route")
    page.wait_for_function(
        "() => window.__kochi.matrix && "
        "document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
        timeout=15000,
    )


def _crest_waits(page) -> None:
    page.wait_for_function(
        "() => window.KochiTwin.state.forecast && window.KochiTwin.state.framesDrawn > 0",
        timeout=20000,
    )


def test_camera_gauge_ingest_reroutes_and_feeds_the_twin(browser, server) -> None:
    context, page, errors = _open(browser, server)
    try:
        _plot(page)
        assert "MG Road" in page.evaluate("() => window.__kochi.matrix.properties.summary.path")

        result = page.evaluate(
            """() => window.__kochiGauges.ingest({
              feed_id: "mullassery-sluice",
              water_depth_cm: 24,
            })"""
        )
        assert result["accepted"] is True
        assert result["node"] == "MG Road"
        assert result["depth_mm"] == 240
        assert "packet" not in result

        page.wait_for_function(
            "() => window.__kochi.matrix.properties.summary.path.indexOf('MG Road') === -1 && "
            "document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=20000,
        )
        assert "HYDRO-CLEARANCE" in page.text_content("#route-status")
        assert page.text_content("#camera-count") == "1"
        assert "24 CM" in page.text_content("#camera-feeds")

        _crest_waits(page)
        assert "SERVER FORECAST" in page.text_content("#twin-status")
        assert errors == [], "\n".join(errors)
    finally:
        context.close()


def test_sonar_echo_is_measured_and_noise_is_filtered(browser, server) -> None:
    context, page, errors = _open(browser, server)
    try:
        result = page.evaluate(ECHO_SCRIPT)
        clean = result["clean"]
        assert 2.0 <= clean["distance_m"] <= 2.3
        assert clean["confidence"] >= 0.6
        assert clean["snr_db"] >= 6
        assert clean["noise_index"] <= 0.7
        assert abs(clean["phase_rad"]) <= 3.15

        noisy = result["noisy"]
        assert noisy["confidence"] < 0.6
        assert noisy["noise_index"] >= 0.7

        _plot(page)
        assert "MG Road" in page.evaluate("() => window.__kochi.matrix.properties.summary.path")

        filtered = page.evaluate(
            """() => window.__kochiSonar.inject({
              node: "MG Road",
              distance_m: 0.85,
              confidence: 0.05,
              noise_index: 0.95,
              snr_db: 0.5,
              obstacle_type: "manhole",
            })"""
        )
        assert filtered["flagged"] is False
        assert "MG Road" in page.evaluate("() => window.__kochi.matrix.properties.summary.path")
        assert "FILTERED" in page.text_content("#sonar-status")

        flagged = page.evaluate(
            """(echo) => window.__kochiSonar.inject({
              node: "MG Road",
              distance_m: echo.distance_m,
              confidence: echo.confidence,
              noise_index: echo.noise_index,
              snr_db: echo.snr_db,
              obstacle_type: "manhole",
            })""",
            clean,
        )
        assert flagged["flagged"] is True
        assert flagged["depth_mm"] == 320
        assert "SUBMERGED MANHOLE" in page.text_content("#sonar-status")

        page.wait_for_function(
            "() => window.__kochi.matrix.properties.summary.path.indexOf('MG Road') === -1 && "
            "document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=20000,
        )
        assert "HYDRO-CLEARANCE" in page.text_content("#route-status")
        assert errors == [], "\n".join(errors)
    finally:
        context.close()


@pytest.mark.parametrize("fixture_name", ["desktop", "mobile"])
def test_twin_scrubber_animates_crests_without_overflow(
    browser, server, request, fixture_name
) -> None:
    track = request.getfixturevalue(fixture_name)
    page = track.page
    try:
        _crest_waits(page)
        before = page.evaluate("() => window.KochiTwin.state.framesDrawn")

        page.evaluate("() => window.KochiTwin.setMinute(20)")
        assert "T+20 MIN" in page.text_content("#twin-readout")
        assert "CREST" in page.text_content("#twin-readout")

        page.click("#twin-play")
        page.wait_for_timeout(900)
        page.evaluate("() => window.KochiTwin.stop()")
        assert page.evaluate("() => window.KochiTwin.state.minute") > 20
        assert page.evaluate("() => window.KochiTwin.state.framesDrawn") > before + 5

        page.evaluate("() => window.KochiTwin.setMinute(45)")
        assert "T+45 MIN" in page.text_content("#twin-readout")
        assert "GATES" in page.text_content("#twin-readout")

        box = page.locator("#twin-canvas").bounding_box()
        assert box is not None and box["width"] > 300 and box["height"] > 200
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
        assert page.evaluate("() => window.__cls") < 0.15
        track.assert_clean_console()
    except Exception:
        raise
