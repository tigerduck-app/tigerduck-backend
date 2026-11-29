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


def hit(limiter: SlidingWindowLimiter, key: str, overflow: str | None = None) -> bool:
    """What `check_limit` does: an attempt, counted only when allowed."""
    if not limiter.allow(key, overflow):
        return False
    limiter.record(key, overflow)
    return True


def test_a_flood_of_new_keys_resets_no_live_limit() -> None:
    """Codex review P2: an address blocked after 30 attempts was allowed
    again once 10,000 other keys arrived, its own or another's. A capped
    limiter never drops a counter still in its window."""
    clock = FakeClock()
    limiter = SlidingWindowLimiter(
        max_attempts=30, window_seconds=60, clock=clock, max_keys=10_000
    )
    for key in ("victim", "attacker"):
        for _ in range(30):
            assert hit(limiter, key)
        assert hit(limiter, key) is False
    for n in range(10_000):
        hit(limiter, f"flood:{n}", "flood-network")
    assert limiter.allow("victim") is False
    assert limiter.allow("attacker") is False
    assert limiter.retry_after("victim") == 60
    assert len(limiter._attempts) == 10_000
    assert len(limiter._overflow) <= 1_000


def test_a_full_limiter_counts_a_new_key_under_its_overflow_key_until_room_frees() -> None:
    clock = FakeClock()
    limiter = SlidingWindowLimiter(
        max_attempts=2, window_seconds=60, clock=clock, max_keys=2, max_overflow_keys=1
    )
    assert hit(limiter, "a") and hit(limiter, "b")
    # Full of live counters: a new key counts under its overflow key...
    assert hit(limiter, "c", "net1") and hit(limiter, "d", "net1")
    assert hit(limiter, "e", "net1") is False
    assert limiter.retry_after("e", "net1") == 60
    # ...and with those full too, or none named, in one shared counter.
    assert hit(limiter, "f", "net2") and hit(limiter, "g")
    assert hit(limiter, "h", "net3") is False
    assert list(limiter._attempts) == ["a", "b"]
    assert list(limiter._overflow) == ["net1"]
    # A counter whose window has passed makes room, and only such a one.
    clock.now += 30
    assert hit(limiter, "a")
    clock.now += 31
    assert hit(limiter, "c", "net1")
    assert list(limiter._attempts) == ["a", "c"]
    # "a" is still live, so the next new key counts under net1, whose own
    # window has passed.
    assert hit(limiter, "i", "net1")
    assert list(limiter._attempts) == ["a", "c"]
    assert list(limiter._overflow) == ["net1"]
    assert limiter.allow("a") is True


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
