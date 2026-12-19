from app.routes.app_minimums import CHANNELS, allowed


def _state(channel: str, active: int, refreshed: int) -> dict:
    safe = next(c.safe_from for c in CHANNELS if c.id == channel)
    return {
        "refresh": {
            "active_7d": active,
            "refreshed_7d": refreshed,
            "threshold": 0.95,
            "safe_from": safe,
        }
    }


def test_android_minimum_from_its_first_reregistering_release_needs_no_refresh() -> (
    None
):
    for channel in ("play", "fdroid"):
        stale = _state(channel, active=10, refreshed=1)
        assert allowed(stale, "4.1.0")
        assert not allowed(stale, "4.0.9")


def test_apple_minimum_waits_for_the_refresh() -> None:
    assert not allowed(_state("apple", active=10, refreshed=9), "4.2.7")
    assert allowed(_state("apple", active=20, refreshed=19), "4.2.7")
