"""Conditional GET for the routes that send an ETag."""

from __future__ import annotations


def not_modified(if_none_match: str | None, etag: str) -> bool:
    """Whether `If-None-Match` names `etag` or is `*`. Compared weakly, as
    RFC 9110 section 13.1.2 has it, since a proxy that recompresses a body
    weakens its tag."""
    tags = {tag.strip().removeprefix("W/") for tag in (if_none_match or "").split(",")}
    return etag.removeprefix("W/") in tags or "*" in tags
