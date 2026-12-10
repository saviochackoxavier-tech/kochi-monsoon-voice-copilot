"""A bounded in-memory sliding-window rate limiter.

Keys are dropped once their window is empty, and the registry is capped, so a
spray of unique reporter names cannot grow the process without limit.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from typing import Callable, Deque, Deque as DequeType, Dict, Tuple


class SlidingWindowLimiter:
    def __init__(
        self,
        limit: int,
        window_s: float,
        *,
        max_keys: int = 20_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = max(1, int(limit))
        self.window_s = max(1.0, float(window_s))
        self.max_keys = max(16, int(max_keys))
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: "OrderedDict[str, DequeType[float]]" = OrderedDict()

    def check(self, key: str) -> Tuple[bool, float]:
        """Record an attempt. Returns (allowed, retry_after_seconds)."""
        now = self._clock()
        cutoff = now - self.window_s
        with self._lock:
            bucket = self._hits.get(key)
            if bucket is None:
                bucket = deque()
                self._hits[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(0.1, bucket[0] + self.window_s - now)
                return False, retry_after
            bucket.append(now)
            self._evict(cutoff)
            return True, 0.0

    def _evict(self, cutoff: float) -> None:
        if len(self._hits) <= self.max_keys:
            return
        for key in list(self._hits.keys()):
            if len(self._hits) <= self.max_keys:
                return
            bucket = self._hits[key]
            if not bucket or bucket[-1] <= cutoff:
                del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def size(self) -> int:
        with self._lock:
            return len(self._hits)
