"""NTUST's class periods: their order and how a period's start time is written."""

from __future__ import annotations

from datetime import time

# NTUST's period order; periods next to each other in it make one meeting, as in the apps.
PERIOD_RANK = {
    period: rank
    for rank, period in enumerate((*(str(n) for n in range(1, 11)), "A", "B", "C", "D"))
}


def period_start(raw: str) -> time | None:
    """A period's start as `course_period_start_times` writes it, "H:MM" or
    "HH:MM"; None for anything else."""
    hour, _, minute = raw.partition(":")
    try:
        return time(int(hour), int(minute))
    except ValueError:
        return None
