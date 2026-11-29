"""Unit tests for the sliding-window login rate limiter."""

from __future__ import annotations

from server.auth.rate_limit import SlidingWindowLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_limiter(clock: FakeClock) -> SlidingWindowLimiter:
    return SlidingWindowLimiter(max_attempts=3, window_seconds=60, clock=clock)


def test_allows_up_to_max_attempts() -> None:
    limiter = make_limiter(FakeClock())
    for _ in range(3):
        assert limiter.allow("sid:A") is True
        limiter.record("sid:A")
    assert limiter.allow("sid:A") is False


def test_window_expiry_re_allows() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    for _ in range(3):
        limiter.record("sid:A")
    assert limiter.allow("sid:A") is False
    clock.now += 61
    assert limiter.allow("sid:A") is True


def test_reset_clears_attempts() -> None:
    limiter = make_limiter(FakeClock())
    for _ in range(3):
        limiter.record("sid:A")
    limiter.reset("sid:A")
    assert limiter.allow("sid:A") is True


def test_keys_are_independent() -> None:
    limiter = make_limiter(FakeClock())
    for _ in range(3):
        limiter.record("sid:A")
    assert limiter.allow("sid:A") is False
    assert limiter.allow("ip:1.2.3.4") is True


def test_partial_expiry_only_drops_old_attempts() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    limiter.record("k")
    limiter.record("k")
    clock.now += 30
    limiter.record("k")
    assert limiter.allow("k") is False
    clock.now += 31  # first two attempts now out of window, third remains
    assert limiter.allow("k") is True


def test_a_capped_limiter_forgets_its_least_recently_used_key() -> None:
    """Security review M1: however many keys arrive, a capped limiter keeps
    at most `max_keys`, dropping the one idle longest."""
    limiter = SlidingWindowLimiter(
        max_attempts=3, window_seconds=60, clock=FakeClock(), max_keys=3
    )
    for key in ("a", "b", "c"):
        limiter.record(key)
    limiter.record("a")
    limiter.record("d")
    assert list(limiter._attempts) == ["c", "a", "d"]
    for n in range(1000):
        limiter.record(f"k{n}")
        assert len(limiter._attempts) <= 3
    # A key it kept still counts in full.
    for _ in range(3):
        limiter.record("k999")
    assert limiter.allow("k999") is False


def test_an_uncapped_limiter_keeps_every_live_key() -> None:
    limiter = make_limiter(FakeClock())
    for n in range(1000):
        limiter.record(f"k{n}")
    assert len(limiter._attempts) == 1000


def test_a_key_left_alone_is_dropped_once_its_window_passes() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    limiter.record("ip:1")
    clock.now += 30
    limiter.record("ip:2")
    clock.now += 31
    limiter.record("ip:3")
    assert set(limiter._attempts) == {"ip:2", "ip:3"}
