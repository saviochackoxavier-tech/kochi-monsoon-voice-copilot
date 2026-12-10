"""Bucket-brigade mesh relay: signed 512-byte flood deltas.

Devices in a cellular dead zone exchange these packets directly and hand them to
``/api/v1/mesh/sync`` once a link returns.  The format is fixed-width so a
packet is exactly 60 bytes (well under the 512-byte budget), and merge is
deterministic: newer ``issued_at`` wins, ties go to the deeper water (safety
first), and a tie on both is broken by the packet id.  Any peer ordering of the
same packets therefore converges on the same flood state.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import threading
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config
from app.core import graph
from app.models import MeshPacket

MAGIC = b"KMB1"
VERSION = 1
KIND_FLOOD = 1
NODE_FIELD_BYTES = 24
SIGNATURE_BYTES = 16
MAX_DEPTH_MM = 900

#: magic, version, kind, issued_at, ttl_s, depth_mm, node[24], nonce
BODY = struct.Struct(">4sBBIIH24sI")
PACKET_BYTES = BODY.size + SIGNATURE_BYTES


class MeshPacketError(ValueError):
    """A packet that must never influence routing."""


_STATE: Dict[str, int] = {}
_LOCK = threading.Lock()


def peer_key(secret: Optional[str] = None) -> str:
    """Pre-shared key devices cache while online and sign deltas with offline."""
    base = (secret if secret is not None else config.MESH_SECRET).encode("utf-8")
    return hmac.new(base, b"kochi-mesh-peer-v1", hashlib.sha256).hexdigest()[:32]


def _signature(body: bytes, secret: Optional[str]) -> bytes:
    key = peer_key(secret).encode("ascii")
    return hmac.new(key, body, hashlib.sha256).digest()[:SIGNATURE_BYTES]


def packet_id(packet: bytes) -> str:
    return hashlib.sha256(packet[:-SIGNATURE_BYTES]).hexdigest()[:16]


def encode(
    node: str,
    depth_mm: int,
    *,
    issued_at: Optional[int] = None,
    ttl_s: Optional[int] = None,
    nonce: Optional[int] = None,
    secret: Optional[str] = None,
) -> bytes:
    try:
        canonical = graph.resolve_node(node).name
    except graph.UnknownNodeError as exc:
        raise MeshPacketError(f"unknown-node: {node!r}") from exc
    name = canonical.encode("utf-8")
    if len(name) > NODE_FIELD_BYTES:
        raise MeshPacketError("node name does not fit the packet")
    stamp = int(time.time() if issued_at is None else issued_at)
    ttl = int(config.MESH_TTL_S if ttl_s is None else ttl_s)
    if not 30 <= ttl <= 86400:
        raise MeshPacketError("ttl out of range")
    depth = max(0, min(MAX_DEPTH_MM, int(depth_mm)))
    body = BODY.pack(
        MAGIC,
        VERSION,
        KIND_FLOOD,
        stamp,
        ttl,
        depth,
        name.ljust(NODE_FIELD_BYTES, b"\x00"),
        int(secrets.randbits(32) if nonce is None else nonce),
    )
    packet = body + _signature(body, secret)
    if len(packet) > config.MESH_MAX_PACKET_BYTES:
        raise MeshPacketError("oversized")
    return packet


def decode(
    packet: bytes, *, secret: Optional[str] = None, now: Optional[int] = None
) -> Dict[str, Any]:
    if not isinstance(packet, (bytes, bytearray)):
        raise MeshPacketError("malformed")
    raw = bytes(packet)
    if len(raw) > config.MESH_MAX_PACKET_BYTES:
        raise MeshPacketError("oversized")
    if len(raw) != PACKET_BYTES:
        raise MeshPacketError("malformed")
    body, signature = raw[:-SIGNATURE_BYTES], raw[-SIGNATURE_BYTES:]
    magic, version, kind, issued_at, ttl_s, depth_mm, node_field, nonce = BODY.unpack(body)
    if magic != MAGIC or version != VERSION:
        raise MeshPacketError("unknown-version")
    if kind != KIND_FLOOD:
        raise MeshPacketError("unknown-kind")
    if not hmac.compare_digest(signature, _signature(body, secret)):
        raise MeshPacketError("bad-signature")
    try:
        name = node_field.rstrip(b"\x00").decode("utf-8")
        node = graph.resolve_node(name).name
    except (UnicodeDecodeError, graph.UnknownNodeError) as exc:
        raise MeshPacketError("unknown-node") from exc
    stamp = int(time.time() if now is None else now)
    expires_at = int(issued_at) + int(ttl_s)
    if stamp > expires_at:
        raise MeshPacketError("expired")
    if int(issued_at) > stamp + 600:
        raise MeshPacketError("future-dated")
    return {
        "id": packet_id(raw),
        "node": node,
        "depth_mm": int(depth_mm),
        "issued_at": int(issued_at),
        "ttl_s": int(ttl_s),
        "nonce": int(nonce),
        "expires_at": expires_at,
        "bytes": len(raw),
    }


def _prune(session: Session, stamp: int) -> None:
    session.execute(delete(MeshPacket).where(MeshPacket.issued_at + MeshPacket.ttl_s < stamp))
    session.commit()


def _recompute(session: Session, stamp: int) -> Tuple[Dict[str, int], int]:
    best: Dict[str, Tuple[Tuple[int, int, str], MeshPacket]] = {}
    counts: Dict[str, int] = {}
    for row in session.execute(select(MeshPacket)).scalars():
        if int(row.issued_at) + int(row.ttl_s) < stamp:
            continue
        counts[row.node] = counts.get(row.node, 0) + 1
        rank = (int(row.issued_at), int(row.depth_mm), str(row.id))
        current = best.get(row.node)
        if current is None or rank > current[0]:
            best[row.node] = (rank, row)
    state = {node: int(row.depth_mm) for node, (_rank, row) in best.items()}
    with _LOCK:
        _STATE.clear()
        _STATE.update(state)
    conflicts = sum(1 for count in counts.values() if count > 1)
    return state, conflicts


def merge(
    session: Session,
    packets: Iterable[bytes],
    *,
    now: Optional[int] = None,
    secret: Optional[str] = None,
) -> Dict[str, Any]:
    stamp = int(time.time() if now is None else now)
    accepted = duplicates = total_bytes = 0
    total = 0
    seen = set()
    rejected: List[Dict[str, str]] = []
    for raw in packets:
        total += 1
        try:
            row = decode(raw, secret=secret, now=stamp)
        except MeshPacketError as exc:
            rejected.append({"reason": str(exc)})
            continue
        total_bytes += row["bytes"]
        if row["id"] in seen or session.get(MeshPacket, row["id"]) is not None:
            duplicates += 1
            continue
        seen.add(row["id"])
        session.add(
            MeshPacket(
                id=row["id"],
                node=row["node"],
                depth_mm=row["depth_mm"],
                issued_at=row["issued_at"],
                ttl_s=row["ttl_s"],
                nonce=row["nonce"],
                source="peer",
            )
        )
        accepted += 1
    session.commit()
    _prune(session, stamp)
    state, conflicts = _recompute(session, stamp)
    return {
        "packets": total,
        "bytes": total_bytes,
        "accepted": accepted,
        "duplicates": duplicates,
        "rejected": rejected,
        "conflicts": conflicts,
        "nodes": state,
        "state_at": stamp,
    }


def apply_local(
    session: Session,
    node: str,
    depth_mm: int,
    *,
    source: str = "local",
    ttl_s: Optional[int] = None,
    now: Optional[int] = None,
) -> Dict[str, Any]:
    packet = encode(node, depth_mm, ttl_s=ttl_s, issued_at=now)
    report = merge(session, [packet], now=now)
    row = session.get(MeshPacket, packet_id(packet))
    if row is not None:
        row.source = source
        session.commit()
    return {"packet": base64.b64encode(packet).decode("ascii"), "report": report}


def flood_mm() -> Dict[str, int]:
    """Current mesh flood depth per charted node (empty until a delta lands)."""
    with _LOCK:
        return dict(_STATE)


def export_packets(session: Session, *, now: Optional[int] = None) -> List[str]:
    """Canonical packets for the current state, so a fresh peer can catch up."""
    stamp = int(time.time() if now is None else now)
    best: Dict[str, Tuple[Tuple[int, int, str], MeshPacket]] = {}
    for row in session.execute(select(MeshPacket)).scalars():
        if int(row.issued_at) + int(row.ttl_s) < stamp:
            continue
        rank = (int(row.issued_at), int(row.depth_mm), str(row.id))
        current = best.get(row.node)
        if current is None or rank > current[0]:
            best[row.node] = (rank, row)
    exported = []
    for _rank, row in best.values():
        packet = encode(
            row.node,
            row.depth_mm,
            issued_at=row.issued_at,
            ttl_s=row.ttl_s,
            nonce=row.nonce,
        )
        exported.append(base64.b64encode(packet).decode("ascii"))
    return exported


def state_payload(session: Optional[Session] = None, *, now: Optional[int] = None) -> Dict[str, Any]:
    stamp = int(time.time() if now is None else now)
    if session is not None:
        state, conflicts = _recompute(session, stamp)
    else:
        state, conflicts = flood_mm(), 0
    return {
        "nodes": state,
        "conflicts": conflicts,
        "packet_bytes": PACKET_BYTES,
        "max_packet_bytes": config.MESH_MAX_PACKET_BYTES,
        "ttl_s": config.MESH_TTL_S,
        "state_at": stamp,
    }


def reset(session: Optional[Session] = None) -> None:
    with _LOCK:
        _STATE.clear()
    if session is not None:
        session.execute(delete(MeshPacket))
        session.commit()
