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
takes `max_keys`, so a flood of new keys cannot grow memory without bound.
It never drops a counter still in its window: that would hand a blocked
client a fresh budget. A counter whose window has passed goes first; while
the limiter is still full of live ones, a new key counts under a coarser
key its caller names (`overflow`, such as the client's network), kept apart
up to `max_overflow_keys`, and past that, or with none named, in one shared
counter, until a counter's window passes and makes room.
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
        max_overflow_keys: int | None = None,
    ) -> None:
        if max_keys is not None and max_keys < 1:
            raise ValueError("max_keys must be at least 1")
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._clock = clock
        self._max_keys = max_keys
        if max_overflow_keys is None and max_keys is not None:
            max_overflow_keys = max(1, max_keys // 10)
        self._max_overflow_keys = max_overflow_keys
        # Each table is in the order of its keys' last attempts, the oldest
        # first, so the counters whose window has passed lead it.
        self._attempts: OrderedDict[str, deque[float]] = OrderedDict()
        self._overflow: OrderedDict[str, deque[float]] = OrderedDict()
        self._shared: deque[float] = deque()

    def _counter(
        self, key: str, overflow: str | None, *, create: bool
    ) -> tuple[OrderedDict[str, deque[float]] | None, str, deque[float] | None]:
        """Where an attempt on `key` counts: its own counter, a new one while
        there is room, else its overflow key's, else the shared one. The
        table and name it is under (None for the shared one), and the
        counter, None for a new key not made yet (`create` makes it)."""
        cutoff = self._clock() - self._window
        tiers = [(self._attempts, key, self._max_keys)]
        if overflow is not None:
            tiers.append((self._overflow, overflow, self._max_overflow_keys))
        for table, name, cap in tiers:
            _drop_expired(table, cutoff)
            counter = table.get(name)
            if counter is None and (cap is None or len(table) < cap):
                if not create:
                    return table, name, None
                counter = table[name] = deque()
            if counter is not None:
                _trim(counter, cutoff)
                return table, name, counter
        _trim(self._shared, cutoff)
        return None, "", self._shared

    def allow(self, key: str, overflow: str | None = None) -> bool:
        _table, _name, counter = self._counter(key, overflow, create=False)
        return counter is None or len(counter) < self._max_attempts

    def retry_after(self, key: str, overflow: str | None = None) -> int:
        """Whole seconds until `key` may make another attempt, 0 if now."""
        _table, _name, counter = self._counter(key, overflow, create=False)
        if counter is None or len(counter) < self._max_attempts:
            return 0
        wait = counter[len(counter) - self._max_attempts] + self._window - self._clock()
        return max(1, math.ceil(wait))

    def record(self, key: str, overflow: str | None = None) -> None:
        table, name, counter = self._counter(key, overflow, create=True)
        assert counter is not None
        if table is not None:
            table.move_to_end(name)
        counter.append(self._clock())

    def reset(self, key: str) -> None:
        self._attempts.pop(key, None)


def _trim(counter: deque[float], cutoff: float) -> None:
    while counter and counter[0] <= cutoff:
        counter.popleft()


def _drop_expired(table: OrderedDict[str, deque[float]], cutoff: float) -> None:
    """Drop the leading counters whose last attempt has left the window, so
    keys that never come back do not pile up; a live one ends the run."""
    while table:
        counter = next(iter(table.values()))
        if counter and counter[-1] > cutoff:
            return
        table.popitem(last=False)
