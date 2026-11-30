"""An operator's reason goes into audit rows as one line of text."""
from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from app.audit import REASON_MAX, Reason

_reason = TypeAdapter(Reason)


def test_a_reason_is_kept_trimmed() -> None:
    assert _reason.validate_python("  Moodle is back  ") == "Moodle is back"


@pytest.mark.parametrize(
    "value",
    [
        "", "   ", "first\nsecond", "tab\there", "nul\x00", "lone \ud800",
        "next\u2028line", "c1\x85c2", "flip\u202eflop", "x" * (REASON_MAX + 1),
    ],
)
def test_a_reason_is_one_line_of_text(value: str) -> None:
    with pytest.raises(ValidationError):
        _reason.validate_python(value)
