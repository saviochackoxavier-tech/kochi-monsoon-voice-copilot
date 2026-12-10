"""Corridor subscriptions, SEVERE threshold dispatch and delivery ledger."""

from __future__ import annotations

import http.server
import json
import threading
import time

import pytest

from app import config
from app.models import AlertSubscription
from app.services import alerts
from tests.support import ADMIN, EXTREME, MG_ROAD, png_data_url


class _Receiver:
    def __init__(self) -> None:
        self.bodies = []
        self.headers = []
        receiver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - stdlib name
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                receiver.bodies.append(json.loads(raw or b"{}"))
                receiver.headers.append(dict(self.headers))
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                return None

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/alerts"

    def start(self) -> "_Receiver":
        self.thread.start()
        return self


@pytest.fixture()
def receiver():
    box = _Receiver().start()
    yield box
    box.server.shutdown()
    box.server.server_close()


def subscribe(client, target, *, origin="Edappally", destination="Thevara", channel="webhook"):
    return client.post(
        "/api/v1/alerts/subscriptions",
        json={
            "origin": origin,
            "destination": destination,
            "channel": channel,
            "target": target,
        },
        headers=ADMIN,
    )


def test_subscription_requires_admin_and_validates_targets(client, receiver):
    assert client.post(
        "/api/v1/alerts/subscriptions",
        json={"origin": "Edappally", "destination": "Thevara", "target": receiver.url},
    ).status_code == 401

    bad_phone = subscribe(client, "not-a-number", channel="whatsapp")
    assert bad_phone.status_code == 422

    unknown = subscribe(client, receiver.url, origin="Atlantis")
    assert unknown.status_code == 400

    created = subscribe(client, receiver.url)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["corridor"] == "Edappally\u2013Thevara"
    assert body["target"].startswith("****")
    assert receiver.url not in json.dumps(body)


def test_subscription_is_idempotent(client, receiver):
    first = subscribe(client, receiver.url)
    second = subscribe(client, receiver.url)
    assert first.json()["id"] == second.json()["id"]


def test_severe_corridor_dispatches_clean_whatsapp_brief(client, receiver):
    assert subscribe(client, receiver.url).status_code == 201
    client.post("/api/v1/sim/scenario", json=EXTREME)

    started = time.perf_counter()
    response = client.post("/api/v1/alerts/evaluate", headers=ADMIN)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["evaluated"] == 1
    assert body["severe"] == ["Edappally\u2013Thevara"]
    assert len(body["dispatched"]) == 1
    delivery = body["dispatched"][0]
    assert delivery["status"] == "sent"
    assert delivery["http_status"] == 202
    assert delivery["latency_ms"] < 3000
    assert elapsed_ms < 3000, f"dispatch took {elapsed_ms:.0f} ms"
    print(
        f"alert dispatch: transport {delivery['latency_ms']:.0f} ms, "
        f"threshold-to-200 {elapsed_ms:.0f} ms"
    )

    assert receiver.bodies, "the webhook receiver saw no alert"
    payload = receiver.bodies[0]
    assert payload["level"] == "SEVERE"
    assert payload["corridor"] == "Edappally\u2013Thevara"
    assert payload["brief_no"].startswith("KCH-")
    text = payload["text"]
    assert "SEVERE" in text.upper()
    assert "EDAPPALLY TO THEVARA" in text.upper()
    assert "0484 242 0000" in text
    for char in "*_~`":
        assert char not in text

    ledger = client.get("/api/v1/alerts/deliveries", headers=ADMIN).json()
    assert ledger["count"] == 1
    assert ledger["deliveries"][0]["status"] == "sent"


