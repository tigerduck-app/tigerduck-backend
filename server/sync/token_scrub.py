"""No Moodle token in what a web session reads (docs/web-sessions.md,
section 8).

An app may upload an assignment's `intro_html` with its own token on the
Moodle file URLs in it, so its images load. A web session's `/sync/full`
serves those fields without the token; an app session's are served as
stored.

What goes: a `name=value` whose name ends in `token`, in any case, with its
value, and the key in a `tokenpluginfile.php/<key>/` path. They are found in
any encoding: HTML character references and percent-encoding are decoded,
again and again, up to `_ROUNDS` times, and tabs and line breaks, which a
URL parser drops, are dropped too, as are invisible format characters
(Unicode category Cf: soft hyphen, zero-width space and joiners, BOM).

Each attribute value of a tag is read whole, as a browser's tokenizer
delimits it (quoted, single-quoted or bare), in one pass, so a quote inside
a value cannot cut a token from its name and a long field cannot stall the
event loop. The text is read as a browser shows it, the pieces between
tags joined, so markup cannot cut a token from its value either; it is read
in runs between spaces and angle brackets. Only a value or a run that holds
a token is written again, a run with any markup inside it; the rest stays
byte for byte.
"""

from __future__ import annotations

import html
import re
import sys
import unicodedata
from bisect import bisect_right
from urllib.parse import quote, unquote

# Each round that changes a text shortens it. Legitimate text settles in one
# or two; one still changing after these many is dropped.
_ROUNDS = 32
# The whitespace of HTML's tokenizer.
_HTML_SPACE = " \t\n\f\r"
# Text between tags: runs between spaces and angle brackets. A tab or a line
# break stays inside a run, as a URL parser would drop it.
_TEXT_RUN = re.compile(r"[^ \f\v<>]+")
# Anything that may be markup, for a first look at the text a browser shows.
_ANY_MARKUP = re.compile(r"<[^<>]*>")
# What a URL parser drops wherever it stands, and the characters a reader
# never sees (Unicode's format characters, the soft hyphen among them).
_INVISIBLE = "".join(
    chr(code)
    for code in range(sys.maxunicode + 1)
    if unicodedata.category(chr(code)) == "Cf"
)
_URL_IGNORED = re.compile("[\t\n\r" + re.escape(_INVISIBLE) + "]")
# A name ending in `token` and its value, with no separator needed before
# it. Whitespace that decoding brings in stays part of the name or the value,
# which runs to the next separator: a CSS `url(...)` or a srcset after it in
# the same value goes too. The name's head is bounded, so a long value without
# one is read in linear time; a longer name keeps its head, not its token.
_TOKEN_PARAM = re.compile(r"[^?&;#=]{0,64}token[\s\x00-\x1f]*=[^&;#]*", re.IGNORECASE)
# A browser reads a backslash in an https path as a slash.
_TOKEN_PATH = re.compile(r"tokenpluginfile\.php[/\\][^/\\?#]*[/\\]?", re.IGNORECASE)
_TOKEN = re.compile(r"token[\s\x00-\x1f]*=|tokenpluginfile\.php[/\\]", re.IGNORECASE)
# Left behind where a removed parameter was: after `?` or `#`, doubled, or
# last.
_EMPTY_PARAMS = re.compile(r"([?#])[&;]+|([&;])[&;]+|[&;]+(?=#|$)")
# Characters a cleaned value may hold that would end a bare one.
_UNSAFE = re.compile(r"[\s`\x00-\x1f\x7f]")


def scrub_html(text: str | None) -> str | None:
    """`text` without a token; what holds none stays byte for byte."""
    if not text or not (
        _mentions_token(text) or _mentions_token(_ANY_MARKUP.sub("", text))
    ):
        return text
    tags = list(_tags(text))
    edits = []
    for start, end, values in tags:
        scrubbed = _scrub_tag(text, start, end, values)
        if scrubbed != text[start:end]:
            edits.append((start, end, scrubbed))
    edits += _text_edits(text, tags)
    return _apply(text, edits)


def _tags(text: str):
    """Each start or end tag as a browser's tokenizer reads it, in one pass
    and without going back: `(start, end, values)`, `values` being, for each
    attribute with a value, its name, where the name starts, and the
    `(start, end)` of the value, quotes included.

    A tag begins at `<` or `</` and a letter, and ends at the next `>`
    outside a quoted value, or at the end of the text. A quote opens a value
    only right after `=`; a bare value runs to whitespace or `>`."""
    n, i = len(text), 0
    while (i := text.find("<", i)) >= 0:
        letter = i + 2 if text.startswith("</", i) else i + 1
        if letter >= n or not ("a" <= text[letter].lower() <= "z"):
            i += 1
            continue
        start, values = i, []
        i = letter
        while i < n and text[i] not in _HTML_SPACE + "/>":  # the tag's name
            i += 1
        while i < n and text[i] != ">":
            if text[i] in _HTML_SPACE + "/":
                i += 1
                continue
            name_start = i
            i += 1  # an attribute name: its first character may be `=`
            while i < n and text[i] not in _HTML_SPACE + "/>=":
                i += 1
            name = text[name_start:i]
            j = i
            while j < n and text[j] in _HTML_SPACE:
                j += 1
            if j >= n or text[j] != "=":
                continue
            i = j + 1
            while i < n and text[i] in _HTML_SPACE:
                i += 1
            if i < n and text[i] in "\"'":
                close = text.find(text[i], i + 1)
                end = n if close < 0 else close + 1
            else:
                end = i
                while end < n and text[end] not in _HTML_SPACE + ">":
                    end += 1
            if end > i:
                values.append((name, name_start, i, end))
            i = end
        end = min(i + 1, n)
        yield start, end, values
        i = end


