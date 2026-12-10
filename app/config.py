"""Runtime configuration for the Kochi Tide & Monsoon Commute Forecaster."""

from __future__ import annotations

import logging
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"


def _load_env_file() -> None:
    """Read ./.env like a deploy would, without overriding real environment."""
    path = BASE_DIR / ".env"
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


_load_env_file()

APP_ENV = os.getenv("KOCHI_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV in {"production", "prod"}

DB_PATH = Path(os.getenv("KOCHI_DB", str(BASE_DIR / "kochi.db")))
DATABASE_URL = "sqlite:///" + DB_PATH.as_posix()

# --------------------------------------------------------------------------- #
# upstream authorities
# --------------------------------------------------------------------------- #

TIDE_ENDPOINT = os.getenv(
    "KOCHI_TIDE_ENDPOINT",
    "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter",
)
RAINFALL_ENDPOINT = os.getenv(
    "KOCHI_RAINFALL_ENDPOINT",
    "https://api.open-meteo.com/v1/forecast",
)

# IMD API gateway: registration + bearer token required for production use.
IMD_ENDPOINT = os.getenv("KOCHI_IMD_ENDPOINT", "https://api.imd.gov.in/api/v1/cityforecast")
IMD_STATION_ID = os.getenv("KOCHI_IMD_STATION_ID", "43353")
IMD_TOKEN = os.getenv("KOCHI_IMD_TOKEN", "")

# INCOIS predicted-tide adapter (endpoint-driven: JSON envelope or CSV table).
INCOIS_ENDPOINT = os.getenv("KOCHI_INCOIS_ENDPOINT", "").strip()
INCOIS_API_KEY = os.getenv("KOCHI_INCOIS_API_KEY", "")

# Kochi municipal drainage log feed.
DRAINAGE_ENDPOINT = os.getenv("KOCHI_DRAINAGE_ENDPOINT", "").strip()
DRAINAGE_TOKEN = os.getenv("KOCHI_DRAINAGE_TOKEN", "")

UPSTREAM_TIMEOUT_S = float(os.getenv("KOCHI_UPSTREAM_TIMEOUT_S", "2.5"))

# --------------------------------------------------------------------------- #
# resilience
# --------------------------------------------------------------------------- #

CACHE_TTL_S = float(os.getenv("KOCHI_CACHE_TTL_S", "120"))
BREAKER_FAILURE_THRESHOLD = int(os.getenv("KOCHI_BREAKER_FAILURE_THRESHOLD", "4"))
BREAKER_RECOVERY_TIMEOUT_S = float(os.getenv("KOCHI_BREAKER_RECOVERY_S", "60"))
UPSTREAM_RETRIES = int(os.getenv("KOCHI_UPSTREAM_RETRIES", "2"))
UPSTREAM_BACKOFF_S = float(os.getenv("KOCHI_UPSTREAM_BACKOFF_S", "0.25"))

# --------------------------------------------------------------------------- #
# background refresh
# --------------------------------------------------------------------------- #

SCHEDULER_ENABLED = os.getenv("KOCHI_SCHEDULER", "1") == "1"
REFRESH_INTERVAL_S = float(os.getenv("KOCHI_REFRESH_INTERVAL_S", "3600"))

# --------------------------------------------------------------------------- #
# webhooks / admin
# --------------------------------------------------------------------------- #

WEBHOOK_SECRET = os.getenv("KOCHI_WEBHOOK_SECRET", "")
WEBHOOK_MAX_BYTES = int(os.getenv("KOCHI_WEBHOOK_MAX_BYTES", "262144"))
ADMIN_TOKEN = os.getenv("KOCHI_ADMIN_TOKEN", "")

# --------------------------------------------------------------------------- #
# crowdsourced hazard reporting
# --------------------------------------------------------------------------- #

HAZARD_RATE_LIMIT = int(os.getenv("KOCHI_HAZARD_RATE_LIMIT", "6"))
HAZARD_RATE_WINDOW_S = float(os.getenv("KOCHI_HAZARD_RATE_WINDOW_S", "60"))
HAZARD_CLUSTER_RADIUS_M = float(os.getenv("KOCHI_HAZARD_CLUSTER_RADIUS_M", "150"))
HAZARD_REPORT_TTL_S = float(os.getenv("KOCHI_HAZARD_REPORT_TTL_S", "1800"))
HAZARD_MAX_PHOTO_BYTES = int(os.getenv("KOCHI_HAZARD_MAX_PHOTO_BYTES", "2097152"))
HAZARD_DEPTH_CLASSES = {"ankle": 15.0, "knee": 40.0, "waist": 75.0}
#: Chart coverage for GPS validation (south, west, north, east).
CHART_BBOX = (9.85, 76.15, 10.10, 76.42)

# --------------------------------------------------------------------------- #
# threshold alert webhooks
# --------------------------------------------------------------------------- #

ALERT_COOLDOWN_S = float(os.getenv("KOCHI_ALERT_COOLDOWN_S", "900"))
ALERT_TIMEOUT_S = float(os.getenv("KOCHI_ALERT_TIMEOUT_S", "2.0"))
ALERT_MAX_ATTEMPTS = int(os.getenv("KOCHI_ALERT_MAX_ATTEMPTS", "2"))
ALERT_ON_REPORT = os.getenv("KOCHI_ALERT_ON_REPORT", "1") == "1"
ALERT_WEBHOOK_URL = os.getenv("KOCHI_ALERT_WEBHOOK_URL", "").strip()
ALERT_WEBHOOK_TOKEN = os.getenv("KOCHI_ALERT_WEBHOOK_TOKEN", "")

TWILIO_ACCOUNT_SID = os.getenv("KOCHI_TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("KOCHI_TWILIO_AUTH_TOKEN", "")
TWILIO_WHATSAPP_FROM = os.getenv("KOCHI_TWILIO_WHATSAPP_FROM", "")
TELEGRAM_BOT_TOKEN = os.getenv("KOCHI_TELEGRAM_BOT_TOKEN", "")

# --------------------------------------------------------------------------- #
# civic open-data telemetry
# --------------------------------------------------------------------------- #

TELEMETRY_K = int(os.getenv("KOCHI_TELEMETRY_K", "3"))
TELEMETRY_MAX_WINDOW_H = int(os.getenv("KOCHI_TELEMETRY_MAX_WINDOW_H", "168"))
TELEMETRY_CACHE_S = int(os.getenv("KOCHI_TELEMETRY_CACHE_S", "60"))

# Synthetic surge injection is only reachable when this flag is on. The QA
# harness starts the server with KOCHI_SIMULATION=1; production keeps it off.
SIMULATION_ENABLED = os.getenv("KOCHI_SIMULATION", "0") == "1"
SIM_UPSTREAM_DELAY_S = float(os.getenv("KOCHI_SIM_UPSTREAM_DELAY_S", "0.25"))

# --------------------------------------------------------------------------- #
# Gemini Live voice co-pilot
# --------------------------------------------------------------------------- #

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_LIVE_MODEL = os.getenv("KOCHI_GEMINI_LIVE_MODEL", "gemini-2.0-flash-live-001")
GEMINI_LIVE_ENDPOINT = os.getenv(
    "KOCHI_GEMINI_LIVE_ENDPOINT",
    "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent",
)
VOICE_LATENCY_BUDGET_MS = int(os.getenv("KOCHI_VOICE_LATENCY_BUDGET_MS", "1200"))
#: Submission target for one spoken turn: model round trip, not tool time.
VOICE_ROUNDTRIP_TARGET_MS = int(os.getenv("KOCHI_VOICE_RTT_TARGET_MS", "1500"))

# --------------------------------------------------------------------------- #
# bucket-brigade mesh relay (offline hazard hand-off)
# --------------------------------------------------------------------------- #

MESH_SECRET = os.getenv("KOCHI_MESH_SECRET", "kochi-mesh-dev-secret")
MESH_MAX_PACKET_BYTES = int(os.getenv("KOCHI_MESH_MAX_PACKET_BYTES", "512"))
MESH_TTL_S = int(os.getenv("KOCHI_MESH_TTL_S", "1800"))
MESH_MAX_SYNC_PACKETS = int(os.getenv("KOCHI_MESH_MAX_SYNC_PACKETS", "64"))

# --------------------------------------------------------------------------- #
# on-device acoustic / barometric microburst detection
# --------------------------------------------------------------------------- #

ACOUSTIC_RAIN_THRESHOLD = float(os.getenv("KOCHI_ACOUSTIC_RAIN_THRESHOLD", "0.72"))
ACOUSTIC_FLATNESS_CEILING = float(os.getenv("KOCHI_ACOUSTIC_FLATNESS_CEILING", "0.92"))
ACOUSTIC_PRESSURE_DROP_HPA = float(os.getenv("KOCHI_ACOUSTIC_PRESSURE_DROP_HPA", "0.8"))
ACOUSTIC_RATE_LIMIT = int(os.getenv("KOCHI_ACOUSTIC_RATE_LIMIT", "6"))
ACOUSTIC_RATE_WINDOW_S = float(os.getenv("KOCHI_ACOUSTIC_RATE_WINDOW_S", "60"))
ACOUSTIC_MAX_DEPTH_MM = int(os.getenv("KOCHI_ACOUSTIC_MAX_DEPTH_MM", "400"))
ACOUSTIC_TTL_S = int(os.getenv("KOCHI_ACOUSTIC_TTL_S", "900"))

# --------------------------------------------------------------------------- #
# CCTV staff-gauge vision
# --------------------------------------------------------------------------- #

VISION_MODEL = os.getenv("KOCHI_VISION_MODEL", "gemini-2.5-flash")
VISION_ENDPOINT = os.getenv(
    "KOCHI_VISION_ENDPOINT", "https://generativelanguage.googleapis.com/v1beta/models"
)
VISION_TIMEOUT_S = float(os.getenv("KOCHI_VISION_TIMEOUT_S", "20"))
VISION_MIN_CONFIDENCE = float(os.getenv("KOCHI_VISION_MIN_CONFIDENCE", "0.45"))
GAUGE_MAX_DEPTH_CM = float(os.getenv("KOCHI_GAUGE_MAX_DEPTH_CM", "300"))
CAMERA_WORKER_ENABLED = os.getenv("KOCHI_CAMERA_WORKER", "0") == "1"
CAMERA_INTERVAL_S = float(os.getenv("KOCHI_CAMERA_INTERVAL_S", "300"))
#: JSON list of {id, label, node, url}.  Empty by default: no streams are presumed.
CAMERA_FEEDS_JSON = os.getenv("KOCHI_CAMERA_FEEDS", "")
#: Curated staff-gauge frames + labels.json for the accuracy runner.
GAUGE_BENCHMARK_DIR = Path(
    os.getenv("KOCHI_GAUGE_BENCHMARK", str(BASE_DIR / "benchmark" / "gauges"))
)
#: Evaluation target: mean absolute gauge error must stay under this many cm.
VISION_ACCURACY_TARGET_CM = float(os.getenv("KOCHI_VISION_ACCURACY_TARGET_CM", "3"))

# --------------------------------------------------------------------------- #
# acoustic hydro-sonar
# --------------------------------------------------------------------------- #

SONAR_CONFIDENCE_FLOOR = float(os.getenv("KOCHI_SONAR_CONFIDENCE_FLOOR", "0.6"))
SONAR_NOISE_CEILING = float(os.getenv("KOCHI_SONAR_NOISE_CEILING", "0.7"))
SONAR_RATE_LIMIT = int(os.getenv("KOCHI_SONAR_RATE_LIMIT", "8"))
SONAR_RATE_WINDOW_S = float(os.getenv("KOCHI_SONAR_RATE_WINDOW_S", "60"))
SONAR_TTL_S = int(os.getenv("KOCHI_SONAR_TTL_S", "900"))

# --------------------------------------------------------------------------- #
# judge demo (deterministic crisis walkthrough)
# --------------------------------------------------------------------------- #

#: Enables POST /api/v1/demo/*.  Off by default: a demo reading is synthetic and
#: must never look like a live gauge observation on a normal deployment.
DEMO_ENABLED = os.getenv("KOCHI_DEMO", "0") == "1"
DEMO_SECONDS = int(os.getenv("KOCHI_DEMO_SECONDS", "90"))
#: Rehearsal speed: 0.125 runs the 90 s walkthrough in 11 s with the same order.
DEMO_SPEED = min(5.0, max(0.01, float(os.getenv("KOCHI_DEMO_SPEED", "1"))))

# Chart thresholds - single source of truth for API, PDF and UI legend.
HAZARD_THRESHOLD = 0.70
IMPASSABLE_THRESHOLD = 0.85

HELPLINE = "0484 242 0000"

_log = logging.getLogger("kochi.config")


def production_guard() -> None:
    """Refuse configurations that would be unsafe in a real deployment."""
    if not IS_PRODUCTION:
        return
    if SIMULATION_ENABLED:
        raise RuntimeError("KOCHI_SIMULATION must be 0 when KOCHI_ENV=production")
    if not WEBHOOK_SECRET:
        _log.warning(
            "KOCHI_WEBHOOK_SECRET is unset: /api/v1/webhooks/drainage will reject all traffic"
        )
    if not ADMIN_TOKEN:
        _log.warning("KOCHI_ADMIN_TOKEN is unset: internal diagnostics endpoints stay locked")
    if DEMO_ENABLED:
        _log.warning(
            "KOCHI_DEMO=1: the judge demo writes synthetic gauge and canal values. "
            "Keep it off outside a scripted walkthrough."
        )
