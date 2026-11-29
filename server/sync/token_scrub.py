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
exactly as stored. Everything runs in linear time. `/sync/full` runs it in
a worker thread, within a time budget per response (`scrub_assignments`),
so a student's own intros cannot stall other requests.
"""

from __future__ import annotations

import html
import re
import sys
import time
import unicodedata
from array import array
from bisect import bisect_right
from collections.abc import Callable
from html.parser import HTMLParser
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
_RUN = re.compile(
    "[^\\t\\n\\v\\f\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]+"
)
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


# Above this many characters a field is not read, nor even decoded, which
# could take `_ROUNDS` passes over it: it is served as null, as an unsafe
# field (docs/web-sessions.md, section 8).
MAX_SCRUB_CHARS = 256 * 1024
# A response's scrub checks for about this long at most; an intro or a URL
# it has not checked by then is served as null, undecoded. A student's
# realistic intros take a tenth of a second or so.
SCRUB_BUDGET_SECONDS = 2.0
# A token's name cut by markup: a head of `token` right before a tag, and its
# tail right after one, followed by the `=`, more markup or `pluginfile`.
_SPLIT_HEAD = re.compile(r"(?:t|to|tok|toke)<")
_SPLIT_TAIL = re.compile(r">(?:oken|ken|en|n)(?:[\s\x00-\x1f]*=|<|pluginfile)")
# Elements html.parser reads as raw text or RCDATA, as a browser does in
# HTML, but not inside <svg> or <math>, where a browser reads markup.
_RAW_TEXT = frozenset(HTMLParser.CDATA_CONTENT_ELEMENTS) | frozenset(
    getattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", ())
)
_FOREIGN = frozenset({"svg", "math"})
# What, right after a literal `<`, would open markup.
_OPENS_MARKUP = re.compile(r"[A-Za-z/!?]")


class _Unsafe(Exception):
    """The field cannot be cleaned without risk: it is served as null."""


def scrub_html(text: str | None) -> str | None:
    """`text` without a token, or None when it cannot be cleaned safely or
    is longer than `MAX_SCRUB_CHARS`; a field within the bound that carries
    none stays byte for byte."""
    if not text:
        return text
    if len(text) > MAX_SCRUB_CHARS:
        # Before any decoding: telling whether it carries a token is what
        # costs.
        return None
    if not _may_carry_token(text):
        return text
    try:
        edits = _Reader(text).edits()
    except _Unsafe:
        return None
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


def scrub_assignments(
    assignments: list[dict],
    *,
    budget_seconds: float = SCRUB_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> list[dict]:
    """`/sync/full`'s assignments as a web session gets them, checked for
    about `budget_seconds` at most: past it, nothing more is decoded, and
    every field not checked by then that could carry a token is served as
    null, as an unsafe field. The clock is read before each field, so an
    intro that ends past the deadline leaves its URL unchecked too.
    Blocking: `full_sync` runs it in a worker thread."""
    deadline = clock() + budget_seconds
    served = []
    for index, assignment in enumerate(assignments):
        if clock() >= deadline:
            served.extend(_unchecked(rest) for rest in assignments[index:])
            break
        intro = scrub_html(assignment.get("intro_html"))
        url = assignment.get("moodle_url")
        served.append(
            {
                **assignment,
                "intro_html": intro,
                "moodle_url": scrub_url(url) if clock() < deadline else _null(url),
            }
        )
    return served


def _unchecked(assignment: dict) -> dict:
    """An assignment the budget left unchecked: its fields that could carry
    a token, null unless empty."""
    return {
        **assignment,
        "intro_html": _null(assignment.get("intro_html")),
        "moodle_url": _null(assignment.get("moodle_url")),
    }


def _null(field: str | None) -> str | None:
    """A field the budget left unchecked: null unless empty."""
    return None if field else field


def _decoded(text: str) -> tuple[str, bool]:
    """`text` without what hides nothing, decoded until it stops changing,
    and whether it did within `_ROUNDS`."""
    text = _IGNORED.sub("", text)
    for _ in range(_ROUNDS):
        decoded = _IGNORED.sub("", unquote(html.unescape(text)))
        if decoded == text:
            return text, True
        text = decoded
    return text, False


def carries_token(text: str) -> bool:
    """Whether `text`, decoded and without what hides nothing, holds a
    token; a text still changing after `_ROUNDS` rounds counts as one."""
    decoded, settled = _decoded(text)
    return not settled or bool(_TOKEN.search(decoded))


def _may_carry_token(text: str) -> bool:
    """Whether reading `text` as HTML could find a token: the whole field,
    decoded and without what hides nothing, names `token`, or a head and a
    tail of it meet markup. A linear look that never misses one the full
    read would find, so a field it clears is served untouched."""
    decoded, settled = _decoded(text)
    if not settled:
        return True
    lowered = decoded.lower()
    return "token" in lowered or bool(
        _SPLIT_HEAD.search(lowered) and _SPLIT_TAIL.search(lowered)
    )


# Kinds of construct the reader records, one byte each: data, a character
# reference, other markup, and start and end tags that are or are not a
# block boundary.
_DATA, _REF, _OTHER, _BLOCK, _INLINE, _BLOCK_END, _INLINE_END = range(7)


class _Reader(HTMLParser):
    """Reads the HTML once. Each construct is recorded compactly, a kind and
    where it starts and ends in the text, and a start tag's edit is worked
    out as it is read, so nothing holds the field many times over."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.lines = array("q", [0])
        for match in re.finditer("\n", text):
            self.lines.append(match.end())
        self.kinds = bytearray()
        self.starts = array("q")
        self.ends = array("q")  # -1: up to the next construct
        self.tag_edits: list[tuple[int, int, str]] = []
        self.raw_open: tuple[str, int] | None = None
        self.raw_spans: list[tuple[int, int]] = []
        self.foreign = 0
        self.diverges_at: int | None = None
        self.feed(text)
        self.close()
        self.final = self._offset(self.getpos())

    def _offset(self, position: tuple[int, int]) -> int:
        line, column = position
        return self.lines[line - 1] + column

    def _add(self, kind: int, end: int = -1) -> int:
        start = self._offset(self.getpos())
        self.kinds.append(kind)
        self.starts.append(start)
        self.ends.append(start + end if end >= 0 else -1)
        return start

    def _start(self, tag: str, attrs: list, self_closing: bool) -> None:
        source = self.get_starttag_text() or ""
        start = self._add(_BLOCK if tag in _BLOCKS else _INLINE, len(source))
        self.tag_edits += _tag_edit(start, start + len(source), tag, attrs, source, self_closing)
        if self_closing:
            return
        if tag in _RAW_TEXT:
            self.raw_open = (tag, start)
            if self.foreign and self.diverges_at is None:
                # A browser reads this element's content as markup.
                self.diverges_at = start
        elif tag in _FOREIGN:
            self.foreign += 1

    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs, True)

    def handle_endtag(self, tag):
        start = self._offset(self.getpos())
        match = _END_TAG.match(self.text, start + 2)
        length = match.end() - start if match and self.text[match.end() - 1] == ">" else -1
        self._add(_BLOCK_END if tag in _BLOCKS else _INLINE_END, length)
        if self.raw_open and self.raw_open[0] == tag:
            self.raw_spans.append((self.raw_open[1], start + length if length >= 0 else start))
            self.raw_open = None
        if tag in _FOREIGN and self.foreign:
            self.foreign -= 1

    def handle_data(self, data):
        self._add(_DATA, len(data))

    def handle_entityref(self, name):
        self._add(_REF)

    def handle_charref(self, name):
        self._add(_REF)

    def handle_comment(self, data):
        self._add(_OTHER)

    def handle_decl(self, decl):
        self._add(_OTHER)

    def handle_pi(self, data):
        self._add(_OTHER)

    def unknown_decl(self, data):
        self._add(_OTHER)

    def edits(self) -> list[tuple[int, int, str]]:
        text, kinds, starts, ends = self.text, self.kinds, self.starts, self.ends
        count = len(kinds)
        edits = list(self.tag_edits)
        # The text a student sees, in units: where a unit starts in the joined
        # text, where its source starts and ends, and whether it maps one to
        # one. Neighbouring data joins one unit.
        unit_at, unit_start, unit_end = array("q"), array("q"), array("q")
        unit_exact = bytearray()
        pieces: list[str] = []
        length = covered = 0
        for index in range(count):
            kind, start = kinds[index], starts[index]
            following = starts[index + 1] if index + 1 < count else self.final
            end = ends[index]
            if end < 0:
                if kind == _REF:
                    match = _REFERENCE.match(text, start)
                    end = match.end() if match else following
                else:
                    end = following
            if start > covered:
                # Source no construct took, as an unclosed tag at the end.
                edits += _markup_edit(text, covered, start)
            covered = max(covered, end)
            if kind == _DATA:
                if unit_exact and unit_exact[-1] and unit_end[-1] == start:
                    unit_end[-1] = end
                else:
                    unit_at.append(length)
                    unit_start.append(start)
                    unit_end.append(end)
                    unit_exact.append(1)
                pieces.append(text[start:end])
                length += end - start
            elif kind == _REF:
                shown = html.unescape(text[start:end])
                unit_at.append(length)
                unit_start.append(start)
                unit_end.append(end)
                unit_exact.append(0)
                pieces.append(shown)
                length += len(shown)
            elif kind in (_OTHER, _BLOCK_END, _INLINE_END):
                edits += _markup_edit(text, start, end)
            if kind in (_BLOCK, _BLOCK_END):
                unit_at.append(length)
                unit_start.append(-1)
                unit_end.append(-1)
                unit_exact.append(0)
                pieces.append("\n")
                length += 1
        if len(text) > covered:
            edits += _markup_edit(text, covered, len(text))
        visible = "".join(pieces)
        del pieces
        edits += self._raw_text_whole(
            _run_edits(visible, unit_at, unit_start, unit_end, unit_exact)
        )
        if self.diverges_at is not None and any(
            edit[1] > self.diverges_at for edit in edits
        ):
            raise _Unsafe
        return edits

    def _raw_text_whole(self, edits: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
        """A cut inside a raw-text element (style, script, title and the
        like) could make its end tag early: the element goes whole."""
        if not self.raw_spans:
            return edits
        starts = [span[0] for span in self.raw_spans]
        kept, whole = [], set()
        for edit in edits:
            index = bisect_right(starts, edit[0]) - 1
            if index >= 0 and edit[0] < self.raw_spans[index][1]:
                whole.add(self.raw_spans[index])
            else:
                kept.append(edit)
        return kept + [(start, end, "") for start, end in sorted(whole)]


def _markup_edit(text: str, start: int, end: int) -> list[tuple[int, int, str]]:
    """Markup, or source no construct took, goes whole if it carries a token."""
    return [(start, end, "")] if carries_token(text[start:end]) else []


def _tag_edit(
    start: int, end: int, tag: str, attrs: list, source: str, self_closing: bool
) -> list[tuple[int, int, str]]:
    """A start tag without the attributes that carry a token, every copy of
    a name one of them carries going with it (a browser keeps the first),
    written again; the whole tag when its name carries one."""
    if carries_token(tag):
        return [(start, end, "")]
    dropped = {
        name.lower()
        for name, value in attrs
        if name.lower().endswith("token")
        or carries_token(name)
        or (value is not None and carries_token(value))
    }
    if not dropped:
        return [(start, end, "")] if carries_token(_ATTR_FREE.sub("", source)) else []
    written = "".join(
        f" {name}" if value is None else f' {name}="{html.escape(value, quote=True)}"'
        for name, value in attrs
        if name.lower() not in dropped
    )
    return [(start, end, f"<{tag}{written}{'/' if self_closing else ''}>")]


def _run_edits(
    visible: str,
    unit_at: array,
    unit_start: array,
    unit_end: array,
    unit_exact: bytearray,
) -> list[tuple[int, int, str]]:
    """Each run of visible text that carries a token, taken out character by
    character from the source that holds it."""
    edits: list[tuple[int, int, str]] = []
    for run in _RUN.finditer(visible):
        word = run.group(0)
        if not _URLISH.search(word) or not carries_token(word):
            continue
        low, high = run.start(), run.end()
        index = max(0, bisect_right(unit_at, low) - 1)
        while index < len(unit_at) and unit_at[index] < high:
            shown_at, source_start, source_end = unit_at[index], unit_start[index], unit_end[index]
            one_to_one = unit_exact[index]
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
    goes with it. Where a cut leaves a literal `<` right before what would
    open markup, a space keeps them apart, so nothing inert turns live."""
    out: list[str] = []
    at = 0
    last = ""
    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], -edit[1])):
        if start < at:
            continue
        kept = text[at:start]
        if kept:
            if last == "<" and _OPENS_MARKUP.match(kept):
                out.append(" ")
            out.append(kept)
            last = kept[-1]
        if replacement:
            if last == "<" and _OPENS_MARKUP.match(replacement):
                out.append(" ")
            out.append(replacement)
            last = replacement[-1]
        at = end
    rest = text[at:]
    if rest and last == "<" and _OPENS_MARKUP.match(rest):
        out.append(" ")
    out.append(rest)
    return "".join(out)
