"""Text an operator types that the portal stores or searches with: one rule
for the characters it may hold."""
from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator

# Postgres refuses NUL and lone surrogates in text and jsonb.
_UNHELD_CHARS = r"\x00\ud800-\udfff"
UNHELD = re.compile(f"[{_UNHELD_CHARS}]")
# Characters that show nothing or reorder what follows: zero-width, bidi
# marks and controls, word joiners, the byte order mark and tags. Text made
# of them looks blank, or reads differently from what it holds.
_HIDDEN_CHARS = r"\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f"
# C0 and C1 controls and the line and paragraph separators.
_LINE_BREAKING_CHARS = r"\x00-\x1f\x7f-\x9f\u2028\u2029"
_REFUSED = {
    False: re.compile(f"[{_UNHELD_CHARS}{_HIDDEN_CHARS}]"),
    True: re.compile(f"[{_UNHELD_CHARS}{_HIDDEN_CHARS}{_LINE_BREAKING_CHARS}]"),
}


def operator_text(value: str, *, name: str, max_len: int, one_line: bool = False) -> str:
    """`value` trimmed, or ValueError when it is longer than `max_len` or
    holds a character Postgres refuses, a hidden one or, for `one_line`, one
    that breaks the line."""
    value = value.strip()
    if len(value) > max_len or _REFUSED[one_line].search(value):
        shape = (
            f"one line of at most {max_len} characters"
            if one_line
            else f"at most {max_len} characters of text"
        )
        raise ValueError(f"{name} must be {shape}")
    return value


REASON_MAX = 200


def _reason(value: str) -> str:
    value = operator_text(value, name="reason", max_len=REASON_MAX, one_line=True)
    if not value:
        raise ValueError("reason is required")
    return value


# The operator's reason for an action, which its audit rows keep.
Reason = Annotated[str, AfterValidator(_reason)]
