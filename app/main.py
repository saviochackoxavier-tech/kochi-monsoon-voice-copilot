"""FastAPI application: tide, rainfall, risk matrix, reports, alerts and briefs."""

from __future__ import annotations

import asyncio
import base64
import binascii
import datetime as dt
import hashlib
import hmac
import json
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import config, database
from app.core import graph, vehicles
from app.core.geo import is_valid_coordinate
from app.models import AlertDelivery, AlertSubscription, WaterloggingReport
from app.schemas import (
    AcousticFeaturesIn,
    AlertSubscriptionIn,
    CameraIngestIn,
    AlertSubscriptionOut,
    DrainageWebhookIn,
    HazardReportIn,
    HazardReportOut,
    MeshSyncIn,
    NearbyResponse,
    SonarObservationIn,
    RainfallReading,
    ScenarioIn,
    TideReading,
    WaterloggingReportIn,
    WaterloggingReportOut,
)
from app.services import (
    acoustic_service,
    alerts,
    brief_service,
    demo_service,
    gauge_service,
    gemini_live,
    live_clients,
    mesh_service,
    rainfall_service,
    reporting,
    resilience,
    risk_service,
    scenario,
    scheduler as scheduler_module,
    sonar_service,
    snapshot_service,
    telemetry,
    tide_service,
    transit_service,
    twin_service,
    voice_bridge,
    voice_service,
    waterlogging_service,
)
from hazard_brief import pdf_generator, whatsapp_alert

STARTED_AT = time.time()


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.production_guard()
    database.ensure_configured()
    with database.session_scope() as session:
        gauge_service.restore(session)
    if config.SCHEDULER_ENABLED:
        scheduler_module.scheduler.start()
    camera_task = None
    if config.CAMERA_WORKER_ENABLED:
        camera_task = asyncio.create_task(gauge_service.worker_loop())
    try:
        yield
    finally:
        if camera_task is not None:
            camera_task.cancel()
            try:
                await camera_task
            except asyncio.CancelledError:
                pass
        await scheduler_module.scheduler.stop()


app = FastAPI(
    title="Kochi Tide & Monsoon Commute Forecaster",
    version="1.2.0",
    description="Surge-aware commute routing for the Kochi backwaters.",
    lifespan=lifespan,
)

NO_STORE = {"Cache-Control": "no-store"}

# Text assets are 4-6x smaller on the wire: the chart's CSS, JS and JSON.
app.add_middleware(GZipMiddleware, minimum_size=500)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(self), microphone=()")
    return response


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _parse_at(value: str | None) -> dt.datetime:
    if not value:
        return dt.datetime.now(dt.timezone.utc)
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="'at' must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


def _synthetic_history(hours: int, peak: float) -> List[Dict[str, Any]]:
    base = max(0.2, peak - 0.35)
    start = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    return [
        {
            "timestamp": (start - dt.timedelta(hours=hours - i)).isoformat().replace("+00:00", "Z"),
            "water_level_m": round(base + (peak - base) * (i / max(1, hours - 1)), 3),
            "station": "Cochin Port",
        }
        for i in range(hours)
    ]


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _require_admin(request: Request) -> None:
    if not config.ADMIN_TOKEN:
        raise HTTPException(status_code=503, detail="admin token is not configured")
    supplied = request.headers.get("x-kochi-admin-token", "")
    if not hmac.compare_digest(supplied, config.ADMIN_TOKEN):
        raise HTTPException(status_code=401, detail="invalid admin token")


def _waterlogging_overlay(session: Session) -> Dict[str, float]:
    return waterlogging_service.node_pressure(session)


# --------------------------------------------------------------------------- #
# health + operations
# --------------------------------------------------------------------------- #


@app.get("/health")
async def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "simulation": config.SIMULATION_ENABLED,
        "environment": config.APP_ENV,
        "version": app.version,
    }


