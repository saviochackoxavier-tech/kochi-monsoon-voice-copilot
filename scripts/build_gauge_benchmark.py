"""Build the curated staff-gauge benchmark frames and their ground truth labels.

The frames are deterministic renders of a Kochi-style painted staff gauge in
three weather conditions: clear, night and rain-streaked.  They are honest
synthetic stand-ins: they test the OCR pipeline end to end, but they are not
photographs of real Kochi cameras, and ``labels.json`` says so.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmark" / "gauges"
WIDTH, HEIGHT = 480, 680
PLATE_TOP, PLATE_BOTTOM = 90, 620
CM_SPAN = 100  # the painted scale runs 0-100 cm over the plate

FEEDS = [
    ("mullassery-sluice", "MG-04", 24.0),
    ("thevara-canal", "TV-11", 41.0),
    ("vyttila-underpass", "VY-07", 13.0),
]
CONDITIONS = ("clear", "night", "rain")


def _font(size: int) -> ImageFont.FreeTypeFont:
    for name in ("DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _px_for_cm(depth_cm: float) -> float:
    return PLATE_BOTTOM - (depth_cm / CM_SPAN) * (PLATE_BOTTOM - PLATE_TOP)


def _plate(draw: ImageDraw.ImageDraw, feed_id: str) -> None:
    draw.rectangle([148, PLATE_TOP, 332, PLATE_BOTTOM], fill="#E9E4D6", outline="#3A352E", width=3)
    draw.rectangle([160, PLATE_TOP + 8, 320, PLATE_BOTTOM - 8], outline="#8C8474", width=1)
    font = _font(15)
    small = _font(11)
    for cm in range(0, CM_SPAN + 1, 5):
        y = _px_for_cm(cm)
        long_tick = cm % 10 == 0
        draw.line(
            [168 if long_tick else 184, y, 240, y],
            fill="#101010",
            width=2 if long_tick else 1,
        )
        if long_tick:
            draw.text((248, y - 8), str(cm), font=small, fill="#101010")
    draw.text((166, PLATE_TOP + 44), "KOCHI DRAINAGE", font=small, fill="#4B4740")
    draw.text((166, PLATE_TOP + 58), "STAFF GAUGE CM", font=small, fill="#4B4740")
    draw.text((166, PLATE_BOTTOM - 34), feed_id, font=font, fill="#101010")


def _water(draw: ImageDraw.ImageDraw, depth_cm: float) -> None:
    y = _px_for_cm(depth_cm)
    draw.rectangle([0, y, WIDTH, HEIGHT], fill=(58, 74, 78, 235))
    # Meniscus: a bright line at the waterline is what Vision reads.
    draw.line([0, y, WIDTH, y], fill=(196, 214, 210), width=3)
    for offset in range(6, 46, 7):
        draw.line([0, y + offset, WIDTH, y + offset], fill=(74, 94, 98), width=1)
    # Reflection band over the submerged plate, kept light enough to read ticks.
    draw.rectangle([148, y, 332, min(HEIGHT, y + 60)], fill=(70, 88, 92, 60))


def _street(image: Image.Image, rng: random.Random) -> None:
    draw = ImageDraw.Draw(image, "RGBA")
    for i in range(0, HEIGHT, 3):
        shade = 118 + int(26 * math.sin(i / 47.0))
        draw.rectangle([0, i, WIDTH, i + 3], fill=(shade, shade + 4, shade - 4, 255))
    draw.rectangle([0, 0, WIDTH, PLATE_TOP - 12], fill=(86, 92, 88, 255))
    for _ in range(90):
        x = rng.randint(0, WIDTH)
        y = rng.randint(0, HEIGHT)
        draw.point((x, y), fill=(rng.randint(70, 150),) * 3 + (90,))


def _night(image: Image.Image) -> Image.Image:
    image = image.point(lambda value: int(value * 0.42))
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.ellipse([-120, -80, 620, 460], fill=(255, 176, 84, 26))
    image = Image.alpha_composite(image.convert("RGBA"), overlay)
    return image.filter(ImageFilter.GaussianBlur(0.9)).convert("RGB")


def _rain(image: Image.Image, rng: random.Random) -> Image.Image:
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for _ in range(150):
        x = rng.randint(-40, WIDTH)
        y = rng.randint(-40, HEIGHT)
        length = rng.randint(26, 70)
        draw.line([x, y, x + 9, y + length], fill=(226, 233, 232, rng.randint(40, 110)), width=1)
    draw.rectangle([0, 0, WIDTH, HEIGHT], fill=(120, 140, 145, 26))
    return Image.alpha_composite(image.convert("RGBA"), overlay).filter(
        ImageFilter.GaussianBlur(1.4)
    ).convert("RGB")


def render(feed_id: str, plate_id: str, depth_cm: float, condition: str, seed: int) -> Image.Image:
    rng = random.Random(seed)
    image = Image.new("RGB", (WIDTH, HEIGHT), (128, 134, 130))
    _street(image, rng)
    draw = ImageDraw.Draw(image)
    _plate(draw, plate_id)
    _water(draw, depth_cm)
    if condition == "night":
        image = _night(image)
    elif condition == "rain":
        image = _rain(image, rng)
    return image


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    frames = []
    for index, (feed_id, plate_id, depth_cm) in enumerate(FEEDS):
        for offset, condition in enumerate(CONDITIONS):
            name = f"{feed_id}_{condition}.jpg"
            image = render(feed_id, plate_id, depth_cm, condition, seed=1400 + index * 10 + offset)
            image.save(OUT / name, "JPEG", quality=88)
            frames.append(
                {
                    "file": name,
                    "feed_id": feed_id,
                    "water_depth_cm": depth_cm,
                    "condition": condition,
                }
            )
    labels = {
        "dataset": "kochi-staff-gauge-synthetic-v1",
        "units": "cm",
        "synthetic": True,
        "note": (
            "Deterministic renders of a painted staff gauge. Replace or extend with real "
            "camera frames before quoting an accuracy figure for real CCTV."
        ),
        "generated_by": "scripts/build_gauge_benchmark.py",
        "frames": frames,
    }
    (OUT / "labels.json").write_text(json.dumps(labels, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(frames)} frames + labels.json to {OUT}")


if __name__ == "__main__":
    main()
