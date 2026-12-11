"""Crowdsourced flood reporting through the maritime modal, end to end."""

from __future__ import annotations

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from tests.support import png_bytes

pytestmark = pytest.mark.e2e


def _attached_photo(tmp_path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(png_bytes(name))
    return str(path)


def _lock_gps(page) -> None:
    page.click("#locate-me")
    page.wait_for_function(
        "() => document.querySelector('#report-lat').value.length > 4", timeout=8000
    )
    assert page.input_value("#report-lat") == "9.972300"
    assert page.input_value("#report-lon") == "76.285900"


EVIDENCE_READY = (
    "() => document.querySelector('#report-status').textContent.includes('EVIDENCE ATTACHED')"
)


def _attach(page, photo_path: str) -> None:
    page.set_input_files("#report-photo", photo_path)
    try:
        page.wait_for_function(EVIDENCE_READY, timeout=8000)
    except PlaywrightTimeout:
        # Headless Chromium occasionally drops the change notification for a
        # file input that was reset by the previous submit. Clearing the input
        # and choosing the photo again always fires a fresh change.
        page.set_input_files("#report-photo", [])
        page.set_input_files("#report-photo", photo_path)
        page.wait_for_function(EVIDENCE_READY, timeout=8000)


def _fill_report(page, reporter: str, photo_path: str, depth: str = "WAIST") -> None:
    page.fill("#report-reporter", reporter)
    page.click(f".depth-option:has-text('{depth}')")
    _lock_gps(page)
    _attach(page, photo_path)


def _submit(page) -> str:
    page.click("#submit-report")
    page.wait_for_function(
        "() => { const t = document.querySelector('#report-status').textContent;"
        " return t.includes('REPORT LOGGED') || t.includes('REPORT REJECTED'); }",
        timeout=8000,
    )
    return page.text_content("#report-status").upper()


def test_desktop_modal_corroborates_reports_and_reweights_route(desktop_geo, api, tmp_path):
    page = desktop_geo.page
    page.click("#open-report")
    page.wait_for_selector("#report-modal:not([hidden])")
    assert page.locator(".modal-card").is_visible()
    assert page.locator("#open-report").is_visible()

    _fill_report(page, "citizen_ui_a", _attached_photo(tmp_path, "alpha.png"))
    first = _submit(page)
    assert "REPORT LOGGED" in first
    assert "1 CORROBORATION" in first
    assert "1 MORE PIN" in first

    _fill_report(page, "citizen_ui_b", _attached_photo(tmp_path, "beta.png"))
    second = _submit(page)
    assert "REPORT LOGGED" in second
    assert "2 CORROBORATIONS" in second
    assert "CORRIDOR RE-WEIGHTED" in second

    page.wait_for_function(
        "() => document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
        timeout=12000,
    )
    summary = page.evaluate("() => window.__kochi.matrix.properties.summary")
    assert "MG Road" in summary["waterlogging_nodes"]
    assert summary["waterlogging_detour"] is True
    assert "MG Road" not in summary["path"]
    assert summary["path"] != [
        "Edappally",
        "Kaloor",
        "MG Road",
        "South Railway Station",
        "Thevara",
    ]

    clusters = api.get("/api/v1/hazards/clusters").json()
    assert clusters["confirmed"] == 1
    assert clusters["clusters"][0]["corroborations"] == 2
    assert clusters["clusters"][0]["depth_class"] == "waist"

    # A repeat pin from the same callsign is filtered as a duplicate.
    _fill_report(page, "citizen_ui_a", _attached_photo(tmp_path, "gamma.png"))
    duplicate = _submit(page)
    assert "DUPLICATE" in duplicate

    assert page.evaluate("document.querySelector('#pin-count').textContent") == "1"
    # The duplicate probe is an intentional 409; Chromium logs it as a failed
    # resource, and nothing else about the page is allowed to error.
    desktop_geo.assert_clean_console(allowed=("409 (Conflict)",))


def test_mobile_modal_stays_inside_the_iphone_viewport(mobile_geo, api, tmp_path):
    page = mobile_geo.page
    page.click("#open-report")
    page.wait_for_selector("#report-modal:not([hidden])")

    geometry = page.evaluate(
        """() => {
            const card = document.querySelector('.modal-card').getBoundingClientRect();
            return {
              left: card.left, top: card.top, right: card.right, bottom: card.bottom,
              vw: window.innerWidth, vh: window.innerHeight,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            };
        }"""
    )
    assert geometry["left"] >= 0 and geometry["top"] >= 0
    assert geometry["right"] <= geometry["vw"] + 1
    assert geometry["bottom"] <= geometry["vh"] + 1
    assert geometry["overflow"] <= 1

    _fill_report(page, "citizen_mobile", _attached_photo(tmp_path, "mobile.png"), depth="KNEE")
    status = _submit(page)
    assert "REPORT LOGGED" in status

    page.click("#cancel-report")
    assert page.locator("#report-modal").is_hidden()
    mobile_geo.assert_clean_console()
