"""Thread-safe in-memory sliding-window rate limiter for auth and invitation endpoints.

Single-process limitation:
    State lives in process memory. In multi-worker or multi-instance production
    deployments, enforce shared rate limiting at the reverse proxy/API gateway
    or replace this limiter with a shared backend (e.g. Redis).
"""

from __future__ import annotations

from collections import defaultdict, deque
import math
import threading
import time
from typing import Callable


class SlidingWindowRateLimiter:
    """Bounded per-key sliding-window attempt counter with automatic cooldown expiry."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, dq: deque[float], cutoff: float) -> None:
        while dq and dq[0] <= cutoff:
            dq.popleft()

    def check(self, key: str, *, max_attempts: int, window_seconds: int) -> tuple[bool, int]:
        """Return `(allowed, retry_after_seconds)` without recording a new event."""
        if max_attempts <= 0 or window_seconds <= 0:
            return True, 0
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._buckets.get(key)
            if not dq:
                return True, 0
            self._prune(dq, cutoff)
            if not dq:
                self._buckets.pop(key, None)
                return True, 0
            if len(dq) >= max_attempts:
                retry_after = max(1, math.ceil((dq[0] + window_seconds) - now))
                return False, retry_after
            return True, 0

    def record(self, key: str, *, window_seconds: int) -> None:
        """Record one event for `key` and prune stale entries."""
        if window_seconds <= 0:
            return
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._buckets[key]
            self._prune(dq, cutoff)
            dq.append(now)

    def consume(self, key: str, *, max_attempts: int, window_seconds: int) -> tuple[bool, int]:
        """Atomically check and record an attempt (used for request-count limits)."""
        if max_attempts <= 0 or window_seconds <= 0:
            return True, 0
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._buckets[key]
            self._prune(dq, cutoff)
            if len(dq) >= max_attempts:
                retry_after = max(1, math.ceil((dq[0] + window_seconds) - now))
                return False, retry_after
            dq.append(now)
            return True, 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


_DEFAULT_LIMITER = SlidingWindowRateLimiter()


def get_rate_limiter() -> SlidingWindowRateLimiter:
    return _DEFAULT_LIMITER
