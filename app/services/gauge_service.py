"""CCTV staff-gauge ingestion: snapshot -> Gemini Vision -> edge depths.

Feeds are declared, never presumed: the default registry carries labels and
chart nodes but no stream URLs, and ``KOCHI_CAMERA_FEEDS`` supplies the real
public snapshot endpoints.  Extraction is injectable so the pipeline is tested
without a Vision key, and every reading still goes through the same confidence
and range gates before it can influence routing.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config, database
from app.core import graph
from app.models import GaugeReading

DEFAULT_FEEDS: List[Dict[str, str]] = [
    {
        "id": "mullassery-sluice",
        "label": "MULLASSERY SLUICE GAUGE",
        "node": "MG Road",
        "url": "",
    },
    {
        "id": "thevara-canal",
        "label": "THEVARA CANAL GAUGE",
        "node": "Thevara",
        "url": "",
    },
    {
        "id": "vyttila-underpass",
        "label": "VYTTILA UNDERPASS GAUGE",
        "node": "Vyttila",
        "url": "",
    },
]

VISION_PROMPT = (
    "You read painted staff gauges in Kochi monsoon camera frames. Return only JSON "
    "matching the schema. water_depth_cm is the water line read against the printed "
    "centimetre ticks (0-300); confidence is 0-1 and must drop below 0.5 when the "
    "meniscus, ticks or gauge plate are unclear. gauge_id is the printed plate id or "
    "an empty string. Never estimate from reflections or rain streaks."
)

VISION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "water_depth_cm": {"type": "NUMBER"},
        "confidence": {"type": "NUMBER"},
        "gauge_id": {"type": "STRING"},
    },
    "required": ["water_depth_cm", "confidence"],
}

OVERLAY: Dict[str, int] = {}
LAST_SCAN: Dict[str, Any] = {}


class VisionUnavailable(RuntimeError):
    """Gemini Vision is not configured or the frame could not be read."""


class VisionQuotaExceeded(VisionUnavailable):
    """The free-tier quota or per-minute rate limit is spent (HTTP 429)."""


class GaugeRejected(RuntimeError):
    """A reading outside the physical range or below the confidence gate."""


async def _frame_fetcher(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=config.VISION_TIMEOUT_S, follow_redirects=True) as client:
        response = await client.get(url, headers={"Accept": "image/jpeg, image/png"})
        response.raise_for_status()
        return response.content


def feeds() -> List[Dict[str, str]]:
    raw = (config.CAMERA_FEEDS_JSON or "").strip()
    if not raw:
        return [dict(feed) for feed in DEFAULT_FEEDS]
    try:
        parsed = json.loads(raw)
    except ValueError:
        return [dict(feed) for feed in DEFAULT_FEEDS]
    if not isinstance(parsed, list):
        return [dict(feed) for feed in DEFAULT_FEEDS]
    registry = []
    for item in parsed:
        if not isinstance(item, dict) or not item.get("id") or not item.get("node"):
            continue
        registry.append(
            {
                "id": str(item["id"]),
                "label": str(item.get("label") or item["id"]),
                "node": str(item["node"]),
                "url": str(item.get("url") or ""),
            }
        )
    return registry


def feed_by_id(feed_id: str) -> Optional[Dict[str, str]]:
    for feed in feeds():
        if feed["id"] == feed_id:
            return feed
    return None


def parse_vision_text(text: str) -> Dict[str, Any]:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise VisionUnavailable("vision response was not JSON") from exc
    if not isinstance(payload, dict):
        raise VisionUnavailable("vision response must be an object")
    depth = payload.get("water_depth_cm")
    confidence = payload.get("confidence")
    try:
        depth_cm = float(depth)
        confidence = float(confidence)
    except (TypeError, ValueError) as exc:
        raise VisionUnavailable("vision response is missing a gauge reading") from exc
    if confidence < 0 or confidence > 1:
        raise VisionUnavailable("confidence must be 0-1")
    if depth_cm < 0 or depth_cm > config.GAUGE_MAX_DEPTH_CM:
        raise VisionUnavailable("gauge reading is outside the staff range")
    return {
        "water_depth_cm": round(depth_cm, 1),
        "confidence": round(confidence, 3),
        "gauge_id": str(payload.get("gauge_id") or ""),
    }


def vision_request(frame: bytes, feed: Dict[str, str], *, api_key: str, model: str) -> Dict[str, Any]:
    return {
        "contents": [
            {
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": "image/jpeg",
                            "data": base64.b64encode(frame).decode("ascii"),
                        }
                    },
                    {"text": VISION_PROMPT + f"\nGauge plate: {feed['label']}."},
                ]
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": VISION_SCHEMA,
            "temperature": 0,
            "mediaResolution": "MEDIA_RESOLUTION_HIGH",
        },
    }


async def extract_with_gemini(
    frame: bytes,
    feed: Dict[str, str],
    *,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    endpoint: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    key = api_key if api_key is not None else config.GEMINI_API_KEY
    if not key:
        raise VisionUnavailable("GEMINI_API_KEY is not configured")
    target_model = model or config.VISION_MODEL
    base = endpoint or config.VISION_ENDPOINT
    url = f"{base.rstrip('/')}/{target_model}:generateContent?key={key}"
    payload = vision_request(frame, feed, api_key=key, model=target_model)
    owns_client = client is None
    session = client or httpx.AsyncClient(timeout=config.VISION_TIMEOUT_S)
    try:
        response = await session.post(url, json=payload)
        # Quota and upstream failures are expected during a live demo: name them
        # so the caller can fall back instead of failing the whole scan.
        if response.status_code == 429:
            raise VisionQuotaExceeded("vision quota or rate limit reached (HTTP 429)")
        if response.status_code in {500, 502, 503, 504}:
            raise VisionUnavailable(
                f"vision upstream unavailable (HTTP {response.status_code})"
            )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise VisionUnavailable(f"vision request failed: {exc}") from exc
    finally:
        if owns_client:
            await session.aclose()
    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionUnavailable("vision response had no candidate text") from exc
    return parse_vision_text(text)


def ingest(
    session: Session,
    feed: Dict[str, str],
    water_depth_cm: float,
    confidence: float,
    *,
    source: str = "vision",
) -> Dict[str, Any]:
    try:
        node = graph.resolve_node(feed["node"]).name
    except graph.UnknownNodeError as exc:
        raise GaugeRejected(f"feed node {feed['node']!r} is not charted") from exc
    depth_cm = float(water_depth_cm)
    if depth_cm < 0 or depth_cm > config.GAUGE_MAX_DEPTH_CM:
        raise GaugeRejected("gauge depth is outside the staff range")
    if float(confidence) < config.VISION_MIN_CONFIDENCE:
        return {
            "accepted": False,
            "reason": "below confidence gate",
            "feed_id": feed["id"],
            "node": node,
            "confidence": round(float(confidence), 3),
        }
    row = GaugeReading(
        feed_id=feed["id"],
        node=node,
        depth_cm=round(depth_cm, 1),
        confidence=round(float(confidence), 3),
        source=source,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    OVERLAY[node] = int(round(depth_cm * 10))
    result = row.as_dict()
    result["accepted"] = True
    return result


async def ingest_frame(
    session: Session,
    feed_id: str,
    frame: bytes,
    extractor: Optional[Callable[[bytes, Dict[str, str]], Awaitable[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    feed = feed_by_id(feed_id)
    if feed is None:
        raise GaugeRejected(f"unknown camera feed {feed_id!r}")
    if not frame:
        raise GaugeRejected("empty frame")
    reader = extractor or extract_with_gemini
    reading = await reader(frame, feed)
    return ingest(
        session,
        feed,
        reading["water_depth_cm"],
        reading["confidence"],
        source="vision",
    )


def seeded_reading(session: Session, feed: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """The last accepted reading for a feed's node, used as quota fallback."""
    try:
        node = graph.resolve_node(feed["node"]).name
    except graph.UnknownNodeError:
        return None
    return latest(session, node)