def scrub_url(url: str | None) -> str | None:
    """A URL served as it is, not inside HTML, without a token."""
    if not url or not _mentions_token(url):
        return url
    cleaned = _clean(url)
    return url if cleaned is None else cleaned


def scrub_assignment(assignment: dict) -> dict:
    """An assignment of `/sync/full` as a web session gets it."""
    return {
        **assignment,
        "intro_html": scrub_html(assignment.get("intro_html")),
        "moodle_url": scrub_url(assignment.get("moodle_url")),
    }


def _decode_once(text: str) -> str:
    return _URL_IGNORED.sub("", unquote(html.unescape(text)))


def _decode(text: str) -> tuple[str, bool]:
    """`text` decoded, without tabs and line breaks, until it stops
    changing, and whether it did within `_ROUNDS`."""
    text = _URL_IGNORED.sub("", text)
    for _ in range(_ROUNDS):
        decoded = _decode_once(text)
        if decoded == text:
            return text, True
        text = decoded
    return text, _decode_once(text) == text


def _mentions_token(text: str) -> bool:
    decoded, settled = _decode(text)
    return not settled or "token" in decoded.lower()


def _clean(text: str) -> str | None:
    """`text` decoded and without its tokens; None when it holds none, and
    "" when it cannot be read or cleaned."""
    decoded, settled = _decode(text)
    if not settled:
        # Still encoded after every round: it may hide one.
        return ""
    if not _TOKEN.search(decoded):
        return None
    cleaned = _TOKEN_PATH.sub("pluginfile.php/", decoded)
    cleaned = _TOKEN_PARAM.sub("", cleaned)
    cleaned = _EMPTY_PARAMS.sub(lambda m: m.group(1) or m.group(2) or "", cleaned)
    if _TOKEN.search(cleaned):
        return ""
    return _UNSAFE.sub(lambda m: quote(m.group(0)), cleaned)


def _scrub_tag(text: str, start: int, end: int, values) -> str:
    """A start tag with each value scrubbed. A token in what lies around its
    values, the tag's name or an attribute's, takes the whole tag.

    The gaps are cut where the scan found each name, so reading them is
    linear however long a name or a run of whitespace is."""
    gaps, at = [], start
    for name, name_start, _value_start, value_end in values:
        gaps.append(text[at:name_start])
        gaps.append(name)
        at = value_end
    gaps.append(text[at:end])
    if any(_TOKEN.search(_decode(gap)[0]) for gap in gaps):
        return ""
    out, at = [], start
    for name, _name_start, value_start, value_end in values:
        out.append(text[at:value_start])
        if _decode(name)[0].lower().endswith("token"):
            # An attribute named for a token: its value is one.
            out.append('""')
        else:
            out.append(_scrub_value(text[value_start:value_end]))
        at = value_end
    out.append(text[at:end])
    return "".join(out)


def _scrub_value(value: str) -> str:
    """An attribute value: as it was, or cleaned and in double quotes."""
    quote_mark = value[:1]
    quoted = quote_mark in ("'", '"')
    inner = value[1:-1] if quoted and value.endswith(quote_mark) and len(value) > 1 else (
        value[1:] if quoted else value
    )
    cleaned = _clean(inner)
    if cleaned is None:
        return value
    escaped = html.escape(cleaned, quote=True)
    return f'"{escaped}"' if quoted or not escaped else escaped


def _text_edits(text: str, tags: list) -> list[tuple[int, int, str]]:
    """The text as a browser shows it, the pieces between tags joined, read
    in runs: each run that holds a token is replaced, from its first
    character to its last, markup inside it included."""
    joined, starts, origins, length, at = [], [], [], 0, 0
    for start, end, _values in [*tags, (len(text), len(text), None)]:
        if start > at:
            starts.append(length)
            origins.append(at)
            joined.append(text[at:start])
            length += start - at
        at = end

    def original(index: int) -> int:
        piece = bisect_right(starts, index) - 1
        return origins[piece] + index - starts[piece]

    edits = []
    for run in _TEXT_RUN.finditer("".join(joined)):
        cleaned = _clean(run.group(0))
        if cleaned is not None:
            edits.append(
                (
                    original(run.start()),
                    original(run.end() - 1) + 1,
                    html.escape(cleaned, quote=False),
                )
            )
    return edits


def _apply(text: str, edits: list[tuple[int, int, str]]) -> str:
    """`text` with each edit's span replaced; a tag's edit inside a replaced
    run goes with the run."""
    out, at = [], 0
    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], -edit[1])):
        if start < at:
            continue
        out.append(text[at:start])
        out.append(replacement)
        at = end
    out.append(text[at:])
    return "".join(out)
