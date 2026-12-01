"""APScheduler job handlers for the bulletin pipeline.

Three independent jobs so a stall in one doesn't starve the others:

* `scrape_job` — GETs the list page, UPSERTs rows, bumps last_seen_at,
  and marks disappeared rows `is_deleted` once they've missed N cycles.
* `process_job` — drains `processing_state = pending` rows: fetches the
  detail page, runs dedup, and calls the LLM to classify. Respects
  `bulletin_max_process_attempts`.
* `dispatch_job` — fan-out via `dispatcher.dispatch_pending_bulletins`.

Each handler is idempotent — the scheduler can re-enter the job without
re-notifying devices (the unique index + `notified_at` stamp do the work).
"""

from __future__ import annotations

import asyncio
import ssl
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from functools import cache, partial
from pathlib import Path

import certifi
import httpx
import structlog
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.bulletins.dedup import (
    SCRAPED_SOURCE,
    attach_body_and_dedup,
    upsert_list_rows,
)
from server.bulletins.detail import fetch_detail
from server.bulletins.dispatcher import dispatch_pending_bulletins
from server.bulletins.llm.base import LLMError, LLMProvider
from server.bulletins.models import Bulletin, BulletinProcessingState
from server.bulletins.scraper import fetch_list
from server.config import Settings
from server.db import delete_in_batches
from server.metrics import observe_bulletin_scrape
from server.trends import count_school
from server.push.router import PushRouter
from server.sync.models import BulletinUserMatch
from server.tls_chain import (
    AIA_FETCH_DEADLINE_SECONDS,
    INCOMPLETE_CHAIN_CODES,
    IssuerFetch,
    fetch_issuer,
    missing_intermediates,
    trust_context,
    verify_code,
)
from server.tls_pins.targets import resolve as resolve_public

logger = structlog.get_logger(__name__)

HttpClientFactory = Callable[[], httpx.AsyncClient]


# The intermediates NTUST's certificates are issued from, which its servers
# may leave out of the chain they send. Their roots are in certifi.
NTUST_INTERMEDIATES = Path(__file__).with_name("ntust_intermediates.pem")


def resolve_bulletin_verify(
    settings: Settings | None = None,
    *,
    cafile: str = certifi.where(),
    intermediates: Path = NTUST_INTERMEDIATES,
) -> ssl.SSLContext:
    """The context bulletin fetches verify with: certifi's roots, with NTUST's
    intermediates and the operator's `bulletin_ca_bundle` in the store, where
    an intermediate never becomes an anchor (`trust_context`)."""
    s = settings or Settings()
    ctx = trust_context(cafile)
    ctx.load_verify_locations(cafile=intermediates)
    if s.bulletin_ca_bundle is not None:
        ctx.load_verify_locations(cafile=s.bulletin_ca_bundle)
    return ctx


class AiaTransport(httpx.AsyncBaseTransport):
    """Sends over `context`, and a chain that stops short of a root, as a
    renewal under an intermediate not bundled would, is completed through
    AIA as server/links/checker.py does: the intermediates join the store,
    never as anchors, stay there for later requests, and the request is sent
    once more."""

    def __init__(
        self,
        context: ssl.SSLContext,
        *,
        resolve: Callable[[str, int], list[tuple[str, int]]] = resolve_public,
        fetch: IssuerFetch | None = None,
    ) -> None:
        self._context = context
        self._transport = httpx.AsyncHTTPTransport(verify=context)
        self._resolve = resolve
        self._fetch = fetch

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            return await self._transport.handle_async_request(request)
        except httpx.ConnectError as exc:
            if verify_code(exc) not in INCOMPLETE_CHAIN_CODES:
                raise
            extra = await asyncio.to_thread(self._missing_intermediates, request.url)
            if not extra:
                raise
        for der in extra:
            self._context.load_verify_locations(cadata=der)
        return await self._transport.handle_async_request(request)

    def _missing_intermediates(self, url: httpx.URL) -> list[bytes]:
        # One deadline for the chain read and every issuer download together.
        deadline = time.monotonic() + AIA_FETCH_DEADLINE_SECONDS
        fetch = self._fetch or partial(fetch_issuer, deadline=deadline)
        try:
            addresses = self._resolve(url.host, url.port or 443)
            return missing_intermediates(url.host, addresses, fetch, deadline)
        except (OSError, ValueError):
            return []

    async def aclose(self) -> None:
        await self._transport.aclose()


@cache
def _default_context() -> ssl.SSLContext:
    return resolve_bulletin_verify()


def default_http_client_factory() -> httpx.AsyncClient:
    """Each job call builds its own client — simpler than juggling an app-
    wide pool for calls that only happen every minute or so."""
    return httpx.AsyncClient(
        transport=AiaTransport(_default_context()),
        follow_redirects=True,
        headers={"User-Agent": "TigerDuckBulletinBot/0.1"},
    )


