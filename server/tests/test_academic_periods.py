from datetime import time

from server.academic_calendar.periods import PERIOD_RANK, period_start


def test_a_period_start_is_read_with_or_without_a_leading_zero():
    assert (period_start("8:10"), period_start("08:10")) == (time(8, 10), time(8, 10))
    assert [period_start(raw) for raw in ("", "8", "25:00", "8:xx")] == [None] * 4


def test_periods_run_from_1_to_10_then_a_to_d():
    assert list(PERIOD_RANK) == [*(str(n) for n in range(1, 11)), "A", "B", "C", "D"]
