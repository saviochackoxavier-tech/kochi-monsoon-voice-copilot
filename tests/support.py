"""Shared test payload helpers (not collected as tests)."""

from __future__ import annotations

import base64
import struct
import zlib

EXTREME = {
    "water_level_m": 1.4,
    "predicted_level_m": 1.55,
    "rainfall_24h_mm": 288.5,
    "intensity_mm_per_hr": 120.0,
}

MG_ROAD = (9.9723, 76.2859)
ADMIN = {"x-kochi-admin-token": "test-admin-token"}


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def png_bytes(tag: str = "a") -> bytes:
    """A small valid PNG whose pixels change with ``tag``.

    Different tags produce different images, so the browser's canvas re-encode
    yields genuinely distinct photo hashes.
    """
    seed = sum(ord(char) for char in tag) or 1
    width = 1 + (seed % 5)
    height = 1 + (seed % 3)
    colour = bytes(((seed * 37) % 256, (seed * 59) % 256, (seed * 83) % 256))
    raw = b"".join(b"\x00" + colour * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def png_data_url(tag: str = "a") -> str:
    return "data:image/png;base64," + base64.b64encode(png_bytes(tag)).decode()
