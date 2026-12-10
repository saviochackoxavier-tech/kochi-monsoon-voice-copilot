"""The judge walkthrough must run end to end from one click.

The harness rehearses the 90 s script at 8x (KOCHI_DEMO_SPEED=0.125): the same
steps, the same endpoints, the same order.  A real recording uses speed 1.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


def test_judge_demo_runs_the_full_walkthrough(desktop) -> None:
    page = desktop.page
    page.wait_for_function("() => Boolean(window.KochiDemo && window.KochiDiagnostics)", timeout=20000)

    page.click("#demo-toggle")
    page.wait_for_function("() => window.KochiDemo.state.running === true", timeout=15000)
    assert page.locator("#demo-layer").is_visible()
    assert page.locator("#demo-steps li").count() == 9

    page.wait_for_function("() => window.KochiDemo.state.finished === true", timeout=40000)
    assert "WALKTHROUGH COMPLETE" in page.text_content("#demo-title")

    page.wait_for_function(
        "() => window.__kochi.matrix && "
        "document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
        timeout=20000,
    )
    assert page.evaluate("() => window.__kochi.matrix.properties.summary.path.indexOf('MG Road') === -1")
    assert "HYDRO-CLEARANCE" in page.text_content("#route-status")
    assert "24 CM" in page.text_content("#camera-feeds")

    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
    desktop.assert_clean_console()


def test_diagnostics_hud_shows_live_fps_and_echo_values(desktop) -> None:
    page = desktop.page
    page.wait_for_function("() => Boolean(window.KochiDiagnostics)", timeout=20000)

    page.click("#diagnostics-toggle")
    assert page.locator("#diagnostics").is_visible()

    page.wait_for_function(
        "() => Number(document.querySelector('#diag-fps').textContent) > 0",
        timeout=10000,
    )
    assert page.evaluate("() => window.KochiDiagnostics.state.fps") > 0
    assert page.text_content("#diag-mic") == "--"
    assert page.text_content("#diag-snr") == "--"

    page.evaluate("() => window.__kochiSonar.inject({ node: 'MG Road' })")
    page.wait_for_function(
        "() => document.querySelector('#diag-snr').textContent.includes('DB')",
        timeout=15000,
    )
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
    desktop.assert_clean_console()
