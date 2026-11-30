"""Operator text: what an action's reason and a review's rejection keep."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from app.operator_text import REASON_MAX, Reason, operator_text

_reason = TypeAdapter(Reason)

# Each shows nothing: whitespace, default-ignorable and format characters.
BLANK = [
    "", "   ", "\u00ad", "\u034f", "\u115f", "\u1160", "\u3164", "\uffa0", "\u180e",
    "\u2800", "\ufe0f", "\U000e0100", "\u17b4\u17b5", "\u200b", "\u200d\u200c",
    "\u200e\u200f", "\ufeff\u2060", "\u061c",
]
# Each reads differently from what it holds, or holds what Postgres refuses.
REFUSED = [
    "flip\u202eflop", "a\u202ab", "a\u2066b\u2069", "tag\U000e0041",
    "\U0001f3f4\U000e0067\U000e0062 unfinished flag", "nul\x00", "lone \ud800",
]
# Each breaks the line, which an action's one-line reason may not.
LINE_BREAKING = ["first\nsecond", "tab\there", "c1\x85c2", "next\u2028line", "unit\x1fsep"]
# Text in use: emoji ZWJ sequences, a subdivision flag, Hebrew and Persian
# with their marks, a variation selector.
KEPT = [
    "family \U0001f468\u200d\U0001f469\u200d\U0001f467 trip",
    "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f Scotland",
    "\u05e9\u05dc\u05d5\u05dd\u200f world",
    "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
    "\u2764\ufe0f thanks",
    "ok\u200b",
]


def test_a_reason_is_kept_trimmed() -> None:
    assert _reason.validate_python("  Moodle is back\t\x85") == "Moodle is back"


@pytest.mark.parametrize("value", [*BLANK, *REFUSED, *LINE_BREAKING, "x" * (REASON_MAX + 1)])
def test_a_reason_is_one_line_that_shows_something(value: str) -> None:
    with pytest.raises(ValidationError):
        _reason.validate_python(value)


@pytest.mark.parametrize("value", KEPT)
def test_a_reason_keeps_text_in_use(value: str) -> None:
    assert _reason.validate_python(value) == value


@pytest.mark.parametrize("value", REFUSED)
def test_no_operator_text_holds_a_refused_character(value: str) -> None:
    with pytest.raises(ValueError, match="^reason must be plain text$"):
        operator_text(value, name="reason", max_len=500)


@pytest.mark.parametrize("value", BLANK)
def test_operator_text_that_shows_nothing_is_empty(value: str) -> None:
    assert operator_text(value, name="reason", max_len=500) == ""


def test_operator_text_may_run_over_lines_unless_one_is_asked_for() -> None:
    assert operator_text(" first\nsecond ", name="reason", max_len=500) == "first\nsecond"
    with pytest.raises(ValueError, match="^reason must be one line of plain text$"):
        operator_text("first\nsecond", name="reason", max_len=500, one_line=True)


def test_the_shared_whitespace_is_what_python_strips() -> None:
    """The dialogs trim with the rule's list (portal/web/src/lib/operatorText.ts),
    the routes with `str.strip`; both must take off the same characters."""
    rule = json.loads((Path(__file__).parents[1] / "app/operator_text.json").read_text())
    listed = {
        point
        for span in rule["whitespace"]
        for point in range(int(span.split("-")[0], 16), int(span.split("-")[-1], 16) + 1)
    }
    assert listed == {c for c in range(sys.maxunicode + 1) if chr(c).isspace()}
