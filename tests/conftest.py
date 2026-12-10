"""Shared fixtures for the backend unit/integration suites."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Must be set before ``app.config`` is imported.
os.environ.setdefault("KOCHI_SIMULATION", "1")
os.environ.setdefault("KOCHI_UPSTREAM_TIMEOUT_S", "0.5")
os.environ.setdefault("KOCHI_SCHEDULER", "0")
os.environ.setdefault("KOCHI_UPSTREAM_RETRIES", "0")
os.environ.setdefault("KOCHI_BREAKER_FAILURE_THRESHOLD", "3")
os.environ.setdefault("KOCHI_BREAKER_RECOVERY_S", "30")
os.environ.setdefault("KOCHI_WEBHOOK_SECRET", "test-webhook-secret-0123456789")
os.environ.setdefault("KOCHI_ADMIN_TOKEN", "test-admin-token")

import pytest  # noqa: E402

from app import database  # noqa: E402
from app.services import (  # noqa: E402
    acoustic_service,
    gauge_service,
    mesh_service,
    rainfall_service,
    reporting,
    resilience,
    scenario,
    sonar_service,
    tide_service,
    waterlogging_service,
)


@pytest.fixture(autouse=True)
def reset_scenario() -> None:
    scenario.reset()
    tide_service.reset_cache()
    rainfall_service.reset_cache()
    waterlogging_service.reset_matrix_cache()
    resilience.reset_breakers()
    reporting.reset_state()
    mesh_service.reset()
    acoustic_service.reset()
    gauge_service.reset()
    sonar_service.reset()
    yield
    scenario.reset()
    waterlogging_service.reset_matrix_cache()
    resilience.reset_breakers()
    reporting.reset_state()
    mesh_service.reset()
    acoustic_service.reset()
    gauge_service.reset()
    sonar_service.reset()


@pytest.fixture()
def db(tmp_path: Path):
    database.configure("sqlite:///" + (tmp_path / "unit.db").as_posix())
    yield
    database.reset()


@pytest.fixture()
def client(db):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
