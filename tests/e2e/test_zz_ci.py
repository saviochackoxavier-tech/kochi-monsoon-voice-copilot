"""Temporary CI diagnostics for the evidence attach hang. Not a real test."""

from __future__ import annotations

import pytest

from tests.support import EXTREME, png_bytes

pytestmark = pytest.mark.e2e


def test_report_attach_loop(api, browser, server, tmp_path):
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
    try:
        page.goto(server + "/")
        page.wait_for_function("() => window.__kochi && window.__kochi.snapshot", timeout=20000)
        page.evaluate(
            """() => {
              window.__changes = 0;
              const input = document.getElementById("report-photo");
              input.addEventListener("change", () => {
                window.__changes += 1;
                window.__lastFiles = input.files.length;
              });
            }"""
        )
        page.click("#open-report")
        page.wait_for_selector("#report-modal:not([hidden])")
        for index in range(6):
            name = f"photo{index}.png"
            photo = tmp_path / name
            photo.write_bytes(png_bytes(name))
            page.fill("#report-reporter", f"citizen_ci_{index}")
            page.click(".depth-option:has-text('WAIST')")
            page.click("#locate-me")
            page.wait_for_function(
                "() => document.querySelector('#report-lat').value.length > 4", timeout=8000
            )
            page.set_input_files("#report-photo", str(photo))
            try:
                page.wait_for_function(
                    "() => document.querySelector('#report-status').textContent.includes('EVIDENCE ATTACHED')",
                    timeout=4000,
                )
                print("ATTACH OK", index)
            except Exception as error:  # noqa: BLE001
                print("ATTACH HANG", index, str(error).splitlines()[0])
                print(
                    "STATE",
                    page.evaluate(
                        """() => ({
                          status: document.querySelector('#report-status').textContent,
                          changes: window.__changes,
                          files: window.__lastFiles,
                          inputFiles: document.getElementById('report-photo').files.length,
                          value: document.getElementById('report-photo').value,
                        })"""
                    ),
                )
                print("ERRORS", logs[-8:])
                break
            page.click("#submit-report")
            page.wait_for_function(
                "() => { const t = document.querySelector('#report-status').textContent;"
                " return t.includes('REPORT LOGGED') || t.includes('REPORT REJECTED'); }",
                timeout=8000,
            )
            print("SUBMIT", index, page.text_content("#report-status"))
        print("ALL ERRORS", logs[-8:])
    finally:
        context.close()
