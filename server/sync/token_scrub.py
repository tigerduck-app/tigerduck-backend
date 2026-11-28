"""No Moodle token in what a web session reads (docs/web-sessions.md,
section 8).

An app may upload an assignment's `intro_html` with its own token on the
Moodle file URLs in it, so its images load. A web session's `/sync/full`
serves those fields without the token; an app session's are served as
stored.

What counts as a token: a `name=value` whose name ends in `token`, in any
case, and a `tokenpluginfile.php/<key>/` path. They are looked for in any
encoding: HTML character references and percent-encoding are decoded,
again and again, up to `_ROUNDS` times. Tabs and line breaks, which a URL
parser drops, are ignored while looking, as are the characters that show
as nothing (Unicode's format characters and default-ignorable code points).
Only the looking ignores them: what is served keeps every character.

The HTML is read as a browser's tokenizer reads it (`html.parser`, which
follows the HTML standard's tokenizer for tags, comments and character
references), and as the web's sanitizer does (`src/lib/sanitize.ts` in
tigerduck-app-web):
- **Text:** the text a student sees is joined across inline markup, so
  markup cannot cut a token from its name or its value, and cut into runs
  at whitespace and at block boundaries. Every character of a run that
  carries a token is removed from the text that holds it; the markup and
  the text around it stay as they are.
- **Attributes:** an attribute whose value or name carries a token goes,
  and its tag is written again without it. A tag whose name carries one
  goes whole, and so do an end tag, a comment or any other markup that
  carries one.

The rest stays byte for byte, and a field without a token is served
exactly as stored. Everything runs in linear time, on the event loop.
"""

from __future__ import annotations

import html
import re
import sys
import unicodedata
from bisect import bisect_right
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote

# Each round that changes a text shortens it. Legitimate text settles in one
# or two; one still changing after these many counts as carrying a token.
_ROUNDS = 32
_TOKEN = re.compile(r"token[\s\x00-\x1f]*=|tokenpluginfile\.php[/\\]", re.IGNORECASE)
# Default_Ignorable_Code_Point (Unicode's DerivedCoreProperties.txt) beyond
# the format characters, which are read from `unicodedata` below.
_DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160),
    (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E),
    (0x2060, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)


def _hidden_class() -> str:
    """A character class of every code point that shows as nothing, as
    ranges."""
    codes = {
        code for code in range(sys.maxunicode + 1) if unicodedata.category(chr(code)) == "Cf"
    }
    for low, high in _DEFAULT_IGNORABLE:
        codes.update(range(low, high + 1))
    ranges: list[list[int]] = []
    for code in sorted(codes):
        if ranges and code == ranges[-1][1] + 1:
            ranges[-1][1] = code
        else:
            ranges.append([code, code])
    return "".join(
        re.escape(chr(low)) if low == high else f"{re.escape(chr(low))}-{re.escape(chr(high))}"
        for low, high in ranges
    )


# What hides nothing in a token: tabs and line breaks, which a URL parser
# drops anywhere, and every character that shows as nothing.
_IGNORED = re.compile("[\t\n\r" + _hidden_class() + "]")
# A run of visible text ends at whitespace, as JavaScript's \s reads it, but
# for U+FEFF, which shows as nothing.
_RUN = re.compile("[^\t\n\v\f\r    -     　]+")
# Only a run with one of these can hold a token, in any encoding.
_URLISH = re.compile(r"[:/?=&%\\]")
_REFERENCE = re.compile(r"&(?:#[xX][0-9a-fA-F]*|#[0-9]*|[a-zA-Z][a-zA-Z0-9]*);?")
# Where an end tag ends, as html.parser (`locatetagend`, private to it)
# measures one, after its `</`: quotes in its attributes count.
_END_TAG = re.compile(
    r"""
    [a-zA-Z][^\t\n\r\f />]*
    [\t\n\r\f /]*
    (?:(?<=['"\t\n\r\f /])[^\t\n\r\f />][^\t\n\r\f /=>]*
      (?:[\t\n\r\f ]*=[\t\n\r\f ]*
        (?:'[^']*'|"[^"]*"|(?!['"])[^>\t\n\r\f ]*)
      )?
      [\t\n\r\f /]*
    )*
    >?
    """,
    re.VERBOSE,
)
# A start tag's quoted attribute values, which are checked one by one: what
# is left of the tag is checked too, for a token outside any value.
_ATTR_FREE = re.compile(r"""=\s*(?:"[^"]*"|'[^']*')""")
# Elements whose start or end a browser shows as a break: a run never
# crosses one.
_BLOCKS = frozenset(
    "address article aside blockquote br caption dd details dialog div dl dt "
    "fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hgroup hr "
    "li main nav ol p pre script section style summary table tbody td textarea "
    "tfoot th thead title tr ul".split()
)


