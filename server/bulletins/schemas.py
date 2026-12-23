"""Pydantic request/response models for the bulletin HTTP API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from server.bulletins.taxonomy import CanonicalOrg, ContentTag


class OrgLabel(BaseModel):
    id: CanonicalOrg
    label: str


class TagLabel(BaseModel):
    id: ContentTag
    label: str


class TaxonomyResponse(BaseModel):
    """Self-describing taxonomy so the iOS UI stays aligned with the server
    enum set. `default_tags` is the conservative set the client should
    preload on first launch."""

    orgs: list[OrgLabel]
    tags: list[TagLabel]
    default_tags: list[ContentTag]


class BulletinSummary(BaseModel):
    """Summary row for list pagination.

    `title` is the raw NTUST headline as scraped; `title_clean` is the
    LLM-normalized version (≤24 全形 chars, no decorative prefixes).
    Clients should display `title_clean` and fall back to `title` when
    the LLM hasn't run yet (legacy rows or fresh pending bulletins).
    """

    id: int
    external_id: str
    title: str
    title_clean: str | None
    canonical_org: CanonicalOrg | None
    content_tags: list[ContentTag]
    importance: Literal["low", "normal", "high"] | None
    summary: str | None
    source_url: str
    posted_at: datetime | None
    is_deleted: bool
    # Free-form tag from the bulletins table — "ntust_general" for scraped
    # rows, "manual" for portal-injected ones. The iOS app ignores this
    # field; the portal uses it to label rows in the admin list.
    source: str


class BulletinDetail(BulletinSummary):
    """Full payload including the cleaned body."""

    body_clean: str | None
    body_md: str | None
    raw_publisher: str | None


class BulletinListResponse(BaseModel):
    items: list[BulletinSummary]
    next_cursor: int | None
