"""Bucket-brigade mesh packet invariants and deterministic convergence."""

from __future__ import annotations

import base64
import time
from itertools import permutations

import pytest

from app import config, database
from app.services import mesh_service


@pytest.fixture()
def session(db):
    with database.session_scope() as db_session:
        yield db_session


def _b64(packet: bytes) -> str:
    return base64.b64encode(packet).decode("ascii")


def test_packet_fits_the_512_byte_budget_and_round_trips() -> None:
    packet = mesh_service.encode("South Railway Station", 260, issued_at=10_000, ttl_s=600)
    assert len(packet) == 60
    assert len(packet) <= config.MESH_MAX_PACKET_BYTES
    row = mesh_service.decode(packet, now=10_000)
    assert row["node"] == "South Railway Station"
    assert row["depth_mm"] == 260
    assert row["expires_at"] == 10_600
    assert row["id"] == mesh_service.packet_id(packet)


def test_tampered_packet_is_rejected() -> None:
    packet = bytearray(mesh_service.encode("MG Road", 120, issued_at=10_000, ttl_s=600))
    packet[10] ^= 0xFF
    with pytest.raises(mesh_service.MeshPacketError, match="bad-signature"):
        mesh_service.decode(bytes(packet), now=10_000)


def test_foreign_secret_is_rejected() -> None:
    packet = mesh_service.encode("MG Road", 120, issued_at=10_000, ttl_s=600, secret="other")
    with pytest.raises(mesh_service.MeshPacketError, match="bad-signature"):
        mesh_service.decode(packet, now=10_000)


def test_expired_oversized_and_malformed_packets_are_rejected() -> None:
    packet = mesh_service.encode("MG Road", 120, issued_at=10_000, ttl_s=600)
    with pytest.raises(mesh_service.MeshPacketError, match="expired"):
        mesh_service.decode(packet, now=10_601)
    with pytest.raises(mesh_service.MeshPacketError, match="oversized"):
        mesh_service.decode(b"x" * (config.MESH_MAX_PACKET_BYTES + 1), now=10_000)
    with pytest.raises(mesh_service.MeshPacketError, match="malformed"):
        mesh_service.decode(packet[:-3], now=10_000)


def test_unknown_node_cannot_be_encrypted_into_a_delta() -> None:
    with pytest.raises(mesh_service.MeshPacketError, match="unknown-node"):
        mesh_service.encode("Atlantis", 10)


def test_duplicate_deltas_are_idempotent_across_reconnections(session) -> None:
    packet = mesh_service.encode("MG Road", 260, issued_at=10_000, ttl_s=900)
    first = mesh_service.merge(session, [packet, packet], now=10_000)
    assert first["accepted"] == 1
    assert first["duplicates"] == 1
    assert first["nodes"] == {"MG Road": 260}

    reconnected = mesh_service.merge(session, [packet], now=10_100)
    assert reconnected["accepted"] == 0
    assert reconnected["duplicates"] == 1
    assert reconnected["nodes"] == {"MG Road": 260}
    assert mesh_service.flood_mm() == {"MG Road": 260}


def test_conflict_resolution_converges_for_every_arrival_order(session) -> None:
    older = mesh_service.encode("MG Road", 400, issued_at=10_000, ttl_s=9_000)
    newer = mesh_service.encode("MG Road", 150, issued_at=10_500, ttl_s=9_000)
    states = set()
    for order in permutations([older, newer]):
        mesh_service.reset(session)
        report = mesh_service.merge(session, list(order), now=11_000)
        assert report["conflicts"] == 1
        states.add(tuple(report["nodes"].items()))
    assert states == {(("MG Road", 150),)}


def test_same_timestamp_ties_resolve_to_the_deeper_water(session) -> None:
    shallow = mesh_service.encode("MG Road", 210, issued_at=10_000, ttl_s=9_000, nonce=1)
    deep = mesh_service.encode("MG Road", 320, issued_at=10_000, ttl_s=9_000, nonce=2)
    for order in permutations([shallow, deep]):
        mesh_service.reset(session)
        report = mesh_service.merge(session, list(order), now=10_500)
        assert report["nodes"] == {"MG Road": 320}


def test_sync_endpoint_is_idempotent_and_reports_rejections(client) -> None:
    stamp = int(time.time())
    packet = mesh_service.encode("MG Road", 260, issued_at=stamp, ttl_s=600)
    body = {"packets": [_b64(packet)]}

    first = client.post("/api/v1/mesh/sync", json=body).json()
    assert first["report"]["accepted"] == 1
    assert first["state"]["nodes"]["MG Road"] == 260

    second = client.post("/api/v1/mesh/sync", json=body).json()
    assert second["report"]["accepted"] == 0
    assert second["report"]["duplicates"] == 1

    tampered = bytearray(packet)
    tampered[12] ^= 0x0F
    third = client.post(
        "/api/v1/mesh/sync", json={"packets": [_b64(bytes(tampered)), "not-base64!!"]}
    )
    assert third.status_code == 400

    rejected = client.post("/api/v1/mesh/sync", json={"packets": [_b64(bytes(tampered))]}).json()
    assert rejected["report"]["accepted"] == 0
    assert rejected["report"]["rejected"][0]["reason"] == "bad-signature"


def test_synced_flood_delta_prunes_clearance_and_offline_snapshot(client) -> None:
    stamp = int(time.time())
    packet = mesh_service.encode("MG Road", 300, issued_at=stamp, ttl_s=600)
    client.post("/api/v1/mesh/sync", json={"packets": [_b64(packet)]})

    matrix = client.get(
        "/api/v1/risk/matrix",
        params={"origin": "Edappally", "destination": "Thevara", "vehicle": "scooter"},
    ).json()
    properties = matrix["properties"]
    assert properties["summary"]["reachable"] is True
    assert "MG Road" not in properties["summary"]["path"]
    depths = {
        feature["properties"]["node"]: feature["properties"]["depth_mm"]
        for feature in matrix["features"]
        if feature["properties"]["kind"] == "node"
    }
    assert depths["MG Road"] >= 300
    assert any(
        "MG Road" in [first, second] for first, second in properties["hydro"]["pruned_edges"]
    )

    snapshot = client.get("/api/v1/chart/snapshot").json()
    assert snapshot["hydro"]["depths_mm"]["MG Road"] >= 300
    assert snapshot["hydro"]["depths_mm"] == depths


def test_exported_packets_reproduce_the_state(client) -> None:
    stamp = int(time.time())
    packet = mesh_service.encode("Thevara", 180, issued_at=stamp, ttl_s=600, nonce=99)
    client.post("/api/v1/mesh/sync", json={"packets": [_b64(packet)]})

    exported = client.get("/api/v1/mesh/packets").json()
    assert exported["count"] == 1
    assert exported["packets"] == [_b64(packet)]
