"""No Moodle token in what a web session reads (docs/web-sessions.md,
section 8).

An app may upload an assignment's `intro_html` with its own token on the
Moodle file URLs in it, so its images load. A web session's `/sync/full`
serves those fields without the token; an app session's are served as
stored.

What goes: a URL query or fragment parameter whose name ends in `token`,
in any case, with its value, and the key in a `tokenpluginfile.php/<key>/`
path. They are found in any encoding: HTML character references and
percent-encoding are decoded, again and again, up to `_ROUNDS` times, and
tabs and line breaks, which a URL parser drops, are dropped too.
"""

from __future__ import annotations

import html
import re
from urllib.parse import quote, unquote

# Each round that changes a run shortens it. Legitimate text settles in one
# or two; a run still changing after these many is dropped.
_ROUNDS = 32
# What an attribute value or a bare URL in text cannot hold unencoded: the
# HTML is cut into runs between them. Not a tab or a line break: a quoted
# attribute may hold one inside a URL, which the URL parser then drops.
_RUN = re.compile(r"[^ \f\v\"'<>`]+")
# What a URL parser drops wherever it stands.
_URL_IGNORED = re.compile(r"[\t\n\r]")
# A name ending in `token` and its value, with no separator needed before
# it: a quote inside a quoted attribute starts a run in the middle of a
# query. The value ends where a CSS `url(...)` or a srcset entry does too.
_TOKEN_PARAM = re.compile(r"[^?&;#=\s]*token=[^&;#\s),]*", re.IGNORECASE)
_TOKEN_PATH = re.compile(r"tokenpluginfile\.php/[^/?#\s]*/?", re.IGNORECASE)
_TOKEN = re.compile(r"token=|tokenpluginfile\.php/", re.IGNORECASE)
# Left behind where a removed parameter was: after `?` or `#`, doubled, or
# last.
_EMPTY_PARAMS = re.compile(r"([?#])[&;]+|([&;])[&;]+|[&;]+(?=#|$)")
# Characters a decoded run may hold that would end it in the HTML.
_UNSAFE = re.compile(r"[\s`\x00-\x1f\x7f]")


def scrub_html(text: str | None) -> str | None:
    """`text` without a token, its other runs byte for byte as they were."""
    if not text or not _mentions_token(text):
        return text
    return _RUN.sub(lambda m: _scrub_run(m.group(0), escape=True), text)


def scrub_url(url: str | None) -> str | None:
    """A URL served as it is, not inside HTML, without a token."""
    if not url or not _mentions_token(url):
        return url
    return _RUN.sub(lambda m: _scrub_run(m.group(0), escape=False), url)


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


def _scrub_run(run: str, *, escape: bool) -> str:
    decoded, settled = _decode(run)
    if not settled:
        # Still encoded after every round: it may hide one.
        return ""
    if not _TOKEN.search(decoded):
        return run
    cleaned = _TOKEN_PATH.sub("pluginfile.php/", decoded)
    cleaned = _TOKEN_PARAM.sub("", cleaned)
    cleaned = _EMPTY_PARAMS.sub(lambda m: m.group(1) or m.group(2) or "", cleaned)
    if _TOKEN.search(cleaned):
        return ""
    cleaned = _UNSAFE.sub(lambda m: quote(m.group(0)), cleaned)
    return html.escape(cleaned, quote=True) if escape else cleaned
