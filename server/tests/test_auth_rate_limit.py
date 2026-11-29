"""Unit tests for the sliding-window login rate limiter."""

from __future__ import annotations

import random

import pytest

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


def test_a_key_blocked_under_its_overflow_key_stays_blocked_when_room_frees() -> None:
    """Codex review P2 (round 2): once an unrelated counter's window passed,
    a key blocked under its overflow key got a fresh counter of its own,
    though its attempts there were still in the window."""
    clock = FakeClock()
    limiter = SlidingWindowLimiter(
        max_attempts=2, window_seconds=60, clock=clock, max_keys=1, max_overflow_keys=1
    )
    assert hit(limiter, "other")
    clock.now += 30
    assert hit(limiter, "k", "net") and hit(limiter, "k", "net")
    assert hit(limiter, "k", "net") is False
    clock.now += 31  # "other" has left the window, the attempts under "net" not
    assert hit(limiter, "k", "net") is False
    assert limiter.retry_after("k", "net") == 29
    assert not limiter._attempts
    clock.now += 29
    assert hit(limiter, "k", "net")
    assert list(limiter._attempts) == ["k"]


def test_a_key_blocked_in_the_shared_counter_stays_blocked_when_its_overflow_key_gets_room() -> None:
    """Codex review P2 (round 2): the same, one tier down."""
    clock = FakeClock()
    limiter = SlidingWindowLimiter(
        max_attempts=2, window_seconds=60, clock=clock, max_keys=1, max_overflow_keys=1
    )
    assert hit(limiter, "other") and hit(limiter, "x", "net0")
    clock.now += 30
    assert hit(limiter, "other")  # live until 1090
    assert hit(limiter, "k", "net") and hit(limiter, "k", "net")  # shared
    assert hit(limiter, "k", "net") is False
    clock.now += 31  # "net0" has left the window: room for "net"
    assert hit(limiter, "k", "net") is False
    assert limiter.retry_after("k", "net") == 29
    assert list(limiter._overflow) == []


def test_a_key_that_gets_a_counter_of_its_own_keeps_what_it_spent_under_its_overflow_key() -> None:
    clock = FakeClock()
    limiter = SlidingWindowLimiter(
        max_attempts=3, window_seconds=60, clock=clock, max_keys=1, max_overflow_keys=1
    )
    assert hit(limiter, "other")
    clock.now += 30
    assert hit(limiter, "k", "net")
    clock.now += 31
    # Its own counter now, with the attempt under "net" carried over.
    assert hit(limiter, "k", "net") and hit(limiter, "k", "net")
    assert hit(limiter, "k", "net") is False
    assert list(limiter._attempts) == ["k"]
    # Carried attempts leave the window one window after the last of them.
    assert limiter.retry_after("k", "net") == 29
    clock.now += 29
    assert hit(limiter, "k", "net")
    assert hit(limiter, "k", "net") is False
    assert limiter.retry_after("k", "net") == 31


@pytest.mark.parametrize("seed", range(200))
def test_no_key_ever_gets_more_than_its_limit_in_a_window(seed: int) -> None:
    """The invariant behind Codex review P2 (round 2): whatever counter a
    key counts in, and however it moves between them as room comes and
    goes, it never gets more than `max_attempts` in one window."""
    rng = random.Random(seed)
    clock = FakeClock()
    limit = 2 + seed % 2
    limiter = SlidingWindowLimiter(
        max_attempts=limit, window_seconds=10, clock=clock, max_keys=2, max_overflow_keys=1
    )
    # A key's overflow key follows from the key, as every caller's does;
    # the "d" keys name none.
    keys = [f"{net}{n}" for net in "abcd" for n in range(3)]
    allowed: dict[str, list[float]] = {key: [] for key in keys}
    for _ in range(300):
        clock.now += rng.choice((0, 0, 1, 3, 7))
        key = rng.choice(keys)
        overflow = None if key[0] == "d" else key[0]
        wait = limiter.retry_after(key, overflow)
        served = hit(limiter, key, overflow)
        assert served == (wait == 0), (key, clock.now, wait)
        if served:
            live = [t for t in allowed[key] if t > clock.now - 10]
            assert len(live) < limit, (key, clock.now, allowed[key])
            allowed[key].append(clock.now)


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
