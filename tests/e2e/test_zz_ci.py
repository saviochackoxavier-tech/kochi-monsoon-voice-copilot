"""Temporary CI diagnostics for the two timing failures. Not a real test."""

from __future__ import annotations

import pytest

from tests.support import EXTREME, png_bytes

pytestmark = pytest.mark.e2e

WATCH = """
() => {
  window.__statusLog = [];
  const node = document.getElementById("route-status");
  new MutationObserver(function () {
    window.__statusLog.push([Math.round(performance.now()), node.textContent]);
  }).observe(node, { childList: true, characterData: true, subtree: true });
  window.__reportLog = [];
  const status = document.getElementById("report-status");
  new MutationObserver(function () {
    window.__reportLog.push([Math.round(performance.now()), status.textContent]);
  }).observe(status, { childList: true, characterData: true, subtree: true });
  window.__photoChanges = 0;
  document.getElementById("report-photo").addEventListener("change", function () {
    window.__photoChanges += 1;
  });
}
"""

STATE = """
() => ({
  log: (window.__statusLog || []).slice(-12),
  report: (window.__reportLog || []).slice(-12),
  photoChanges: window.__photoChanges,
  mode: (window.__kochi || {}).mode,
  onLine: navigator.onLine,
  token: (window.__kochi || {}).computeToken,
  settled: (window.__kochi || {}).settledComputeToken,
  lastMode: (window.__kochi || {}).lastComputeMode,
  destination: (window.__kochi || {}).matrix
    ? window.__kochi.matrix.properties.destination
    : null,
  route: document.querySelector("#route-status").textContent,
  reportText: document.querySelector("#report-status").textContent,
})
"""


def test_report_diag(api, browser, server, tmp_path):
    assert api.post("/api/v1/sim/scenario", json=EXTREME).status_code == 200
    context = browser.new_context(
        viewport={"width": 1440, "height": 900},
        geolocation={"latitude": 9.9723, "longitude": 76.2859, "accuracy": 8},
        permissions=["geolocation"],
    )
    page = context.new_page()
    logs: list[str] = []
    page.on("console", lambda m: logs.append(f"console.{m.type}: {m.text}"))
    page.on("pageerror", lambda e: logs.append(f"pageerror: {e}"))
    first_photo = tmp_path / "alpha.png"
    first_photo.write_bytes(png_bytes("alpha.png"))
    second_photo = tmp_path / "beta.png"
    second_photo.write_bytes(png_bytes("beta.png"))
    try:
        page.goto(server + "/")
        page.wait_for_function("() => window.__kochi && window.__kochi.snapshot", timeout=20000)
        page.evaluate(WATCH)
        page.click("#open-report")
        page.wait_for_selector("#report-modal:not([hidden])")
        for name, reporter, photo in (
            ("a", "citizen_ui_a", first_photo),
            ("b", "citizen_ui_b", second_photo),
        ):
            page.fill("#report-reporter", reporter)
            page.click(".depth-option:has-text('WAIST')")
            page.click("#locate-me")
            page.wait_for_function(
                "() => document.querySelector('#report-lat').value.length > 4", timeout=8000
            )
            page.set_input_files("#report-photo", str(photo))
            try:
                page.wait_for_function(
                    "() => document.querySelector('#report-status').textContent.includes('EVIDENCE ATTACHED')",
                    timeout=8000,
                )
                print("ATTACH OK", name)
            except Exception as error:  # noqa: BLE001
                print("ATTACH FAIL", name, error)
                print("STATE", page.evaluate(STATE))
                print("LOGS", logs[-10:])
                raise
            page.click("#submit-report")
            page.wait_for_function(
                "() => { const t = document.querySelector('#report-status').textContent;"
                " return t.includes('REPORT LOGGED') || t.includes('REPORT REJECTED'); }",
                timeout=8000,
            )
            print("SUBMIT", name, page.text_content("#report-status"))
        print("FINAL", page.evaluate(STATE))
    finally:
        context.close()


def test_squall_diag(api, browser, server):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    logs: list[str] = []
    page.on("console", lambda m: logs.append(f"console.{m.type}: {m.text}"))
    page.on("pageerror", lambda e: logs.append(f"pageerror: {e}"))
    try:
        page.goto(server + "/")
        page.wait_for_function(
            "() => navigator.serviceWorker && navigator.serviceWorker.controller", timeout=20000
        )
        page.reload()
        page.wait_for_function("() => window.__kochi && window.__kochi.snapshot", timeout=20000)
        context.set_offline(True)
        page.reload()
        page.wait_for_function(
            "() => document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=15000,
        )
        page.evaluate(WATCH)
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
        state = page.evaluate(STATE)
        print("SQUALL STATE", state)
        print("SQUALL LOGS", logs[-10:])
        assert "AMPHIBIOUS" in state["route"].upper(), state
    finally:
        context.close()
