"""Operator text: what an action's reason and a review's rejection keep."""
from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from app.operator_text import REASON_MAX, Reason, operator_text

_reason = TypeAdapter(Reason)

# Each looks blank or reads differently from what it holds.
HIDDEN = [
    "\u200b", "a\u200cb", "a\u200db", "a\u200eb", "a\u200fb", "flip\u202eflop",
    "a\u2060b", "a\u2066b\u2069", "\ufeffabc", "a\u061cb", "tag\U000e0041",
]


def test_a_reason_is_kept_trimmed() -> None:
    assert _reason.validate_python("  Moodle is back  ") == "Moodle is back"


@pytest.mark.parametrize(
    "value",
    [
        "", "   ", "first\nsecond", "tab\there", "nul\x00", "lone \ud800",
        "next\u2028line", "c1\x85c2", "x" * (REASON_MAX + 1), *HIDDEN,
    ],
)
def test_a_reason_is_one_line_of_visible_text(value: str) -> None:
    with pytest.raises(ValidationError):
        _reason.validate_python(value)


@pytest.mark.parametrize("value", HIDDEN)
def test_no_operator_text_holds_hidden_characters(value: str) -> None:
    with pytest.raises(ValueError):
        operator_text(value, name="reason", max_len=500)


def test_operator_text_may_run_over_lines_unless_one_is_asked_for() -> None:
    assert operator_text(" first\nsecond ", name="reason", max_len=500) == "first\nsecond"
    with pytest.raises(ValueError):
        operator_text("first\nsecond", name="reason", max_len=500, one_line=True)