async def scrape_job(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    http_client_factory: HttpClientFactory = default_http_client_factory,
    now: datetime | None = None,
) -> int:
    """Fetch the list page and reconcile with DB. Returns #inserted."""
    ts = now or datetime.now(timezone.utc)
    async with http_client_factory() as client:
        try:
            rows = await fetch_list(settings.bulletin_list_url, client)
        except httpx.HTTPError as exc:
            count_school("bulletins", False)
            # Raised on, so the scheduler counts the run as failed; with no rows
            # read, td-bulletin-scrape-empty fires within the hour.
            logger.error(
                "bulletins.scrape_job.fetch_failed",
                url=settings.bulletin_list_url,
                error=f"{type(exc).__name__}: {exc}"[:300],
            )
            raise

    count_school("bulletins", True)
    async with session_factory() as session:
        outcome = await upsert_list_rows(session, rows, now=ts)
        await _mark_stale_deleted(session, settings, ts)
        await session.commit()
    # Only once the rows are stored: a scrape whose write failed and rolled
    # back hasn't worked, however well the page parsed.
    observe_bulletin_scrape(len(rows))

    logger.info(
        "bulletins.scrape_job.done",
        inserted=len(outcome.inserted_ids),
        refreshed=outcome.refreshed_count,
    )
    return len(outcome.inserted_ids)


async def _mark_stale_deleted(
    session: AsyncSession, settings: Settings, ts: datetime
) -> int:
    """Flip scraped rows missing from the last N scrape cycles to is_deleted.

    We only mark — we don't notify devices about deletions (the in-app
    list just hides them). Re-appearance later bumps last_seen_at and the
    flag stays `true`, which is fine because the front page ranking is what
    the user actually cares about.
    """
    threshold = ts - timedelta(
        seconds=settings.bulletin_scrape_interval_seconds
        * settings.bulletin_stale_cycles
    )
    result = await session.execute(
        update(Bulletin)
        .where(
            Bulletin.source == SCRAPED_SOURCE,
            Bulletin.is_deleted.is_(False),
            Bulletin.last_seen_at < threshold,
        )
        .values(is_deleted=True)
    )
    return result.rowcount or 0


def claimable_bulletins(max_attempts: int) -> tuple[ColumnElement[bool], ...]:
    """The bulletins `claim_pending_bulletins` takes: pending, under the
    attempt limit and not deleted."""
    return (
        Bulletin.processing_state == BulletinProcessingState.pending.value,
        Bulletin.processing_attempts < max_attempts,
        Bulletin.is_deleted.is_(False),
    )


