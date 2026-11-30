"""Text an operator types that the portal stores or searches with: one rule
for the characters it may hold, kept in operator_text.json, which the
dialogs read too (portal/web/src/lib/operatorText.ts) so that they enable
their button for exactly the text this accepts."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator

_RULE = json.loads(Path(__file__).with_name("operator_text.json").read_text())


def _span(span: str) -> str:
    return "-".join(f"\\U{int(point, 16):08x}" for point in span.split("-"))


def _chars(*names: str) -> str:
    """A regex character class body of the rule's ranges under `names`."""
    return "".join(_span(span) for name in names for span in _RULE[name])


# Postgres refuses NUL and lone surrogates in text and jsonb.
UNHELD = re.compile(f"[{_chars('unheld')}]")
# Bidi embedding, override and isolate controls reorder what follows them on
# screen; tags spell nothing outside an emoji flag. LRM, RLM, ZWJ, ZWNJ and
# variation selectors stay: Hebrew, Arabic and emoji need them.
_REFUSED = {
    False: re.compile(f"[{_chars('unheld', 'bidi_controls', 'tags')}]"),
    True: re.compile(f"[{_chars('unheld', 'bidi_controls', 'tags', 'line_breaking')}]"),
}
# A subdivision flag: a black flag, tag letters, a cancel tag (UTS #51).
_FLAG = re.compile("[{}][{}]+[{}]".format(*(_span(span) for span in _RULE["flag"])))
# Whitespace and Default_Ignorable_Code_Point characters, and the Braille
# blank: text of only these, and format characters, shows nothing.
_BLANK = re.compile(f"[{_chars('whitespace', 'blank')}]")


def _shows_nothing(value: str) -> bool:
    return all(_BLANK.match(c) or unicodedata.category(c) == "Cf" for c in value)


def operator_text(value: str, *, name: str, max_len: int, one_line: bool = False) -> str:
    """`value` trimmed, or "" when it shows nothing. ValueError when it is
    longer than `max_len` or holds a character Postgres refuses, a bidi
    control, a tag outside a flag or, for `one_line`, one that breaks the
    line."""
    value = value.strip()
    if len(value) > max_len:
        raise ValueError(f"{name} must be at most {max_len} characters")
    if _REFUSED[one_line].search(_FLAG.sub("", value)):
        raise ValueError(f"{name} must be {'one line of ' if one_line else ''}plain text")
    return "" if _shows_nothing(value) else value


REASON_MAX = _RULE["reason_max"]


def _reason(value: str) -> str:
    value = operator_text(value, name="reason", max_len=REASON_MAX, one_line=True)
    if not value:
        raise ValueError("reason is required")
    return value


# The operator's reason for an action, which its audit rows keep.
Reason = Annotated[str, AfterValidator(_reason)]
