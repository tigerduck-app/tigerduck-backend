"""`not_modified`, the If-None-Match comparison every ETag route uses."""

from __future__ import annotations

import pytest

from server.http_cache import not_modified


@pytest.mark.parametrize(
    ("header", "etag", "expected"),
    [
        ('W/"a1"', 'W/"a1"', True),
        ('"a1"', 'W/"a1"', True),
        ('W/"a1"', '"a1"', True),
        ('"zz", W/"a1"', 'W/"a1"', True),
        ("*", '"a1"', True),
        ('"a2"', '"a1"', False),
        (None, '"a1"', False),
        ("", '"a1"', False),
    ],
)
def test_if_none_match_is_compared_weakly(header, etag, expected):
    assert not_modified(header, etag) is expected
