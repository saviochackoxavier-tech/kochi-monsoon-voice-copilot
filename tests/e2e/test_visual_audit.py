"""Visual audit: palette, typography, clipping, overlap and screenshot drift.

Captures 1440x900 desktop and 390x844 iPhone screenshots (base chart and the
flood-report modal) into ``screenshots/`` and asserts the Swiss maritime chart
renders with zero clipping, zero overlap and a stable pixel output.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.support import EXTREME

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
SHOTS = ROOT / "screenshots"

PAPER = "rgb(244, 241, 234)"
INK = "rgb(16, 16, 16)"
HAZARD = "rgb(255, 69, 0)"

METRICS_JS = """
() => {
  const box = (sel) => {
    const node = document.querySelector(sel);
    if (!node) return null;
    const r = node.getBoundingClientRect();
    return { x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, bottom: r.bottom };
  };
  const body = getComputedStyle(document.body);
  const hazard = document.querySelector("path.hazard-vector");
  const route = document.querySelector("path.route-line");
  const clipped = [];
  document
    .querySelectorAll(".panel-title, .status, .advisory, .hazard-count, .btn, .readings dd, .drawer-sub, .legend")
    .forEach((node) => {
      if (node.scrollWidth > node.clientWidth + 1 || node.scrollHeight > node.clientHeight + 1) {
        clipped.push(String(node.id || node.className || node.tagName));
      }
    });
  return {
    paper: body.backgroundColor,
    ink: body.color,
    font: body.fontFamily,
    hazardStroke: hazard ? getComputedStyle(hazard).stroke : null,
    routeStroke: route ? getComputedStyle(route).stroke : null,
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    clipped,
    boxes: {
      header: box(".chart-head"),
      panel: box(".panel"),
      chart: box(".chart-wrap"),
      drawer: box("#drawer"),
      report: box("#open-report"),
    },
    viewport: { w: window.innerWidth, h: window.innerHeight },
  };
}
"""

MODAL_JS = """
() => {
  const modal = document.querySelector("#report-modal");
  const card = document.querySelector(".modal-card");
  if (!modal || modal.hidden || !card) return null;
  const r = card.getBoundingClientRect();
  const clipped = [];
  card.querySelectorAll(".field, .depth-option, .btn, .status, .modal-note").forEach((node) => {
    if (node.scrollWidth > node.clientWidth + 1) clipped.push(String(node.id || node.className));
  });
  return {
    x: r.x, y: r.y, right: r.right, bottom: r.bottom, w: r.width, h: r.height,
    viewport: { w: window.innerWidth, h: window.innerHeight },
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    clipped,
  };
}
"""


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        srgb = value / 255.0
        return srgb / 12.92 if srgb <= 0.04045 else ((srgb + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(value) for value in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(foreground: tuple[int, int, int], background: tuple[int, int, int]) -> float:
    first = _relative_luminance(foreground)
    second = _relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def _overlap(first: dict | None, second: dict | None) -> float:
    if not first or not second:
        return 0.0
    width = min(first["right"], second["right"]) - max(first["x"], second["x"])
    height = min(first["bottom"], second["bottom"]) - max(first["y"], second["y"])
    return max(0.0, width) * max(0.0, height)


def _screenshot(page, name: str, *, full_page: bool) -> bytes:
    SHOTS.mkdir(exist_ok=True)
    first = page.screenshot(path=str(SHOTS / name), full_page=full_page)
    second = page.screenshot(full_page=full_page)
    assert hashlib.sha256(first).hexdigest() == hashlib.sha256(second).hexdigest(), (
        f"{name} is not pixel-stable between two captures"
    )
    assert len(first) > 8_000, f"{name} looks empty ({len(first)} bytes)"
    return first


@pytest.mark.parametrize("fixture_name", ["desktop", "mobile"])
def test_chart_matches_the_maritime_palette_without_clipping(request, api, fixture_name):
    track = request.getfixturevalue(fixture_name)
    api.post("/api/v1/sim/scenario", json=EXTREME)
    track.plot()
    track.page.wait_for_timeout(400)

    metrics = track.page.evaluate(METRICS_JS)
    assert metrics["paper"] == PAPER, metrics["paper"]
    assert metrics["ink"] == INK
    assert "monospace" in metrics["font"].lower()
    assert metrics["hazardStroke"] == HAZARD
    assert metrics["routeStroke"] == INK
    assert metrics["overflow"] <= 1, f"horizontal overflow {metrics['overflow']}px"
    assert metrics["clipped"] == [], f"clipped elements: {metrics['clipped']}"
    assert _contrast((16, 16, 16), (244, 241, 234)) >= 12.0

    boxes = metrics["boxes"]
    assert _overlap(boxes["panel"], boxes["chart"]) == 0.0
    assert _overlap(boxes["chart"], boxes["drawer"]) == 0.0

    if fixture_name == "desktop":
        assert boxes["panel"]["right"] <= boxes["chart"]["x"] + 1
    else:
        assert boxes["panel"]["bottom"] <= boxes["chart"]["y"] + 1
        assert boxes["chart"]["bottom"] <= boxes["drawer"]["y"] + 1
        assert boxes["report"]["bottom"] <= boxes["panel"]["bottom"] + 1

    _screenshot(track.page, f"visual-{fixture_name}.png", full_page=True)
    track.assert_clean_console()


def test_report_modal_fits_both_viewports_without_overlap(request, api):
    for fixture_name, shot in (("desktop_geo", "desktop-modal"), ("mobile_geo", "mobile-modal")):
        track = request.getfixturevalue(fixture_name)
        api.post("/api/v1/sim/scenario", json=EXTREME)
        track.plot()
        track.page.click("#open-report")
        track.page.wait_for_selector("#report-modal:not([hidden])")
        track.page.wait_for_timeout(150)

        modal = track.page.evaluate(MODAL_JS)
        assert modal is not None
        assert modal["x"] >= 0 and modal["y"] >= 0
        assert modal["right"] <= modal["viewport"]["w"] + 1
        assert modal["bottom"] <= modal["viewport"]["h"] + 1
        assert modal["overflow"] <= 1
        assert modal["clipped"] == [], f"clipped modal elements: {modal['clipped']}"
        assert modal["w"] >= 280

        _screenshot(track.page, f"visual-{shot}.png", full_page=False)
        track.assert_clean_console()
