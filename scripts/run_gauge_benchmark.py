"""Print the Gemini Vision staff-gauge accuracy table.

    python scripts/run_gauge_benchmark.py

Reads GEMINI_API_KEY from the environment or ./.env.  Without a key it prints
the frame list and states that the accuracy is unverified; it never invents a
score.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.services import gauge_service  # noqa: E402


async def main() -> int:
    report = await gauge_service.benchmark()
    print(f"model       : {report['model']}")
    print(f"dataset     : {report['dataset']}")
    print(f"synthetic   : {report['dataset_synthetic']} (renders, not real camera frames)")
    print(f"vision key  : {'configured' if report['vision_configured'] else 'MISSING'}")
    print("")
    header = f"{'frame':38} {'cond':6} {'truth':>7} {'read':>7} {'err cm':>7}  status"
    print(header)
    print("-" * len(header))
    for row in report["rows"]:
        read = "--" if row["read_cm"] is None else f"{row['read_cm']:.1f}"
        error = "--" if row["error_cm"] is None else f"{row['error_cm']:.2f}"
        print(
            f"{row['file'][:38]:38} {row['condition']:6} "
            f"{row['expected_cm']:7.1f} {read:>7} {error:>7}  {row['status']}"
        )
    print("")
    if report["graded"]:
        print(f"graded      : {report['graded']}/{report['frames']}")
        print(f"mean abs err: {report['mean_abs_error_cm']} cm (target < {report['target_cm']} cm)")
        print(f"worst frame : {report['max_abs_error_cm']} cm")
        print(f"within tgt  : {report['within_target']}/{report['graded']}")
        print(f"score 1-10  : {report['accuracy_score']}")
        print(f"VERIFIED    : {report['verified']}")
        return 0 if report["within_target_flag"] else 1
    print("UNVERIFIED  : no frame was graded by Gemini Vision")
    if not report["vision_configured"]:
        print("              set GEMINI_API_KEY in .env, then run this again")
    return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
