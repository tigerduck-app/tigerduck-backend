"""In-memory sliding-window rate limiter for login attempts.

Per-process only — fine for the current single-instance Docker Compose
deployment. If the backend ever scales to multiple replicas, move the
counters to Postgres or Redis; the call sites in `server/auth/service.py`
only touch this class, so the swap is local.

Why this exists: the login endpoint verifies the
submitted Moodle token by calling Moodle, which makes unthrottled logins
both a credential-validation oracle and a way to get our single server IP
rate-limited by the school.

A limiter keyed by something a client chooses (an address, a pairing id)
takes `max_keys`: past it, the key whose last attempt is oldest is
forgotten, so a flood of new keys cannot grow memory without bound.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable


class SlidingWindowLimiter:
    def __init__(
        self,
        max_attempts: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int | None = None,
    ) -> None:
        if max_keys is not None and max_keys < 1:
            raise ValueError("max_keys must be at least 1")
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._clock = clock
        self._max_keys = max_keys
        # Least recently recorded first, so the key a cap drops is the one
        # idle longest.
        self._attempts: OrderedDict[str, deque[float]] = OrderedDict()
        self._next_sweep = 0.0

    def _prune(self, key: str) -> deque[float]:
        cutoff = self._clock() - self._window
        bucket = self._attempts.get(key)
        if bucket is None:
            bucket = deque()
            self._attempts[key] = bucket
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            # Don't let abandoned keys accumulate forever.
            self._attempts.pop(key, None)
        return bucket

    def allow(self, key: str) -> bool:
        return len(self._prune(key)) < self._max_attempts

    def retry_after(self, key: str) -> int:
        """Whole seconds until `key` may make another attempt, 0 if now."""
        bucket = self._prune(key)
        if len(bucket) < self._max_attempts:
            return 0
        wait = bucket[len(bucket) - self._max_attempts] + self._window - self._clock()
        return max(1, math.ceil(wait))

    def _sweep(self, now: float) -> None:
        """Once a window, drop every key whose last attempt has left it, so
        keys that never come back do not pile up."""
        if now < self._next_sweep:
            return
        self._next_sweep = now + self._window
        cutoff = now - self._window
        for key in [k for k, b in self._attempts.items() if not b or b[-1] <= cutoff]:
            del self._attempts[key]

    def record(self, key: str) -> None:
        now = self._clock()
        self._sweep(now)
        bucket = self._attempts.get(key)
        if bucket is None:
            if self._max_keys is not None:
                while len(self._attempts) >= self._max_keys:
                    self._attempts.popitem(last=False)
            bucket = self._attempts[key] = deque()
        else:
            self._attempts.move_to_end(key)
        bucket.append(now)

    def reset(self, key: str) -> None:
        self._attempts.pop(key, None)
