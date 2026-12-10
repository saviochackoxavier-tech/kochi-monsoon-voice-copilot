"""Threshold-triggered civic hazard briefs for subscribed corridors.

Subscriptions are evaluated against the live matrix; a corridor is alerted when
its worst node crosses the SEVERE (impassable) threshold.  Deliveries go out
through Twilio WhatsApp, Telegram or a signed generic webhook, with a breaker,
bounded retries, a per-subscription cooldown and a delivery ledger.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config, database
from app.core import graph
from app.models import AlertDelivery, AlertSubscription
from app.schemas import AlertSubscriptionIn
from app.services import brief_service, waterlogging_service
from app.services.errors import UpstreamUnavailable
from app.services.resilience import breaker
from hazard_brief import whatsapp_alert

_log = logging.getLogger("kochi.alerts")

_PHONE = re.compile(r"^\+[1-9]\d{7,14}$")

_ALERT_BREAKER = breaker(
    "alerts",
    failure_threshold=3,
    recovery_timeout_s=config.ALERT_COOLDOWN_S,
    retries=max(0, config.ALERT_MAX_ATTEMPTS - 1),
    backoff_s=0.2,
)


class AlertConfigError(ValueError):
    """A subscription target cannot be dialled."""


def _naive_utc(now: Optional[dt.datetime] = None) -> dt.datetime:
    if now is None:
        return dt.datetime.utcnow()
    if now.tzinfo is not None:
        return now.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return now


def _validate_target(channel: str, target: str) -> str:
    value = target.strip()
    if channel == "whatsapp":
        number = value[9:] if value.startswith("whatsapp:") else value
        if not _PHONE.match(number):
            raise AlertConfigError("whatsapp target must be an E.164 number, e.g. +919876543210")
        return number
    if channel == "telegram":
        if not re.match(r"^-?\d{5,20}$", value) and not value.startswith("http"):
            raise AlertConfigError("telegram target must be a numeric chat id")
        return value
    if not re.match(r"^https?://", value):
        raise AlertConfigError("webhook target must be an http(s) URL")
    if config.IS_PRODUCTION and value.startswith("http://") and not any(
        host in value for host in ("127.0.0.1", "localhost")
    ):
        raise AlertConfigError("webhook target must use https in production")
    return value


def create_subscription(session: Session, payload: AlertSubscriptionIn) -> AlertSubscription:
    origin = graph.resolve_node(payload.origin).name
    destination = graph.resolve_node(payload.destination).name
    if origin == destination:
        raise AlertConfigError("origin and destination must differ")
    target = _validate_target(payload.channel, payload.target)
    corridor = f"{origin}\u2013{destination}"

    existing = session.execute(
        select(AlertSubscription)
        .where(AlertSubscription.corridor == corridor)
        .where(AlertSubscription.channel == payload.channel)
        .where(AlertSubscription.target == target)
    ).scalars().first()
    if existing is not None:
        return existing

    record = AlertSubscription(
        corridor=corridor,
        origin=origin,
        destination=destination,
        channel=payload.channel,
        target=target,
        active=True,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return record


def list_subscriptions(session: Session) -> List[AlertSubscription]:
    stmt = select(AlertSubscription).order_by(AlertSubscription.id)
    return list(session.execute(stmt).scalars())


def list_deliveries(session: Session, limit: int = 50) -> List[AlertDelivery]:
    stmt = select(AlertDelivery).order_by(AlertDelivery.id.desc()).limit(max(1, min(limit, 200)))
    return list(session.execute(stmt).scalars())


def clear(session: Session) -> None:
    session.execute(delete(AlertDelivery))
    session.execute(delete(AlertSubscription))
    session.commit()


def _payload(subscription: AlertSubscription, text: str, context: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "channel": subscription.channel,
        "corridor": subscription.corridor,
        "level": "SEVERE",
        "max_risk": context["max_risk"],
        "brief_no": context["brief_no"],
        "issued_at": context["issued_at"],
        "text": text,
    }


def _build_request(
    subscription: AlertSubscription, text: str, context: Dict[str, Any]
) -> Tuple[Optional[str], Dict[str, Any], str]:
    """Return (url, httpx keyword arguments, transport label)."""
    if subscription.channel == "whatsapp":
        if config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN and config.TWILIO_WHATSAPP_FROM:
            url = (
                "https://api.twilio.com/2010-04-01/Accounts/"
                f"{config.TWILIO_ACCOUNT_SID}/Messages.json"
            )
            return (
                url,
                {
                    "data": {
                        "From": f"whatsapp:{config.TWILIO_WHATSAPP_FROM}",
                        "To": f"whatsapp:{subscription.target}",
                        "Body": text,
                    },
                    "auth": (config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN),
                },
                "twilio",
            )
        if subscription.target.startswith("http"):
            return subscription.target, {"json": _payload(subscription, text, context)}, "webhook"
        if config.ALERT_WEBHOOK_URL:
            return (
                config.ALERT_WEBHOOK_URL,
                {"json": _payload(subscription, text, context)},
                "webhook",
            )
        return None, {}, "unconfigured"

    if subscription.channel == "telegram":
        if config.TELEGRAM_BOT_TOKEN:
            url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
            return (
                url,
                {
                    "json": {
                        "chat_id": subscription.target,
                        "text": text,
                        "disable_web_page_preview": True,
                    }
                },
                "telegram",
            )
        if config.ALERT_WEBHOOK_URL:
            return (
                config.ALERT_WEBHOOK_URL,
                {"json": _payload(subscription, text, context)},
                "webhook",
            )
        return None, {}, "unconfigured"

    if subscription.target.startswith("http") and not config.ALERT_WEBHOOK_URL:
        return subscription.target, {"json": _payload(subscription, text, context)}, "webhook"
    url = config.ALERT_WEBHOOK_URL or subscription.target
    if not url:
        return None, {}, "unconfigured"
    return url, {"json": _payload(subscription, text, context)}, "webhook"


async def _post(url: str, **kwargs: Any) -> int:
    headers = {"User-Agent": "kochi-alert-dispatch/1.1"}
    if config.ALERT_WEBHOOK_TOKEN:
        headers["X-Kochi-Token"] = config.ALERT_WEBHOOK_TOKEN
    async with httpx.AsyncClient(timeout=config.ALERT_TIMEOUT_S) as client:
        response = await client.post(url, headers=headers, **kwargs)
        response.raise_for_status()
        return response.status_code


async def _dispatch(
    session: Session,
    subscription: AlertSubscription,
    text: str,
    context: Dict[str, Any],
    now_dt: dt.datetime,
) -> Dict[str, Any]:
    started = time.perf_counter()
    url, kwargs, label = _build_request(subscription, text, context)
    delivery = AlertDelivery(
        subscription_id=subscription.id,
        corridor=subscription.corridor,
        channel=subscription.channel,
        status="failed",
        brief_no=context["brief_no"],
    )

    if url is None:
        delivery.status = "skipped"
        delivery.error = "no alert transport configured"
    else:
        try:
            delivery.http_status = await _ALERT_BREAKER.call(lambda: _post(url, **kwargs))
            delivery.status = "sent"
            subscription.last_sent_at = now_dt
        except UpstreamUnavailable as exc:
            delivery.error = str(exc)[:280]
        except Exception as exc:  # noqa: BLE001 - a bad target must not kill the loop
            delivery.error = f"{type(exc).__name__}: {exc}"[:280]

    delivery.latency_ms = (time.perf_counter() - started) * 1000.0
    session.add(delivery)
    session.commit()
    session.refresh(delivery)
    return {"transport": label, **delivery.as_dict()}


async def evaluate(
    session: Session,
    *,
    force: bool = False,
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """Evaluate every active corridor and dispatch alerts on SEVERE breaches."""
    now_dt = _naive_utc(now)
    subscriptions = [
        item for item in list_subscriptions(session) if item.active
    ]
    if not subscriptions:
        return {"evaluated": 0, "dispatched": [], "skipped": [], "severe": []}

    overlay = waterlogging_service.node_pressure(session, now_dt)
    dispatched: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    severe: List[str] = []

    for subscription in subscriptions:
        context = await brief_service.build_context(
            subscription.origin,
            subscription.destination,
            now_dt.replace(tzinfo=dt.timezone.utc),
            waterlogging=overlay,
        )
        max_risk = float(context["max_risk"])
        if max_risk < config.IMPASSABLE_THRESHOLD:
            skipped.append(
                {
                    "subscription_id": subscription.id,
                    "corridor": subscription.corridor,
                    "reason": "below-threshold",
                    "max_risk": max_risk,
                }
            )
            continue

        severe.append(subscription.corridor)
        if (
            not force
            and subscription.last_sent_at is not None
            and (now_dt - subscription.last_sent_at).total_seconds() < config.ALERT_COOLDOWN_S
        ):
            skipped.append(
                {
                    "subscription_id": subscription.id,
                    "corridor": subscription.corridor,
                    "reason": "cooldown",
                    "max_risk": max_risk,
                }
            )
            continue

        text = whatsapp_alert.build_whatsapp_text(context)
        result = await _dispatch(session, subscription, text, context, now_dt)
        dispatched.append(
            {
                "subscription_id": subscription.id,
                "corridor": subscription.corridor,
                "max_risk": max_risk,
                **result,
            }
        )

    return {
        "evaluated": len(subscriptions),
        "severe": sorted(set(severe)),
        "dispatched": dispatched,
        "skipped": skipped,
    }


async def background_evaluate() -> None:
    """Background entry point used after a corroborated report lands."""
    try:
        with database.session_scope() as session:
            summary = await evaluate(session)
        _log.info(
            "alert sweep: %s evaluated, %s dispatched",
            summary["evaluated"],
            len(summary["dispatched"]),
        )
    except Exception:  # noqa: BLE001 - background jobs must never crash the app
        _log.exception("alert sweep failed")
