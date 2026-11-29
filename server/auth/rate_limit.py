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

A key never gets a fresh budget while attempts it made are still in their
window: a counter made once there is room again (a key's own, or an
overflow key's) starts with the live attempts of the counter it would have
counted under instead. So `overflow` must follow from `key` alone, as the
client's network follows from its address: a key that could name another
would step around its count.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable


class _Counter(deque[float]):
    """A counter's attempts in the window, the oldest first, and `carried`
    more its key made under the counter it counted in before this one was
    made, all taken as made at `carried_at`, the last of them. They leave
    the window together, one window after it, which errs toward limiting
    and keeps two numbers, not a copy of up to `max_attempts` times."""

    __slots__ = ("carried", "carried_at")

    def __init__(self, carried: int = 0, carried_at: float = 0.0) -> None:
        super().__init__()
        self.carried = carried
        self.carried_at = carried_at


_Table = OrderedDict[str, _Counter]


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
        self._attempts: _Table = OrderedDict()
        self._overflow: _Table = OrderedDict()
        self._shared = _Counter()

    def _where(
        self, key: str, overflow: str | None, cutoff: float
    ) -> tuple[_Table | None, str, _Counter | None, _Counter]:
        """Where an attempt on `key` counts: its own counter, a new one while
        there is room, else its overflow key's (the same), else the shared
        one. The table and name it is under (None for the shared one); the
        counter, or None for a new one not made yet; and the counter that
        decides, the counter itself or, for a new one, the counter whose
        live attempts it would carry over: the next existing one down."""
        tiers: list[tuple[_Table, str, int | None]] = [
            (self._attempts, key, self._max_keys)
        ]
        if overflow is not None:
            tiers.append((self._overflow, overflow, self._max_overflow_keys))
        for table, _name, _cap in tiers:
            _drop_expired(table, cutoff)
        for index, (table, name, cap) in enumerate(tiers):
            counter = table.get(name)
            if counter is not None:
                return table, name, counter, counter
            if cap is None or len(table) < cap:
                below = [t[n] for t, n, _c in tiers[index + 1 :] if n in t]
                return table, name, None, below[0] if below else self._shared
        return None, "", self._shared, self._shared

    def allow(self, key: str, overflow: str | None = None) -> bool:
        cutoff = self._clock() - self._window
        *_rest, decides = self._where(key, overflow, cutoff)
        return _live(decides, cutoff) < self._max_attempts

    def retry_after(self, key: str, overflow: str | None = None) -> int:
        """Whole seconds until `key` may make another attempt, 0 if now."""
        now = self._clock()
        cutoff = now - self._window
        *_rest, decides = self._where(key, overflow, cutoff)
        if _live(decides, cutoff) < self._max_attempts:
            return 0
        # Carried attempts come before the counter's own, so with fewer own
        # ones than the limit it is their leaving that frees the next.
        own = len(decides)
        freed_by = (
            decides[own - self._max_attempts]
            if own >= self._max_attempts
            else decides.carried_at
        )
        return max(1, math.ceil(freed_by + self._window - now))

    def record(self, key: str, overflow: str | None = None) -> None:
        now = self._clock()
        cutoff = now - self._window
        table, name, counter, decides = self._where(key, overflow, cutoff)
        if counter is None:
            assert table is not None
            carried = _live(decides, cutoff)
            counter = table[name] = _Counter(carried, _last(decides) if carried else 0.0)
        if table is not None:
            table.move_to_end(name)
        counter.append(now)

    def reset(self, key: str) -> None:
        self._attempts.pop(key, None)


def _trim(counter: _Counter, cutoff: float) -> None:
    while counter and counter[0] <= cutoff:
        counter.popleft()


def _live(counter: _Counter, cutoff: float) -> int:
    """`counter`'s attempts still in the window, those it carries included."""
    _trim(counter, cutoff)
    return len(counter) + (counter.carried if counter.carried_at > cutoff else 0)


def _last(counter: _Counter) -> float:
    """When `counter`'s last attempt was made, carried ones included."""
    return counter[-1] if counter else counter.carried_at


def _drop_expired(table: _Table, cutoff: float) -> None:
    """Drop the leading counters whose last attempt has left the window, so
    keys that never come back do not pile up; a live one ends the run. A
    counter's own attempts all come after those it carries."""
    while table:
        counter = next(iter(table.values()))
        if counter and counter[-1] > cutoff:
            return
        table.popitem(last=False)
