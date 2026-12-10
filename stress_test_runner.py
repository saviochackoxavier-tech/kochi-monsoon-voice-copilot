#!/usr/bin/env python
"""Run the Playwright monsoon suite five consecutive times.

Each cycle boots a fresh FastAPI instance against a fresh SQLite database,
injects the synthetic surge through the backend and retries the full browser
suite. Exit code 0 only when all five cycles pass with zero console errors.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CYCLES = 5


def run_cycle(cycle: int) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update(
        {
            "KOCHI_SIMULATION": "1",
            "KOCHI_SIM_UPSTREAM_DELAY_S": "0.25",
            "PYTHONUNBUFFERED": "1",
        }
    )
    print(f"\n=== Stress cycle {cycle}/{CYCLES} ===", flush=True)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "tests/e2e", "-q", "-p", "no:cacheprovider", "--tb=short"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
    )


def summarise(output: str) -> str:
    matches = re.findall(r"(\d+) (passed|failed|error)", output)
    if not matches:
        return "no pytest summary line"
    return ", ".join(f"{count} {label}" for count, label in matches[-3:])


def main() -> int:
    failures = 0
    for cycle in range(1, CYCLES + 1):
        result = run_cycle(cycle)
        if result.returncode != 0:
            failures += 1
            print(f"FAILED cycle {cycle}:\n{result.stdout}\n{result.stderr}", flush=True)
            break
        print(f"PASSED cycle {cycle} ({summarise(result.stdout)})", flush=True)

    if failures:
        print("\nstress test aborted: a cycle failed", flush=True)
        return 1

    print(
        f"\nAll {CYCLES} consecutive stress cycles passed: reroutes, hazard vectors, "
        "PDF integrity, WhatsApp text and degraded-latency budgets verified.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