def test_alert_cooldown_suppresses_repeat_dispatch(client, receiver):
    assert subscribe(client, receiver.url).status_code == 201
    client.post("/api/v1/sim/scenario", json=EXTREME)
    assert len(client.post("/api/v1/alerts/evaluate", headers=ADMIN).json()["dispatched"]) == 1

    second = client.post("/api/v1/alerts/evaluate", headers=ADMIN).json()
    assert second["dispatched"] == []
    assert [item["reason"] for item in second["skipped"]] == ["cooldown"]
    assert len(receiver.bodies) == 1

    forced = client.post(
        "/api/v1/alerts/evaluate", params={"force": "true"}, headers=ADMIN
    ).json()
    assert len(forced["dispatched"]) == 1
    assert len(receiver.bodies) == 2


def test_calm_corridor_does_not_alert(client, receiver):
    assert subscribe(client, receiver.url).status_code == 201
    body = client.post(
        "/api/v1/alerts/evaluate", params={"force": "true"}, headers=ADMIN
    ).json()
    assert body["dispatched"] == []
    assert body["severe"] == []
    assert [item["reason"] for item in body["skipped"]] == ["below-threshold"]
    assert receiver.bodies == []


def test_corroborated_report_triggers_background_alert(client, receiver):
    assert subscribe(client, receiver.url).status_code == 201
    client.post("/api/v1/sim/scenario", json=EXTREME)

    for index, reporter in enumerate(("citizen_one", "citizen_two")):
        started = time.perf_counter()
        response = client.post(
            "/api/v1/hazards/reports",
            json={
                "lat": MG_ROAD[0],
                "lon": MG_ROAD[1],
                "depth_class": "waist",
                "reporter": reporter,
                "photo": png_data_url(f"alert-{index}"),
            },
        )
        assert response.status_code == 201, response.text
        report_ms = (time.perf_counter() - started) * 1000
    print(f"corroborated report POST (with background alert sweep): {report_ms:.0f} ms")

    ledger = client.get("/api/v1/alerts/deliveries", headers=ADMIN).json()
    assert ledger["count"] >= 1
    assert ledger["deliveries"][0]["status"] == "sent"
    assert receiver.bodies, "corroboration did not reach the alert transport"
    assert "SEVERE" in receiver.bodies[0]["text"].upper()


def test_alert_transport_builds_twilio_and_telegram_requests(monkeypatch):
    monkeypatch.setattr(config, "TWILIO_ACCOUNT_SID", "AC123")
    monkeypatch.setattr(config, "TWILIO_AUTH_TOKEN", "token")
    monkeypatch.setattr(config, "TWILIO_WHATSAPP_FROM", "+919000000000")
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123456:ABC")

    whatsapp = AlertSubscription(
        corridor="Edappally\u2013Thevara",
        origin="Edappally",
        destination="Thevara",
        channel="whatsapp",
        target="+919876543210",
    )
    url, kwargs, label = alerts._build_request(  # noqa: SLF001 - transport contract
        whatsapp, "BRIEF", {"max_risk": 0.9, "brief_no": "KCH-1", "issued_at": "2026-06-01T00:00:00Z"}
    )
    assert label == "twilio"
    assert url.endswith("/AC123/Messages.json")
    assert kwargs["data"]["To"] == "whatsapp:+919876543210"
    assert "BRIEF" == kwargs["data"]["Body"]

    telegram = AlertSubscription(
        corridor="Kaloor\u2013Kakkanad",
        origin="Kaloor",
        destination="Kakkanad",
        channel="telegram",
        target="123456",
    )
    url, kwargs, label = alerts._build_request(
        telegram, "BRIEF", {"max_risk": 0.9, "brief_no": "KCH-1", "issued_at": "x"}
    )
    assert label == "telegram"
    assert url.endswith("/bot123456:ABC/sendMessage")
    assert kwargs["json"]["chat_id"] == "123456"


def test_alert_purge_is_admin_only(client):
    assert client.delete("/api/v1/alerts/subscriptions").status_code == 401
    assert (
        client.delete("/api/v1/alerts/subscriptions", headers=ADMIN).status_code == 200
    )
