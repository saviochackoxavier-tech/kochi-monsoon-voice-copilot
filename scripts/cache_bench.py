#!/usr/bin/env python
"""Measure warm-cache response latency under concurrent load.

    python scripts/cache_bench.py --url http://127.0.0.1:8010 \
        --requests 200 --concurrency 5 --processes 4

Each process owns its own event loop and connection pool, so the load
generator itself does not become the bottleneck on a small machine.
"""

from __future__ import annotations

import argparse
import asyncio
import multiprocessing as mp
import statistics
import time
from typing import List, Tuple


async def _load(url: str, path: str, count: int, concurrency: int) -> List[float]:
    import httpx

    limits = httpx.Limits(
        max_connections=concurrency, max_keepalive_connections=concurrency
    )
    latencies: List[float] = []
    async with httpx.AsyncClient(base_url=url, timeout=10.0, limits=limits) as client:
        for _ in range(2):
            (await client.get(path)).raise_for_status()

        semaphore = asyncio.Semaphore(concurrency)

        async def one() -> None:
            async with semaphore:
                started = time.perf_counter()
                response = await client.get(path)
                latencies.append((time.perf_counter() - started) * 1000)
                response.raise_for_status()

        await asyncio.gather(*[one() for _ in range(count)])
    return latencies


def _worker(url: str, path: str, count: int, concurrency: int, queue) -> None:
    try:
        queue.put(_load_sync(url, path, count, concurrency))
    except Exception as exc:  # noqa: BLE001 - report back to the parent
        queue.put(f"worker failed: {exc}")


def _load_sync(url: str, path: str, count: int, concurrency: int) -> List[float]:
    return asyncio.run(_load(url, path, count, concurrency))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8010")
    parser.add_argument("--path", default="/api/v1/tide/live")
    parser.add_argument("--requests", type=int, default=200, help="total requests")
    parser.add_argument("--concurrency", type=int, default=5, help="in flight per process")
    parser.add_argument("--processes", type=int, default=1)
    parser.add_argument("--budget-ms", type=float, default=1000.0)
    args = parser.parse_args()

    started = time.perf_counter()
    if args.processes <= 1:
        latencies = _load_sync(args.url, args.path, args.requests, args.concurrency)
    else:
        per_process = max(1, args.requests // args.processes)
        context = mp.get_context("spawn")
        queue = context.Queue()
        procs: List[Tuple[mp.Process, int]] = []
        for _ in range(args.processes):
            proc = context.Process(
                target=_worker,
                args=(args.url, args.path, per_process, args.concurrency, queue),
            )
            proc.start()
            procs.append((proc, per_process))
        latencies = []
        for proc, expected in procs:
            result = queue.get(timeout=120)
            proc.join(timeout=30)
            if isinstance(result, str):
                print(result)
                return 1
            latencies.extend(result)
    wall = time.perf_counter() - started

    latencies.sort()
    p95 = latencies[int(len(latencies) * 0.95) - 1]
    print(
        f"{len(latencies)} requests, {args.processes}x{args.concurrency} in flight: "
        f"p50 {statistics.median(latencies):.1f} ms, p95 {p95:.1f} ms, "
        f"max {latencies[-1]:.1f} ms, {len(latencies) / wall:.0f} req/s"
    )
    if p95 > args.budget_ms:
        print(f"FAIL: p95 {p95:.1f} ms exceeds {args.budget_ms:.0f} ms budget")
        return 1
    print(f"PASS: p95 within {args.budget_ms:.0f} ms budget")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
