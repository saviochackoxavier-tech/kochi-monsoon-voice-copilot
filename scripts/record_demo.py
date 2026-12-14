"""Record the [JUDGE DEMO] from the real page and encode it to MP4.

This captures only the browser page (no desktop), so it is safe to run on a
machine someone is using.  Playwright's page recorder is fixed at 25 fps, so
this tool makes a quick preview, not the shipped film.

The shipped film is `docs/demo/kochi-demo-1080p60.mp4`: 1920x1080, 60 fps,
90 seconds.  It was not made with this tool.  It was made by stepping the page
clock forward 1/60 s at a time and capturing one frame per step; the method is
written up in `docs/demo/README.md`.

    python scripts/record_demo.py --out demo/kochi-demo-preview.mp4

Set FFMPEG if ffmpeg is not on PATH.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def ffmpeg_bin() -> str:
    return os.environ.get("FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"


def describe(path: Path) -> str:
    out = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        check=False,
    ).stderr
    keep = [ln.strip() for ln in out.splitlines() if "Duration:" in ln or "Video:" in ln]
    return " | ".join(keep)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8099")
    ap.add_argument("--out", default="demo/kochi-demo-preview.mp4")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--lead-in", type=float, default=1.0, help="seconds trimmed from the head")
    ap.add_argument("--tail", type=float, default=2.0, help="seconds held on the end card")
    args = ap.parse_args()

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="kochi-take-") as raw_dir, sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            viewport={"width": args.width, "height": args.height},
            device_scale_factor=1,
            record_video_dir=raw_dir,
            record_video_size={"width": args.width, "height": args.height},
        )
        page = ctx.new_page()
        page.goto(args.url + "/", wait_until="domcontentloaded")
        page.wait_for_function(
            "() => Boolean(window.KochiDemo && window.KochiTwin)", timeout=60000
        )
        page.wait_for_timeout(2000)
        page.click("#demo-toggle")
        page.wait_for_function("() => window.KochiDemo.state.finished === true", timeout=180000)
        page.wait_for_timeout(int(args.tail * 1000))
        ctx.close()
        browser.close()

        takes = sorted(Path(raw_dir).glob("*.webm"))
        if not takes:
            print("no take recorded")
            return 1
        take = takes[0]

        cmd = [
            ffmpeg_bin(), "-hide_banner", "-loglevel", "error",
            "-ss", str(args.lead_in), "-i", str(take),
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-an", "-y", str(out),
        ]
        subprocess.run(cmd, check=True)

    print(out, f"{out.stat().st_size / 1e6:.1f} MB")
    print(describe(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