async def scan_once(
    session: Session,
    *,
    fetcher: Optional[Callable[[str], Awaitable[bytes]]] = None,
    extractor: Optional[Callable[[bytes, Dict[str, str]], Awaitable[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    registry = feeds()
    fetch = fetcher or _frame_fetcher
    results: List[Dict[str, Any]] = []
    accepted = 0
    fallbacks = 0
    started = time.perf_counter()
    for feed in registry:
        if not feed.get("url"):
            results.append({"feed_id": feed["id"], "status": "no-stream"})
            continue
        try:
            frame = await fetch(feed["url"])
            outcome = await ingest_frame(session, feed["id"], frame, extractor)
        except VisionQuotaExceeded as exc:
            # A demo must not stop on a spent quota: keep the edge weights the
            # last accepted reading already produced, and say so in the report.
            fallbacks += 1
            baseline = seeded_reading(session, feed)
            results.append(
                {
                    "feed_id": feed["id"],
                    "status": "fallback",
                    "detail": str(exc),
                    "source": "seeded-baseline" if baseline else "none",
                    "reading": baseline,
                }
            )
            continue
        except Exception as exc:  # noqa: BLE001 - one bad camera never stops the scan
            results.append({"feed_id": feed["id"], "status": "error", "detail": str(exc)})
            continue
        if outcome.get("accepted"):
            accepted += 1
        results.append({"feed_id": feed["id"], "status": "read", "reading": outcome})
    report = {
        "feeds": len(registry),
        "accepted": accepted,
        "fallbacks": fallbacks,
        "results": results,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        "at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    LAST_SCAN.clear()
    LAST_SCAN.update(report)
    return report


def latest(session: Session, node: str) -> Optional[Dict[str, Any]]:
    row = (
        session.execute(
            select(GaugeReading)
            .where(GaugeReading.node == node)
            .order_by(GaugeReading.id.desc())
        )
        .scalars()
        .first()
    )
    return row.as_dict() if row else None


def recent(session: Session, limit: int = 12) -> List[Dict[str, Any]]:
    rows = (
        session.execute(
            select(GaugeReading).order_by(GaugeReading.id.desc()).limit(int(limit))
        )
        .scalars()
        .all()
    )
    return [row.as_dict() for row in rows]


def overlay_mm() -> Dict[str, int]:
    return dict(OVERLAY)


def benchmark_frames() -> List[Dict[str, Any]]:
    """Read benchmark/gauges/labels.json; a missing set is an empty run, not a crash."""
    labels_path = config.GAUGE_BENCHMARK_DIR / "labels.json"
    if not labels_path.exists():
        return []
    try:
        payload = json.loads(labels_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    frames = payload.get("frames") if isinstance(payload, dict) else None
    if not isinstance(frames, list):
        return []
    rows = []
    for item in frames:
        if not isinstance(item, dict) or not item.get("file"):
            continue
        try:
            truth = float(item.get("water_depth_cm"))
        except (TypeError, ValueError):
            continue
        rows.append(
            {
                "file": str(item["file"]),
                "feed_id": str(item.get("feed_id") or ""),
                "water_depth_cm": round(truth, 1),
                "condition": str(item.get("condition") or "clear"),
            }
        )
    return rows


def accuracy_score(mean_abs_error_cm: float) -> float:
    """Map mean absolute error to the 1-10 score asked for by the evaluation.

    1 cm or better scores 10; every extra 0.5 cm of error removes one point.
    """
    return round(max(1.0, min(10.0, 10.0 - (max(0.0, mean_abs_error_cm - 1.0) * 2.0))), 1)


async def benchmark(
    extractor: Optional[Callable[[bytes, Dict[str, str]], Awaitable[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Grade Vision gauge OCR against ground-truth labels, in centimetres."""
    frames = benchmark_frames()
    reader = extractor or extract_with_gemini
    rows: List[Dict[str, Any]] = []
    abs_errors: List[float] = []
    started = time.perf_counter()
    for item in frames:
        frame_path = config.GAUGE_BENCHMARK_DIR / item["file"]
        feed = feed_by_id(item["feed_id"]) or DEFAULT_FEEDS[0]
        row: Dict[str, Any] = {
            "file": item["file"],
            "condition": item["condition"],
            "feed_id": feed["id"],
            "expected_cm": item["water_depth_cm"],
        }
        if not frame_path.exists():
            row.update({"status": "missing-frame", "read_cm": None, "error_cm": None})
            rows.append(row)
            continue
        if extractor is None and not config.GEMINI_API_KEY:
            row.update({"status": "no-key", "read_cm": None, "error_cm": None})
            rows.append(row)
            continue
        try:
            reading = await reader(frame_path.read_bytes(), feed)
        except VisionQuotaExceeded as exc:
            row.update({"status": "quota", "read_cm": None, "error_cm": None, "detail": str(exc)})
            rows.append(row)
            continue
        except Exception as exc:  # noqa: BLE001 - one bad frame never voids the set
            row.update({"status": "error", "read_cm": None, "error_cm": None, "detail": str(exc)})
            rows.append(row)
            continue
        error = abs(float(reading["water_depth_cm"]) - item["water_depth_cm"])
        abs_errors.append(error)
        row.update(
            {
                "status": "graded",
                "read_cm": round(float(reading["water_depth_cm"]), 1),
                "error_cm": round(error, 2),
                "confidence": reading.get("confidence"),
            }
        )
        rows.append(row)

    graded = len(abs_errors)
    mean_abs_error = round(sum(abs_errors) / graded, 2) if graded else None
    worst = round(max(abs_errors), 2) if abs_errors else None
    within = sum(1 for error in abs_errors if error <= config.VISION_ACCURACY_TARGET_CM)
    return {
        "verified": bool(graded) and graded == len(frames),
        "frames": len(frames),
        "graded": graded,
        "dataset": str(config.GAUGE_BENCHMARK_DIR),
        "dataset_synthetic": _labels_are_synthetic(),
        "model": config.VISION_MODEL,
        "vision_configured": bool(config.GEMINI_API_KEY),
        "target_cm": config.VISION_ACCURACY_TARGET_CM,
        "mean_abs_error_cm": mean_abs_error,
        "max_abs_error_cm": worst,
        "within_target": within,
        "accuracy_score": accuracy_score(mean_abs_error) if mean_abs_error is not None else None,
        "within_target_flag": bool(mean_abs_error is not None and mean_abs_error <= config.VISION_ACCURACY_TARGET_CM),
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        "rows": rows,
    }


def _labels_are_synthetic() -> bool:
    labels_path = config.GAUGE_BENCHMARK_DIR / "labels.json"
    try:
        payload = json.loads(labels_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(payload.get("synthetic")) if isinstance(payload, dict) else False


def restore(session: Session) -> Dict[str, int]:
    """Rebuild the gauge overlay from the newest reading per node."""
    latest: Dict[str, GaugeReading] = {}
    for row in session.execute(select(GaugeReading)).scalars():
        current = latest.get(row.node)
        if current is None or row.id > current.id:
            latest[row.node] = row
    OVERLAY.clear()
    for node, row in latest.items():
        OVERLAY[node] = int(round(float(row.depth_cm) * 10))
    return dict(OVERLAY)


def status() -> Dict[str, Any]:
    registry = feeds()
    return {
        "feeds": [
            {
                "id": feed["id"],
                "label": feed["label"],
                "node": feed["node"],
                "stream_configured": bool(feed.get("url")),
            }
            for feed in registry
        ],
        "vision_configured": bool(config.GEMINI_API_KEY),
        "vision_model": config.VISION_MODEL,
        "worker_enabled": config.CAMERA_WORKER_ENABLED,
        "interval_s": config.CAMERA_INTERVAL_S,
        "min_confidence": config.VISION_MIN_CONFIDENCE,
        "max_depth_cm": config.GAUGE_MAX_DEPTH_CM,
        "overlay_mm": overlay_mm(),
        "last_scan": dict(LAST_SCAN) or None,
        "benchmark": {
            "frames": len(benchmark_frames()),
            "target_cm": config.VISION_ACCURACY_TARGET_CM,
            "dataset_configured": (config.GAUGE_BENCHMARK_DIR / "labels.json").exists(),
        },
    }


def reset(session: Optional[Session] = None) -> None:
    OVERLAY.clear()
    LAST_SCAN.clear()
    if session is not None:
        session.execute(delete(GaugeReading))
        session.commit()


async def worker_loop(stop: Optional[asyncio.Event] = None) -> None:
    """Background scan: fetch every configured snapshot on the interval."""
    while True:
        try:
            with database.session_scope() as session:
                await scan_once(session)
        except Exception:  # noqa: BLE001 - the worker must survive one bad cycle
            pass
        if stop is not None and stop.is_set():
            return
        try:
            await asyncio.wait_for(
                stop.wait() if stop is not None else asyncio.sleep(config.CAMERA_INTERVAL_S),
                timeout=config.CAMERA_INTERVAL_S,
            )
            return
        except asyncio.TimeoutError:
            continue
