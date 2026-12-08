"""A value a worker reads from the database at most every `CACHE_SECONDS`,
kept on `app.state`: a change made in the portal or by hand reaches each
worker within that time, with no restart."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

#: How long a worker serves the value it read before reading it again.
CACHE_SECONDS = 30.0


@dataclass(frozen=True)
class _Read[T]:
    value: T
    at: float


async def cached[T](state: object, name: str, load: Callable[[], Awaitable[T]]) -> T:
    """`state.<name>`'s value, loaded again once `CACHE_SECONDS` have passed."""
    held: _Read[T] | None = getattr(state, name, None)
    now = time.monotonic()
    if held is not None and now - held.at < CACHE_SECONDS:
        return held.value
    value = await load()
    setattr(state, name, _Read(value, now))
    return value
