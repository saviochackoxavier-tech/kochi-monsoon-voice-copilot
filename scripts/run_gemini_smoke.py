"""Smoke the two live Gemini paths: Flash gauge vision and Live voice.

    python scripts/run_gemini_smoke.py

Without GEMINI_API_KEY both checks report "unverified" and exit 2; they never
raise, so this is safe to run before a recorded demo.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.services import gauge_service, gemini_live  # noqa: E402


async def main() -> int:
    print(f"GEMINI_API_KEY : {'set' if config.GEMINI_API_KEY else 'MISSING'}")
    print(f"live model     : {config.GEMINI_LIVE_MODEL}")
    print(f"vision model   : {config.VISION_MODEL}")
    print("")

    vision = await gauge_service.benchmark()
    if vision["graded"]:
        print(
            "VISION  : {graded}/{frames} frames graded · MAE {mae} cm · score {score}/10".format(
                graded=vision["graded"],
                frames=vision["frames"],
                mae=vision["mean_abs_error_cm"],
                score=vision["accuracy_score"],
            )
        )
    else:
        print(f"VISION  : UNVERIFIED · {vision['rows'][0]['status'] if vision['rows'] else 'no dataset'}")

    live = await gemini_live.smoke_test()
    if live["ok"]:
        print(
            f"LIVE    : first answer in {live['rtt_ms']} ms "
            f"(target {live['target_ms']} ms, setup {live['setup_ms']} ms, "
            f"events {live['events']})"
        )
    else:
        print(f"LIVE    : UNAVAILABLE · {live.get('reason')}")

    if not config.GEMINI_API_KEY:
        print("")
        print("Set GEMINI_API_KEY in .env, then run this again.")
        return 2
    return 0 if (vision["graded"] and live["ok"]) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
