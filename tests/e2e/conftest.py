"""Playwright harness: boots the real FastAPI app in synthetic-surge mode."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
STARTUP_TIMEOUT_S = 60

CLS_INIT = """
window.__cls = 0;
try {
  new PerformanceObserver(function (list) {
    for (const entry of list.getEntries()) {
      if (!entry.hadRecentInput) { window.__cls += entry.value; }
    }
  }).observe({ type: "layout-shift", buffered: true });
} catch (err) { window.__cls = 0; }
"""

MOBILE_VIEWPORT = {"width": 390, "height": 844}
DESKTOP_VIEWPORT = {"width": 1440, "height": 900}
MG_ROAD_GEO = {"latitude": 9.9723, "longitude": 76.2859, "accuracy": 8}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class ChartPage:
    """A browser tab plus the console errors it produced."""

    def __init__(self, page, errors: list, label: str):
        self.page = page
        self.errors = errors
        self.label = label

    def plot(self, origin: str = "Edappally", destination: str = "Thevara", timeout: int = 12000) -> None:
        self.page.fill("#origin", origin)
        self.page.fill("#destination", destination)
        self.page.click("#calc-route")
        self.page.wait_for_function(
            "() => { const state = window.__kochi; return state && "
            "state.computeToken > 0 && state.settledComputeToken >= state.computeToken && "
            "document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED'); }",
            timeout=timeout,
        )

    def assert_clean_console(self, allowed: tuple = ()) -> None:
        """Fail on any console error not explicitly expected by the scenario."""
        unexpected = [
            message
            for message in self.errors
            if not any(fragment in message for fragment in allowed)
        ]
        assert not unexpected, (
            f"{self.label} console was not clean:\n" + "\n".join(unexpected)
        )


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    port = _free_port()
    work_dir = tmp_path_factory.mktemp("e2e")
    log_path = work_dir / "uvicorn.log"
    log_file = log_path.open("w", encoding="utf-8", errors="replace")

    env = os.environ.copy()
    env.update(
        {
            "KOCHI_SIMULATION": "1",
            "KOCHI_DEMO": "1",
            # Rehearse the 90 s walkthrough at 8x: same order, same endpoints.
            "KOCHI_DEMO_SPEED": "0.125",
            "KOCHI_DB": str(work_dir / "e2e.db"),
            "KOCHI_UPSTREAM_TIMEOUT_S": "2.5",
            "KOCHI_SIM_UPSTREAM_DELAY_S": "0.25",
            "KOCHI_SCHEDULER": "0",
            "KOCHI_UPSTREAM_RETRIES": "0",
            "KOCHI_BREAKER_FAILURE_THRESHOLD": "2",
            "PYTHONUNBUFFERED": "1",
        }
    )
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    process = subprocess.Popen(
        command, cwd=str(ROOT), env=env, stdout=log_file, stderr=subprocess.STDOUT
    )
    base_url = f"http://127.0.0.1:{port}"

    ready = False
    deadline = time.time() + STARTUP_TIMEOUT_S
    while time.time() < deadline:
        if process.poll() is not None:
            break
        try:
            if httpx.get(base_url + "/health", timeout=1.0).status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.2)

    if not ready:
        log_file.flush()
        if process.poll() is None:
            process.terminate()
        pytest.fail("uvicorn did not become ready:\n" + log_path.read_text(encoding="utf-8", errors="replace")[-4000:])

    yield base_url

    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover
        process.kill()
    log_file.close()


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--disable-dev-shm-usage"])
        yield browser
        browser.close()


@pytest.fixture()
def api(server):
    with httpx.Client(base_url=server, timeout=20.0) as client:
        yield client


def _purge_harness(api) -> None:
    api.delete("/api/v1/sim/scenario")
    api.delete("/api/v1/hazards/reports")
    api.delete("/api/v1/mesh/packets")


@pytest.fixture(autouse=True)
def clean_scenario(api):
    _purge_harness(api)
    yield
    _purge_harness(api)


def _open_chart(browser, server, context_options: dict, label: str):
    context = browser.new_context(**context_options)
    page = context.new_page()
    errors: list = []
    page.on("console", lambda message: errors.append(f"console.{message.type}: {message.text}")
            if message.type == "error" else None)
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
    page.on("requestfailed", lambda request: errors.append(
        f"requestfailed: {request.url} ({request.failure})"))
    page.add_init_script(CLS_INIT)
    page.goto(server + "/")
    track = ChartPage(page, errors, label)
    yield track
    context.close()


@pytest.fixture()
def desktop(browser, server, clean_scenario):
    yield from _open_chart(
        browser,
        server,
        {"viewport": DESKTOP_VIEWPORT, "timezone_id": "Asia/Kolkata", "locale": "en-IN"},
        "desktop",
    )


@pytest.fixture()
def desktop_geo(browser, server, clean_scenario):
    yield from _open_chart(
        browser,
        server,
        {
            "viewport": DESKTOP_VIEWPORT,
            "geolocation": MG_ROAD_GEO,
            "permissions": ["geolocation"],
            "timezone_id": "Asia/Kolkata",
            "locale": "en-IN",
        },
        "desktop-geo",
    )


@pytest.fixture()
def mobile_geo(browser, server, clean_scenario):
    yield from _open_chart(
        browser,
        server,
        {
            "viewport": MOBILE_VIEWPORT,
            "is_mobile": True,
            "has_touch": True,
            "device_scale_factor": 3,
            "geolocation": MG_ROAD_GEO,
            "permissions": ["geolocation"],
            "timezone_id": "Asia/Kolkata",
            "locale": "en-IN",
        },
        "mobile-geo",
    )


@pytest.fixture()
def mobile(browser, server, clean_scenario):
    yield from _open_chart(
        browser,
        server,
        {
            "viewport": MOBILE_VIEWPORT,
            "is_mobile": True,
            "has_touch": True,
            "device_scale_factor": 3,
            "timezone_id": "Asia/Kolkata",
            "locale": "en-IN",
        },
        "mobile",
    )