async def claim_pending_bulletins(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    max_attempts: int,
    limit: int,
) -> list[Bulletin]:
    """Atomically reserve up to `limit` pending bulletins for processing.

    Two workers running in parallel (e.g. the scheduler's `process_job` and
    the one-shot backfill script) must not pick the same row — without this
    they would both hit the LLM with the same payload and race on the final
    state update. We use SELECT ... FOR UPDATE SKIP LOCKED inside a single
    transaction, increment `processing_attempts`, and commit; any other
    worker running the same SELECT concurrently just skips the locked ids.

    The attempts bump here is the AUTHORITATIVE place — downstream success
    and failure paths no longer re-increment, they only transition state.
    That way an exhausted bulletin is defined precisely as
    `processing_attempts >= max_attempts` at the moment of finalization.
    """
    async with session_factory() as session:
        claim_ids = (
            await session.execute(
                select(Bulletin.id)
                .where(*claimable_bulletins(max_attempts))
                .order_by(Bulletin.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()

        if not claim_ids:
            return []

        await session.execute(
            update(Bulletin)
            .where(Bulletin.id.in_(claim_ids))
            .values(processing_attempts=Bulletin.processing_attempts + 1)
        )
        claimed = (
            await session.execute(
                select(Bulletin)
                .where(Bulletin.id.in_(claim_ids))
                .order_by(Bulletin.id)
            )
        ).scalars().all()
        await session.commit()

    return list(claimed)


async def process_job(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    llm: LLMProvider,
    *,
    http_client_factory: HttpClientFactory = default_http_client_factory,
    batch_limit: int = 10,
) -> int:
    """Drain up to `batch_limit` pending bulletins through detail + LLM."""
    claimed = await claim_pending_bulletins(
        session_factory,
        max_attempts=settings.bulletin_max_process_attempts,
        limit=batch_limit,
    )
    if not claimed:
        return 0

    processed = 0
    async with http_client_factory() as http_client:
        for bul in claimed:
            try:
                await _process_one(session_factory, settings, llm, http_client, bul.id)
                processed += 1
            except Exception as exc:  # noqa: BLE001 — top-level job guard
                logger.exception(
                    "bulletins.process_job.unhandled",
                    bulletin_id=bul.id,
                    error=str(exc)[:200],
                )

    logger.info("bulletins.process_job.done", processed=processed)
    return processed


async def _process_one(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    llm: LLMProvider,
    http_client: httpx.AsyncClient,
    bulletin_id: int,
) -> None:
    async with session_factory() as session:
        bulletin = await session.get(Bulletin, bulletin_id)
        if bulletin is None:
            return
        source_url = bulletin.source_url
        title = bulletin.title
        raw_publisher = bulletin.raw_publisher or ""

    try:
        detail = await fetch_detail(source_url, http_client)
    except httpx.HTTPError as exc:
        await _mark_failed(session_factory, settings, bulletin_id, f"detail fetch: {exc}")
        return

    if detail is None:
        await _mark_failed(session_factory, settings, bulletin_id, "trafilatura empty extract")
        return

    # First: persist body_md + dedup against existing content_hash.
    async with session_factory() as session:
        is_repost = await attach_body_and_dedup(session, bulletin_id, detail.body_md)
        await session.commit()
        if is_repost:
            return

    # Then: LLM classify.
    try:
        meta = await llm.classify(
            title=title,
            raw_publisher=raw_publisher,
            body_md=detail.body_md,
        )
    except LLMError as exc:
        await _mark_failed(session_factory, settings, bulletin_id, f"llm: {exc}")
        return

    async with session_factory() as session:
        await session.execute(
            update(Bulletin)
            .where(Bulletin.id == bulletin_id)
            .values(
                canonical_org=meta.canonical_org.value,
                content_tags=[t.value for t in meta.content_tags],
                title_clean=meta.title or None,
                summary=meta.summary,
                body_clean=meta.body_clean,
                importance=meta.importance.value,
                processing_state=BulletinProcessingState.processed.value,
                processing_error=None,
                # processing_attempts already bumped at claim time
            )
        )
        await session.commit()


async def _mark_failed(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    bulletin_id: int,
    reason: str,
) -> None:
    """Mark a claimed bulletin as failed.

    processing_attempts has already been bumped at claim time; here we only
    decide whether to keep the row in `pending` (will retry next tick) or
    flip to `failed` (exhausted the attempt budget).
    """
    async with session_factory() as session:
        bul = await session.get(Bulletin, bulletin_id)
        if bul is None:
            return
        stays_pending = bul.processing_attempts < settings.bulletin_max_process_attempts
        state = (
            BulletinProcessingState.pending.value
            if stays_pending
            else BulletinProcessingState.failed.value
        )
        await session.execute(
            update(Bulletin)
            .where(Bulletin.id == bulletin_id)
            .values(
                processing_state=state,
                processing_error=reason[:500],
                # processing_attempts already bumped at claim time
            )
        )
        await session.commit()
    logger.warning(
        "bulletins.process_job.marked_failed", bulletin_id=bulletin_id, reason=reason
    )


# Serializes the periodic dispatch tick against the immediate kick fired
# from `POST /custom-push` (record path). Single-process backend, so a
# module-level Lock is sufficient — see custom_push_dispatcher for the
# same pattern and rationale.
_dispatch_job_lock = asyncio.Lock()


async def dispatch_job(
    session_factory: async_sessionmaker[AsyncSession],
    router: PushRouter,
    settings: Settings,
) -> None:
    async with _dispatch_job_lock:
        await dispatch_pending_bulletins(session_factory, router, settings)


async def retention_job(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    """Prune bulletins that fell off the source list and are now older than
    `bulletin_retention_days`, and user matches older than
    `bulletin_match_retention_days`. A bulletin's `bulletin_dispatches` and
    matches cascade-delete via FK.

    Only rows with `is_deleted=true` are eligible — anything still visible
    on the bulletin board keeps refreshing its `last_seen_at` through the
    scrape job and therefore never falls past the cutoff here.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=settings.bulletin_retention_days)
    match_cutoff = now - timedelta(days=settings.bulletin_match_retention_days)
    deleted, stopped_early = await delete_in_batches(
        session_factory,
        Bulletin,
        Bulletin.is_deleted.is_(True),
        Bulletin.last_seen_at < cutoff,
    )
    matches = 0
    if not stopped_early:
        matches, stopped_early = await delete_in_batches(
            session_factory, BulletinUserMatch, BulletinUserMatch.matched_at < match_cutoff
        )
    logger.info(
        "bulletins.retention_job.done",
        deleted=deleted,
        matches=matches,
        stopped_early=stopped_early,
        cutoff=cutoff.isoformat(),
        retention_days=settings.bulletin_retention_days,
        match_retention_days=settings.bulletin_match_retention_days,
    )
    return deleted + matches
