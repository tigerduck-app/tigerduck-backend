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
URL parser drops, are dropped too.

Each attribute value of a tag is read whole, as an HTML parser delimits it
(quoted, single-quoted or bare), so a quote inside a value cannot cut a
token from its name. Text between tags is read in runs between spaces and
angle brackets. Only a value or a run that holds a token is written again;
the rest stays byte for byte.
"""

from __future__ import annotations

import html
import re
from urllib.parse import quote, unquote

# Each round that changes a text shortens it. Legitimate text settles in one
# or two; one still changing after these many is dropped.
_ROUNDS = 32
# A start tag, as a browser reads it, and each attribute value in it. A bare
# value runs to whitespace or `>`: a browser takes a quote, `=` or `<` into
# it as it goes.
_ATTRIBUTE = r"""[\s/]+[^\s/>=]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?"""
_TAG = re.compile(rf"<[A-Za-z][^\s/>]*(?:{_ATTRIBUTE})*[\s/]*>")
_VALUE = re.compile(r"""(=\s*)("[^"]*"|'[^']*'|[^\s>]+)""")
# Text between tags: runs between spaces and angle brackets. A tab or a line
# break stays inside a run, as a URL parser would drop it.
_TEXT_RUN = re.compile(r"[^ \f\v<>]+")
# What a URL parser drops wherever it stands.
_URL_IGNORED = re.compile(r"[\t\n\r]")
# A name ending in `token` and its value, with no separator needed before
# it. Whitespace that decoding brings in stays part of the name or the value,
# which runs to the next separator: a CSS `url(...)` or a srcset after it in
# the same value goes too.
_TOKEN_PARAM = re.compile(r"[^?&;#=]*token[\s\x00-\x1f]*=[^&;#]*", re.IGNORECASE)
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
    if not text or not _mentions_token(text):
        return text
    out, at = [], 0
    for tag in _TAG.finditer(text):
        out.append(_scrub_text(text[at : tag.start()]))
        out.append(_VALUE.sub(_scrub_value, tag.group(0)))
        at = tag.end()
    out.append(_scrub_text(text[at:]))
    return "".join(out)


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


def _scrub_value(match: re.Match[str]) -> str:
    """An attribute value, its quotes as they were."""
    equals, value = match.group(1), match.group(2)
    quoted = value[:1] in ("'", '"')
    cleaned = _clean(value[1:-1] if quoted else value)
    if cleaned is None:
        return match.group(0)
    escaped = html.escape(cleaned, quote=True)
    return f'{equals}"{escaped}"' if quoted or not escaped else f"{equals}{escaped}"


def _scrub_text(text: str) -> str:
    def run(match: re.Match[str]) -> str:
        cleaned = _clean(match.group(0))
        return match.group(0) if cleaned is None else html.escape(cleaned, quote=False)

    return _TEXT_RUN.sub(run, text)