@app.get("/api/v1/system/status")
async def system_status(session: Session = Depends(database.get_session)) -> Dict[str, Any]:
    subscriptions = session.execute(
        select(func.count()).select_from(AlertSubscription)
    ).scalar_one()
    deliveries = session.execute(select(func.count()).select_from(AlertDelivery)).scalar_one()
    active_clusters = reporting.active_clusters(session)
    return {
        "status": "ok",
        "environment": config.APP_ENV,
        "version": app.version,
        "uptime_s": round(time.time() - STARTED_AT, 1),
        "simulation": config.SIMULATION_ENABLED,
        "upstreams": resilience.breaker_stats(),
        "cache": {
            "tide": tide_service.cache_status(),
            "rainfall": rainfall_service.cache_status(),
        },
        "scheduler": scheduler_module.scheduler.status(),
        "waterlogging_matrix": waterlogging_service.matrix_status(),
        "hazard_reports": {
            "active_clusters": len(active_clusters),
            "confirmed_clusters": sum(1 for item in active_clusters if item["confirmed"]),
        },
        "alerts": {
            "subscriptions": int(subscriptions),
            "deliveries": int(deliveries),
            "dispatch_configured": bool(
                config.ALERT_WEBHOOK_URL
                or (config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN)
                or config.TELEGRAM_BOT_TOKEN
            ),
        },
        "sources": {
            "imd_configured": bool(config.IMD_TOKEN),
            "incois_configured": bool(config.INCOIS_ENDPOINT),
            "drainage_configured": bool(config.DRAINAGE_ENDPOINT),
            "webhook_configured": bool(config.WEBHOOK_SECRET),
        },
    }


# --------------------------------------------------------------------------- #
# tide + rainfall
# --------------------------------------------------------------------------- #


@app.get("/api/v1/tide/live", response_model=TideReading)
async def tide_live(response: Response) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return await tide_service.current_reading()


@app.get("/api/v1/tide/history")
async def tide_history(response: Response, hours: int = Query(24, ge=1, le=168)) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    try:
        samples = await tide_service.fetch_tide_history(hours)
        degraded = False
    except tide_service.UpstreamUnavailable:
        samples = _synthetic_history(hours, tide_service.cached_reading()["water_level_m"])
        degraded = True
    return {"hours": hours, "degraded": degraded, "samples": samples}


