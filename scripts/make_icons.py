"""Generate the PWA raster icons from the maritime chart palette (no Pillow)."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

PAPER = (244, 241, 234)
INK = (16, 16, 16)
HAZARD = (255, 69, 0)

OUT = Path(__file__).resolve().parents[1] / "frontend" / "icons"


def _canvas(size: int):
    return [[PAPER for _ in range(size)] for _ in range(size)]


def fill(image, x0: int, y0: int, x1: int, y1: int, colour) -> None:
    for y in range(max(0, y0), min(len(image), y1)):
        row = image[y]
        for x in range(max(0, x0), min(len(row), x1)):
            row[x] = colour


def ring(image, x0: int, y0: int, x1: int, y1: int, thickness: int, colour) -> None:
    fill(image, x0, y0, x1, y0 + thickness, colour)
    fill(image, x0, y1 - thickness, x1, y1, colour)
    fill(image, x0, y0, x0 + thickness, y1, colour)
    fill(image, x1 - thickness, y0, x1, y1, colour)


def png_bytes(image):
    size = len(image)
    raw = bytearray()
    for row in image:
        raw.append(0)
        for pixel in row:
            raw.extend(pixel)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def build(size: int, maskable: bool) -> bytes:
    image = _canvas(size)
    margin = int(size * (0.22 if maskable else 0.10))
    fill(image, margin, margin, size - margin, size - margin, INK)
    ring(image, margin, margin, size - margin, size - margin, max(2, size // 64), PAPER)
    inner = margin + max(3, size // 48)
    fill(image, inner, inner, size - inner, size - inner, HAZARD)

    # Two paper waves through the hazard field.
    band = max(2, size // 26)
    for offset, width in ((0.36, 0.42), (0.52, 0.30)):
        top = int(size * offset)
        left = int(size * (0.5 - width / 2))
        right = int(size * (0.5 + width / 2))
        fill(image, left, top, right, top + band, PAPER)
    return png_bytes(image)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size, name in ((192, "icon-192.png"), (512, "icon-512.png")):
        (OUT / name).write_bytes(build(size, maskable=False))
    (OUT / "icon-maskable-512.png").write_bytes(build(512, maskable=True))
    for path in sorted(OUT.iterdir()):
        print(f"{path.name}: {path.stat().st_size} bytes")


if __name__ == "__main__":
    main()
