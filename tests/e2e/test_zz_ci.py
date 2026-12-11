"""Temporary CI diagnostics: replay the real modal test with probes."""

from __future__ import annotations

import pytest

from tests.e2e.test_reporting_modal import _attached_photo, _fill_report, _submit
from tests.support import EXTREME

pytestmark = pytest.mark.e2e


def test_replay_modal(desktop_geo, api, tmp_path):
    page = desktop_geo.page
    api.post("/api/v1/sim/scenario", json=EXTREME)
    logs: list[str] = []
    page.on("console", lambda m: logs.append(f"console.{m.type}: {m.text}"))
    page.on("pageerror", lambda e: logs.append(f"pageerror: {e}"))
    page.evaluate(
        """() => {
          window.__changes = 0;
          window.__lastFiles = null;
          document.getElementById("report-photo").addEventListener("change", () => {
            window.__changes += 1;
            window.__lastFiles = document.getElementById("report-photo").files.length;
          });
        }"""
    )
    page.click("#open-report")
    page.wait_for_selector("#report-modal:not([hidden])")
    try:
        _fill_report(page, "citizen_ui_a", _attached_photo(tmp_path, "alpha.png"))
        print("A", _submit(page))
        _fill_report(page, "citizen_ui_b", _attached_photo(tmp_path, "beta.png"))
        print("B", _submit(page))
        page.wait_for_function(
            "() => document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=12000,
        )
        api.get("/api/v1/hazards/clusters").json()
        print("BEFORE GAMMA", page.evaluate("() => window.__changes"))
        _fill_report(page, "citizen_ui_a", _attached_photo(tmp_path, "gamma.png"))
        print("GAMMA OK")
    except Exception as error:  # noqa: BLE001
        print("HANG", str(error).splitlines()[0])
        print(
            "STATE",
            page.evaluate(
                """() => ({
                  status: document.querySelector('#report-status').textContent,
                  changes: window.__changes,
                  files: window.__lastFiles,
                  inputFiles: document.getElementById('report-photo').files.length,
                  reporter: document.getElementById('report-reporter').value,
                  lat: document.getElementById('report-lat').value,
                })"""
            ),
        )
        print("ERRORS", logs[-8:])
        raise