@app.get("/api/v1/rainfall/now", response_model=RainfallReading)
async def rainfall_now(
    response: Response,
    lat: float = Query(9.97, ge=-90.0, le=90.0),
    lon: float = Query(76.29, ge=-180.0, le=180.0),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    if not is_valid_coordinate(lat, lon):
        raise HTTPException(status_code=400, detail="invalid coordinate")
    return await rainfall_service.current_reading(lat, lon)


# --------------------------------------------------------------------------- #
# crowdsourced waterlogging
# --------------------------------------------------------------------------- #


@app.post("/api/v1/waterlogging/report", response_model=WaterloggingReportOut, status_code=201)
async def report_waterlogging(
    payload: WaterloggingReportIn,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    record = waterlogging_service.create_report(session, payload)
    return record.as_dict()


@app.get("/api/v1/waterlogging/nearby", response_model=NearbyResponse)
async def waterlogging_nearby(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    radius_m: float = Query(2500.0, ge=0.0, le=20000.0),
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    reports = waterlogging_service.nearby_reports(session, lat, lon, radius_m)
    return {"reports": reports, "count": len(reports), "radius_m": radius_m}


@app.get("/api/v1/waterlogging/matrix")
async def waterlogging_matrix(
    response: Response,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    cached = waterlogging_service.cached_matrix()
    if cached is not None:
        return cached
    return waterlogging_service.build_matrix(session)


# --------------------------------------------------------------------------- #
# verified crowdsourced hazard reports
# --------------------------------------------------------------------------- #


@app.post("/api/v1/hazards/reports", response_model=HazardReportOut, status_code=201)
async def hazard_report(
    payload: HazardReportIn,
    request: Request,
    background: BackgroundTasks,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    try:
        result = reporting.submit_report(session, payload, identity=_client_ip(request))
    except reporting.ReportRejected as exc:
        headers = (
            {"Retry-After": str(max(1, int(round(exc.retry_after))))}
            if exc.retry_after
            else None
        )
        raise HTTPException(status_code=exc.status_code, detail=str(exc), headers=headers) from exc

    if result["confirmed"] and config.ALERT_ON_REPORT:
        background.add_task(alerts.background_evaluate)

    report = result["report"]
    return {
        "id": report["id"],
        "cluster_id": result["cluster_id"],
        "corroborations": result["corroborations"],
        "confirmed": result["confirmed"],
        "route_recalculated": result["route_recalculated"],
        "depth_class": report["depth_class"] or "knee",
        "depth_cm": report["depth_cm"],
        "reporter": report["reporter"],
        "accepted": True,
    }


@app.get("/api/v1/chart/snapshot")
async def chart_snapshot(
    response: Response,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    """Offline seed: readings, graph, thresholds and confirmed flood pressure."""
    snapshot = await snapshot_service.build(session)
    response.headers["Cache-Control"] = "public, max-age=30"
    return snapshot


@app.get("/api/v1/civic/telemetry")
async def civic_telemetry(
    format: str = Query("geojson", pattern="^(geojson|csv)$"),
    window_hours: int = Query(24, ge=1, le=config.TELEMETRY_MAX_WINDOW_H),
    session: Session = Depends(database.get_session),
):
    """Read-only anonymized corridor bottlenecks for KMC / DDMA dashboards."""
    items, suppressed = telemetry.aggregate(session, window_hours)
    cache = {"Cache-Control": f"public, max-age={config.TELEMETRY_CACHE_S}"}
    if format == "csv":
        return Response(
            content=telemetry.to_csv(items, window_hours),
            media_type="text/csv; charset=utf-8",
            headers={
                **cache,
                "Content-Disposition": 'attachment; filename="kochi_civic_telemetry.csv"',
            },
        )
    return JSONResponse(
        telemetry.to_geojson(items, window_hours, suppressed), headers=cache
    )


@app.get("/api/v1/hazards/clusters")
async def hazard_clusters(session: Session = Depends(database.get_session)) -> Dict[str, Any]:
    clusters = reporting.active_clusters(session)
    return {
        "count": len(clusters),
        "confirmed": sum(1 for item in clusters if item["confirmed"]),
        "clusters": clusters,
    }


@app.delete("/api/v1/hazards/reports")
async def clear_hazard_reports(session: Session = Depends(database.get_session)) -> Dict[str, Any]:
    if not config.SIMULATION_ENABLED:
        raise HTTPException(status_code=403, detail="report purge is QA-only")
    removed = session.execute(delete(WaterloggingReport)).rowcount or 0
    session.commit()
    waterlogging_service.reset_matrix_cache()
    reporting.reset_state()
    return {"cleared": int(removed)}


# --------------------------------------------------------------------------- #
# municipal drainage feed + signed webhook
# --------------------------------------------------------------------------- #


@app.get("/api/v1/drainage/logs")
async def drainage_logs(request: Request) -> Dict[str, Any]:
    _require_admin(request)
    try:
        logs = await live_clients.fetch_drainage_logs()
        return {"degraded": False, "count": len(logs), "logs": logs}
    except tide_service.UpstreamUnavailable as exc:
        return {"degraded": True, "count": 0, "logs": [], "detail": str(exc)}


@app.post("/api/v1/webhooks/drainage")
async def drainage_webhook(
    request: Request,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    """Accept signed drainage logs from the corporation and ledger them."""
    if not config.WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="webhook secret is not configured")

    body = await request.body()
    if len(body) > config.WEBHOOK_MAX_BYTES:
        raise HTTPException(status_code=413, detail="webhook payload too large")

    expected = "sha256=" + hmac.new(
        config.WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    supplied = request.headers.get("x-kochi-signature", "")
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="invalid webhook signature")

    try:
        payload = DrainageWebhookIn.model_validate(json.loads(body or b"{}"))
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail="invalid drainage payload") from exc

    stored = 0
    for log in payload.logs:
        waterlogging_service.create_report(
            session,
            WaterloggingReportIn(
                lat=log.lat,
                lon=log.lon,
                depth_cm=log.depth_cm,
                reporter=log.reporter,
                verified=True,
                note=log.note,
            ),
        )
        stored += 1
    return {"accepted": True, "source": payload.source, "stored": stored}


# --------------------------------------------------------------------------- #
# corridor alert subscriptions + dispatch
# --------------------------------------------------------------------------- #


@app.post("/api/v1/alerts/subscriptions", response_model=AlertSubscriptionOut, status_code=201)
async def create_alert_subscription(
    payload: AlertSubscriptionIn,
    request: Request,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    _require_admin(request)
    try:
        record = alerts.create_subscription(session, payload)
    except graph.UnknownNodeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except alerts.AlertConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return record.as_dict()


@app.get("/api/v1/alerts/subscriptions")
async def read_alert_subscriptions(
    request: Request,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    _require_admin(request)
    records = alerts.list_subscriptions(session)
    return {"count": len(records), "subscriptions": [item.as_dict() for item in records]}


@app.post("/api/v1/alerts/evaluate")
async def evaluate_alerts(
    request: Request,
    force: bool = Query(False),
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    _require_admin(request)
    return await alerts.evaluate(session, force=force)


@app.delete("/api/v1/alerts/subscriptions")
async def purge_alert_subscriptions(
    request: Request,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    _require_admin(request)
    if not config.SIMULATION_ENABLED:
        raise HTTPException(status_code=403, detail="alert purge is QA-only")
    alerts.clear(session)
    return {"cleared": True}


@app.get("/api/v1/alerts/deliveries")
async def alert_deliveries(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    _require_admin(request)
    records = alerts.list_deliveries(session, limit)
    return {"count": len(records), "deliveries": [item.as_dict() for item in records]}


# --------------------------------------------------------------------------- #
# risk matrix + schedules
# --------------------------------------------------------------------------- #


@app.get("/api/v1/risk/matrix")
async def risk_matrix(
    response: Response,
    origin: str = Query(..., min_length=1, max_length=64),
    destination: str = Query(..., min_length=1, max_length=64),
    vehicle: str = Query("any", min_length=1, max_length=32),
    amphibious: bool = Query(False),
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    try:
        graph.resolve_node(origin)
        graph.resolve_node(destination)
        vehicles.resolve_vehicle(vehicle)
    except graph.UnknownNodeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except vehicles.UnknownVehicleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    tide, rain = await brief_service.readings()
    matrix = risk_service.build_matrix(
        origin,
        destination,
        tide["water_level_m"],
        rain["rainfall_24h_mm"],
        tide,
        rain,
        waterlogging=_waterlogging_overlay(session),
        vehicle_id=vehicle,
        amphibious=amphibious,
        backflow_mm=scenario.backflow_mm(),
    )
    try:
        telemetry.record_matrix(session, matrix)
    except Exception:  # noqa: BLE001 - telemetry must never fail a commuter query
        pass
    return matrix


@app.get("/api/v1/schedules/ksrtc")
async def ksrtc_schedule(
    response: Response,
    origin: str = Query("Edappally", max_length=64),
    destination: str = Query("Thevara", max_length=64),
    at: str | None = Query(None),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return transit_service.ksrtc_schedule(origin, destination, _parse_at(at))


@app.get("/api/v1/schedules/watermetro")
async def watermetro_schedule(
    response: Response,
    origin: str = Query("Edappally", max_length=64),
    destination: str = Query("Thevara", max_length=64),
    at: str | None = Query(None),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return transit_service.watermetro_schedule(origin, destination, _parse_at(at))


# --------------------------------------------------------------------------- #
# civic hazard briefs
# --------------------------------------------------------------------------- #


@app.get("/api/v1/brief/pdf")
async def brief_pdf(
    origin: str = Query("Edappally", max_length=64),
    destination: str = Query("Thevara", max_length=64),
    at: str | None = Query(None),
    vehicle: str = Query("any", min_length=1, max_length=32),
    amphibious: bool = Query(False),
    session: Session = Depends(database.get_session),
) -> Response:
    try:
        graph.resolve_node(origin)
        graph.resolve_node(destination)
        vehicles.resolve_vehicle(vehicle)
    except graph.UnknownNodeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except vehicles.UnknownVehicleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    context = await brief_service.build_context(
        origin,
        destination,
        _parse_at(at),
        waterlogging=_waterlogging_overlay(session),
        vehicle=vehicle,
        amphibious=amphibious,
        backflow_mm=scenario.backflow_mm(),
    )
    payload = pdf_generator.build_pdf(context)
    filename = f"{context['brief_no']}.pdf"
    return Response(
        content=payload,
        media_type="application/pdf",
        headers={
            **NO_STORE,
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Brief-No": context["brief_no"],
        },
    )


@app.get("/api/v1/brief/whatsapp", response_class=PlainTextResponse)
async def brief_whatsapp(
    origin: str = Query("Edappally", max_length=64),
    destination: str = Query("Thevara", max_length=64),
    at: str | None = Query(None),
    vehicle: str = Query("any", min_length=1, max_length=32),
    amphibious: bool = Query(False),
    session: Session = Depends(database.get_session),
) -> PlainTextResponse:
    try:
        graph.resolve_node(origin)
        graph.resolve_node(destination)
        vehicles.resolve_vehicle(vehicle)
    except graph.UnknownNodeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except vehicles.UnknownVehicleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    context = await brief_service.build_context(
        origin,
        destination,
        _parse_at(at),
        waterlogging=_waterlogging_overlay(session),
        vehicle=vehicle,
        amphibious=amphibious,
        backflow_mm=scenario.backflow_mm(),
    )
    text = whatsapp_alert.build_whatsapp_text(context)
    return PlainTextResponse(text, headers=NO_STORE)


# --------------------------------------------------------------------------- #
# synthetic surge injection (QA only)
# --------------------------------------------------------------------------- #


@app.get("/api/v1/sim/scenario")
async def sim_state() -> Dict[str, Any]:
    return scenario.snapshot()


@app.post("/api/v1/sim/scenario")
async def sim_apply(payload: ScenarioIn) -> Dict[str, Any]:
    if not config.SIMULATION_ENABLED:
        raise HTTPException(status_code=403, detail="synthetic surge injection is disabled")
    return scenario.apply(payload.model_dump(exclude_none=True))


@app.delete("/api/v1/sim/scenario")
async def sim_reset(session: Session = Depends(database.get_session)) -> Dict[str, Any]:
    if not config.SIMULATION_ENABLED:
        raise HTTPException(status_code=403, detail="synthetic surge injection is disabled")
    tide_service.reset_cache()
    rainfall_service.reset_cache()
    waterlogging_service.reset_matrix_cache()
    resilience.reset_breakers()
    mesh_service.reset(session)
    acoustic_service.reset()
    gauge_service.reset(session)
    sonar_service.reset()
    demo_service.reset()
    return scenario.reset()


# --------------------------------------------------------------------------- #
# voice co-pilot (Gemini Live bridge)
# --------------------------------------------------------------------------- #


@app.websocket("/api/v1/voice/bridge")
async def voice_bridge_socket(websocket: WebSocket) -> None:
    await websocket.accept()

    async def emit(payload: dict) -> None:
        await websocket.send_json(payload)

    bridge = voice_bridge.VoiceBridge(emit)
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("text") is not None:
                await bridge.handle(message["text"])
            elif message.get("bytes") is not None:
                await bridge.handle(message["bytes"])
    except WebSocketDisconnect:
        pass
    finally:
        await bridge.close()


@app.get("/api/v1/voice/status")
async def voice_status(response: Response) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return voice_service.status()


# --------------------------------------------------------------------------- #
# acoustic microburst detection (features only, never audio)
# --------------------------------------------------------------------------- #


@app.post("/api/v1/acoustic/microburst")
async def acoustic_microburst(
    payload: AcousticFeaturesIn,
    response: Response,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    if payload.node:
        try:
            graph.resolve_node(payload.node)
        except graph.UnknownNodeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return acoustic_service.ingest(session, payload)


@app.get("/api/v1/acoustic/status")
async def acoustic_status(response: Response) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return acoustic_service.status()


# --------------------------------------------------------------------------- #
# bucket-brigade mesh relay
# --------------------------------------------------------------------------- #


@app.get("/api/v1/mesh/key")
async def mesh_key(response: Response) -> Dict[str, Any]:
    """Pre-shared peer key, cached while online for offline packet signing."""
    response.headers.update(NO_STORE)
    return {
        "key": mesh_service.peer_key(),
        "algorithm": "HMAC-SHA256-128",
        "packet_bytes": mesh_service.PACKET_BYTES,
        "max_packet_bytes": config.MESH_MAX_PACKET_BYTES,
        "ttl_s": config.MESH_TTL_S,
    }


@app.post("/api/v1/mesh/sync")
async def mesh_sync(
    payload: MeshSyncIn,
    response: Response,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    if len(payload.packets) > config.MESH_MAX_SYNC_PACKETS:
        raise HTTPException(status_code=413, detail="too many packets in one sync")
    raw = []
    for encoded in payload.packets:
        try:
            raw.append(base64.b64decode(encoded, validate=True))
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=400, detail="packets must be base64") from exc
    report = mesh_service.merge(session, raw)
    return {"report": report, "state": mesh_service.state_payload(session)}


@app.get("/api/v1/mesh/state")
async def mesh_state(
    response: Response, session: Session = Depends(database.get_session)
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return mesh_service.state_payload(session)


@app.get("/api/v1/mesh/packets")
async def mesh_packets(
    response: Response, session: Session = Depends(database.get_session)
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    packets = mesh_service.export_packets(session)
    return {"count": len(packets), "packets": packets}


@app.delete("/api/v1/mesh/packets")
async def clear_mesh(
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    if not config.SIMULATION_ENABLED:
        raise HTTPException(status_code=403, detail="mesh purge is QA-only")
    mesh_service.reset(session)
    acoustic_service.reset()
    return {"cleared": True}


# --------------------------------------------------------------------------- #
# CCTV staff-gauge vision
# --------------------------------------------------------------------------- #


@app.get("/api/v1/cameras/status")
async def cameras_status(response: Response) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return gauge_service.status()


@app.get("/api/v1/cameras/readings")
async def camera_readings(
    response: Response, session: Session = Depends(database.get_session)
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return {
        "readings": gauge_service.recent(session),
        "overlay_mm": gauge_service.overlay_mm(),
    }


@app.post("/api/v1/cameras/ingest")
async def camera_ingest(
    payload: CameraIngestIn,
    response: Response,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    """QA-only synthetic gauge ground truth; production readings use Vision."""
    response.headers.update(NO_STORE)
    if not config.SIMULATION_ENABLED:
        raise HTTPException(status_code=403, detail="synthetic gauge ingest is QA-only")
    feed = gauge_service.feed_by_id(payload.feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="unknown camera feed")
    try:
        return gauge_service.ingest(
            session,
            feed,
            payload.water_depth_cm,
            payload.confidence,
            source="synthetic-gauge",
        )
    except gauge_service.GaugeRejected as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/cameras/scan")
async def camera_scan(
    request: Request,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    if not config.SIMULATION_ENABLED:
        _require_admin(request)
    report = await gauge_service.scan_once(session)
    report["status"] = gauge_service.status()
    return report


@app.post("/api/v1/cameras/benchmark")
async def camera_benchmark(request: Request) -> Dict[str, Any]:
    """Grade Vision OCR against the labelled staff-gauge frames, in centimetres."""
    if not config.SIMULATION_ENABLED:
        _require_admin(request)
    try:
        return await gauge_service.benchmark()
    except Exception as exc:  # noqa: BLE001 - a benchmark run must never 500
        return {
            "verified": False,
            "frames": 0,
            "graded": 0,
            "rows": [],
            "reason": str(exc),
            "vision_configured": bool(config.GEMINI_API_KEY),
        }


# --------------------------------------------------------------------------- #
# acoustic hydro-sonar
# --------------------------------------------------------------------------- #


@app.get("/api/v1/sonar/status")
async def sonar_status(response: Response) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return sonar_service.status()


@app.post("/api/v1/sonar/observations")
async def sonar_observation(
    payload: SonarObservationIn,
    response: Response,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    try:
        return sonar_service.observe(session, payload)
    except sonar_service.SonarRejected as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --------------------------------------------------------------------------- #
# digital twin forecast
# --------------------------------------------------------------------------- #


@app.get("/api/v1/twin/forecast")
async def twin_forecast(
    response: Response,
    minutes: int = Query(45, ge=5, le=45),
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    tide, rain = await brief_service.readings()
    forecast = twin_service.frames(
        tide,
        rain,
        backflow_mm=scenario.backflow_mm(),
        waterlogging=_waterlogging_overlay(session),
        mesh_flood=mesh_service.flood_mm(),
        gauge_mm=gauge_service.overlay_mm(),
    )
    forecast["frames"] = [
        frame for frame in forecast["frames"] if frame["minute"] <= minutes
    ]
    forecast["vectors_total"] = sum(
        len(frame["vectors"]) for frame in forecast["frames"]
    )
    forecast["requested_minutes"] = minutes
    return forecast


# --------------------------------------------------------------------------- #
# diagnostics + live Gemini smoke
# --------------------------------------------------------------------------- #


@app.get("/api/v1/diagnostics")
async def diagnostics(response: Response) -> Dict[str, Any]:
    """One read for the [DIAGNOSTICS] HUD.  FPS is measured in the browser."""
    response.headers.update(NO_STORE)
    return {
        "gemini": {
            "api_key_configured": bool(config.GEMINI_API_KEY),
            "live_model": config.GEMINI_LIVE_MODEL,
            "vision_model": config.VISION_MODEL,
            "live_rtt_target_ms": config.VOICE_ROUNDTRIP_TARGET_MS,
            "tool_latency_budget_ms": config.VOICE_LATENCY_BUDGET_MS,
        },
        "vision": gauge_service.status(),
        "voice": voice_service.status(),
        "sonar": sonar_service.status(),
        "demo": demo_service.state(),
        "client": {
            "fps": None,
            "source": "requestAnimationFrame in /diagnostics.js",
        },
    }


@app.post("/api/v1/voice/smoke")
async def voice_smoke(request: Request) -> Dict[str, Any]:
    """One real Live turn with a measured round trip; degrades instead of 500."""
    if not config.SIMULATION_ENABLED:
        _require_admin(request)
    return await gemini_live.smoke_test()


# --------------------------------------------------------------------------- #
# judge demo orchestration
# --------------------------------------------------------------------------- #


@app.get("/api/v1/demo/script")
async def demo_script(response: Response) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    return demo_service.script()


@app.post("/api/v1/demo/start")
async def demo_start(
    response: Response, session: Session = Depends(database.get_session)
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    if not config.DEMO_ENABLED:
        raise HTTPException(status_code=403, detail="judge demo is not enabled (set KOCHI_DEMO=1)")
    return demo_service.start(session)


@app.post("/api/v1/demo/step/{step_id}")
async def demo_step(
    step_id: str,
    response: Response,
    session: Session = Depends(database.get_session),
) -> Dict[str, Any]:
    response.headers.update(NO_STORE)
    try:
        return demo_service.apply_step(session, step_id)
    except demo_service.DemoUnavailable as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.delete("/api/v1/demo/state")
async def demo_reset(session: Session = Depends(database.get_session)) -> Dict[str, Any]:
    if not config.SIMULATION_ENABLED:
        raise HTTPException(status_code=403, detail="demo reset is QA-only")
    demo_service.reset()
    scenario.reset()
    gauge_service.reset(session)
    return {"reset": True}


# --------------------------------------------------------------------------- #
# static chart (mounted last so API routes win)
# --------------------------------------------------------------------------- #

app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="chart")