def scrub_html(text: str | None) -> str | None:
    """`text` without a token; what carries none stays byte for byte."""
    if not text:
        return text
    edits = _Reader(text).edits()
    return _apply(text, edits) if edits else text


def scrub_url(url: str | None) -> str | None:
    """A URL served as it is, not inside HTML: None when it carries a
    token, as the web drops such a link."""
    if not url or not carries_token(url):
        return url
    return None


def scrub_assignment(assignment: dict) -> dict:
    """An assignment of `/sync/full` as a web session gets it."""
    return {
        **assignment,
        "intro_html": scrub_html(assignment.get("intro_html")),
        "moodle_url": scrub_url(assignment.get("moodle_url")),
    }


def carries_token(text: str) -> bool:
    """Whether `text`, decoded and without what hides nothing, holds a
    token; a text still changing after `_ROUNDS` rounds counts as one."""
    text = _IGNORED.sub("", text)
    for _ in range(_ROUNDS):
        if _TOKEN.search(text):
            return True
        decoded = _IGNORED.sub("", unquote(html.unescape(text)))
        if decoded == text:
            return False
        text = decoded
    return True


class _Reader(HTMLParser):
    """Reads the HTML once and records each construct with where it starts
    in the text: data, character references, tags, and the other markup."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.events: list[tuple[str, tuple[int, int], Any]] = []
        self.feed(text)
        self.close()
        self.final = self.getpos()

    def _add(self, kind: str, payload: Any = None) -> None:
        self.events.append((kind, self.getpos(), payload))

    def handle_starttag(self, tag, attrs):
        self._add("start", (tag, attrs, self.get_starttag_text(), False))

    def handle_startendtag(self, tag, attrs):
        self._add("start", (tag, attrs, self.get_starttag_text(), True))

    def handle_endtag(self, tag):
        self._add("end", tag)

    def handle_data(self, data):
        self._add("data", data)

    def handle_entityref(self, name):
        self._add("reference")

    def handle_charref(self, name):
        self._add("reference")

    def handle_comment(self, data):
        self._add("other")

    def handle_decl(self, decl):
        self._add("other")

    def handle_pi(self, data):
        self._add("other")

    def unknown_decl(self, data):
        self._add("other")

    def edits(self) -> list[tuple[int, int, str]]:
        text = self.text
        lines = [0] + [m.end() for m in re.finditer("\n", text)]

        def offset(position: tuple[int, int]) -> int:
            line, column = position
            return lines[line - 1] + column

        starts = [offset(position) for _kind, position, _payload in self.events]
        final = offset(self.final)
        edits: list[tuple[int, int, str]] = []
        # The text a student sees: (where it starts in the joined text, where
        # its source starts and ends, whether it maps one to one).
        visible: list[str] = []
        units: list[tuple[int, int, int, bool]] = []
        length = 0
        covered = 0
        for index, (kind, _position, payload) in enumerate(self.events):
            start = starts[index]
            following = starts[index + 1] if index + 1 < len(starts) else final
            if kind == "data":
                end = start + len(payload)
            elif kind == "reference":
                match = _REFERENCE.match(text, start)
                end = match.end() if match else following
            elif kind == "start":
                end = start + len(payload[2])
            elif kind == "end":
                # As html.parser measures an end tag itself.
                match = _END_TAG.match(text, start + 2)
                end = match.end() if match and text[match.end() - 1] == ">" else following
            else:
                end = following
            if start > covered:
                # Source a construct did not take, as an unclosed tag at the end.
                edits += _markup_edit(text, covered, start)
            covered = max(covered, end)
            if kind == "data":
                units.append((length, start, end, True))
                visible.append(payload)
                length += len(payload)
            elif kind == "reference":
                shown = html.unescape(text[start:end])
                units.append((length, start, end, False))
                visible.append(shown)
                length += len(shown)
            else:
                if kind == "start":
                    edits += _tag_edit(start, end, *payload)
                else:
                    edits += _markup_edit(text, start, end)
                name = payload[0] if kind == "start" else payload
                if kind in ("start", "end") and name in _BLOCKS:
                    units.append((length, -1, -1, False))
                    visible.append("\n")
                    length += 1
        if len(text) > covered:
            edits += _markup_edit(text, covered, len(text))
        edits += _run_edits("".join(visible), units)
        return edits


def _markup_edit(text: str, start: int, end: int) -> list[tuple[int, int, str]]:
    """Markup, or source no construct took, goes whole if it carries a token."""
    return [(start, end, "")] if carries_token(text[start:end]) else []


def _tag_edit(
    start: int, end: int, tag: str, attrs: list, source: str, self_closing: bool
) -> list[tuple[int, int, str]]:
    """A start tag without the attributes that carry a token, written again;
    the whole tag when its name carries one."""
    if carries_token(tag):
        return [(start, end, "")]
    kept = [
        (name, value)
        for name, value in attrs
        if not (
            name.lower().endswith("token")
            or carries_token(name)
            or (value is not None and carries_token(value))
        )
    ]
    if len(kept) == len(attrs):
        return [(start, end, "")] if carries_token(_ATTR_FREE.sub("", source)) else []
    written = "".join(
        f" {name}" if value is None else f' {name}="{html.escape(value, quote=True)}"'
        for name, value in kept
    )
    return [(start, end, f"<{tag}{written}{'/' if self_closing else ''}>")]


def _run_edits(
    visible: str, units: list[tuple[int, int, int, bool]]
) -> list[tuple[int, int, str]]:
    """Each run of visible text that carries a token, taken out character by
    character from the source that holds it."""
    edits: list[tuple[int, int, str]] = []
    starts = [unit[0] for unit in units]
    for run in _RUN.finditer(visible):
        word = run.group(0)
        if not _URLISH.search(word) or not carries_token(word):
            continue
        low, high = run.start(), run.end()
        index = max(0, bisect_right(starts, low) - 1)
        while index < len(units) and units[index][0] < high:
            shown_at, source_start, source_end, one_to_one = units[index]
            index += 1
            if source_start < 0:
                continue
            if one_to_one:
                shown_end = shown_at + (source_end - source_start)
                cut_start, cut_end = max(low, shown_at), min(high, shown_end)
                if cut_start < cut_end:
                    edits.append(
                        (
                            source_start + cut_start - shown_at,
                            source_start + cut_end - shown_at,
                            "",
                        )
                    )
            else:
                edits.append((source_start, source_end, ""))
    return edits


def _apply(text: str, edits: list[tuple[int, int, str]]) -> str:
    """`text` with each edit's span replaced; an edit inside an earlier one
    goes with it."""
    out, at = [], 0
    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], -edit[1])):
        if start < at:
            continue
        out.append(text[at:start])
        out.append(replacement)
        at = end
    out.append(text[at:])
    return "".join(out)
