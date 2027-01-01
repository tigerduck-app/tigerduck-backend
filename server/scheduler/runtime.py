"""AsyncIOScheduler lifecycle tied to FastAPI's lifespan.

One scheduler per app instance. `max_instances=1` and `coalesce=True` on
the tick job prevent overlapping runs when a tick occasionally takes
longer than the interval — better to skip than double-send.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.academic_calendar.school_events import refresh_school_events
from server.admin_audit import prune_admin_audit_log
from server.app_home.testflight import BetaBuilds
from server.auth.retention import (
    prune_crash_reports,
    prune_device_history,
    prune_expired_sessions,
    prune_timeline_records,
)
from server.auth.models import CRASH_RETENTION_DAYS, RECORD_RETENTION_DAYS
from server.auth.retirement import retire_dead_devices
from server.bulletins import jobs as bulletin_jobs
from server.bulletins.llm.base import LLMProvider
from server.bulletins.user_dispatch import dispatch_user_bulletins
from server.bulletins.llm.openai_compat import OpenAICompatibleProvider, llm_options
from server.config import Settings
from server.course_announcements.extractor import TICK, build_extractor, run_extraction_tick
from server.course_announcements.items import mark_past_items
from server.course_announcements.poller import build_poller, run_poll_tick
from server.course_announcements.retention import clear_announcement_text
from server.course_catalog.refresh import refresh_course_catalog
from server.course_evaluations.models import REPORT_RETENTION_DAYS
from server.links.checker import run_link_checks
from server.metrics import instrument_scheduler
from server.push.router import PushRouter
from server.push.pipeline import PushPipelineWorker, run_push_tick
from server.push.retention import prune_terminal_push_jobs
from server.push.reminders import scan_assignment_reminders, wake_at_due_times
from server.push.session_reauth import scan_sessionless_devices
from server.sync.retention import purge_expired_changelog
from server.syncjobs.executor import SyncWorker, run_sync_tick
from server.syncjobs.retention import prune_sync_history
from server.db import session_scope
from server.retention_runs import run_recorded
from server.pen_pals.retention import RETENTION_DAYS as PEN_PAL_RETENTION_DAYS
from server.pen_pals.retention import prune_pen_pals
from server.trends import SCHOOL_RETENTION, count_daily_trends, flush_school_counts, prune_school_checks
from server.tls_pins.document import PinSigner, ensure_current_document
from server.tls_pins.watcher import run_pin_watch


logger = structlog.get_logger(__name__)

# The nightly purges by job id, in the order they run.
RETENTION_PURGES = (
    ("bulletin_retention", bulletin_jobs.retention_job),
    ("sync_changelog_retention", purge_expired_changelog),
    ("push_job_retention", prune_terminal_push_jobs),
    ("admin_audit_retention", prune_admin_audit_log),
    ("sync_history_retention", prune_sync_history),
    ("auth_session_retention", prune_expired_sessions),
    ("device_history_retention", prune_device_history),
    ("announcement_text_retention", clear_announcement_text),
    ("timeline_record_retention", prune_timeline_records),
    ("crash_report_retention", prune_crash_reports),
    ("school_check_retention", prune_school_checks),
    ("pen_pal_code_retention", prune_pen_pals),
)

# Each purge's window, recorded with what it deleted for the portal; a purge of
# several tables records the shortest, so nothing is kept less than it shows.
RETENTION_DAYS = {
    "bulletin_retention": lambda s: s.bulletin_retention_days,
    "sync_changelog_retention": lambda s: s.sync_changelog_retention_days,
    "push_job_retention": lambda s: s.push_job_retention_days,
    "admin_audit_retention": lambda s: s.admin_audit_retention_days,
    "sync_history_retention": lambda s: min(
        s.sync_history_retention_days, s.sync_log_retention_days
    ),
    "auth_session_retention": lambda s: s.auth_session_retention_days,
    "device_history_retention": lambda s: min(
        s.device_active_day_retention_days, s.version_report_retention_days, s.push_token_retention_days,
        s.retired_device_retention_days, s.user_activity_retention_days,
    ),
    "announcement_text_retention": lambda s: s.announcement_text_retention_days,
    "timeline_record_retention": lambda s: min(RECORD_RETENTION_DAYS.values()),
    "crash_report_retention": lambda s: min(CRASH_RETENTION_DAYS, REPORT_RETENTION_DAYS),
    "school_check_retention": lambda s: SCHOOL_RETENTION.days,
    "pen_pal_code_retention": lambda s: PEN_PAL_RETENTION_DAYS,
}
assert set(RETENTION_DAYS) == {job_id for job_id, _ in RETENTION_PURGES}


async def run_purge(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings, job_id: str, purge
) -> int:
    days = RETENTION_DAYS.get(job_id)
    return await run_recorded(session_factory, settings, job_id, purge, days(settings) if days else None)


async def run_retention_purges(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    """Every purge once. A restored dump brings back the rows they removed, so
    the backend starts them as it starts, in the background. One that fails
    is logged and left to its nightly run, as the scheduler does."""
    for job_id, purge in RETENTION_PURGES:
        try:
            await run_purge(session_factory, settings, job_id, purge)
        except Exception:
            logger.exception("retention.startup_failed", job_id=job_id)


def build_llm_provider(settings: Settings) -> LLMProvider:
    return OpenAICompatibleProvider(**llm_options(settings))


def build_scheduler(
    session_factory: async_sessionmaker[AsyncSession],
    router: PushRouter,
    settings: Settings,
    *,
    llm: LLMProvider | None = None,
    sync_worker: SyncWorker | None = None,
    push_worker: PushPipelineWorker | None = None,
    tls_pin_signer: PinSigner | None = None,
    testflight_builds: BetaBuilds | None = None,
) -> AsyncIOScheduler:
    """Wire APScheduler with the TigerDuck jobs:

    * `bulletin_scrape` — fetch NTUST bulletin list every 10 min.
    * `bulletin_process` — drain pending bulletins through the LLM every 60s.
    * `bulletin_dispatch` — fan out alert pushes every 60s.
    * The retention jobs, daily from 03:00 Taipei, five minutes apart:
      `bulletin_retention` prunes aged-out soft-deleted bulletins and user
      matches, `sync_changelog_retention` aged changelog entries,
      `push_job_retention` terminal push_jobs (+ cascade deliveries),
      `admin_audit_retention` portal audit rows, `sync_history_retention`
      the sync log and finished sync runs, `auth_session_retention` sessions
      past their expiry and replaced ones, `device_history_retention` device active days, the
      app version reports, retired devices and push tokens no longer active,
      `announcement_text_retention` clears the text of course
      announcements of terms long over, and `timeline_record_retention`
      the Student page's records (`RECORD_RETENTION_DAYS`),
      `crash_report_retention` crash reports past a year and course
      evaluation reports past 90 days, and
      `school_check_retention` the 15-minute school request counts past 90
      days, and `pen_pal_code_retention` pairing codes a day after they
      expired; each after its
      window in server/config.py or there.
    * `device_retirement` — deregister the devices that are gone, daily at
      04:00 Taipei.
    * `sync_jobs_tick` — server-side academic sync executor every 30s
      (only when a `sync_worker` is provided, i.e. credential keys exist).
    * `course_announcement_poll` — poll the course news forums that are due
      and classify what is stored, every minute (only with a `sync_worker`,
      whose tokens and budget it shares, and an
      `announcement_classifier_url`).
    * `course_announcement_extract` — send queued course announcements to
      the LLM one at a time every minute, for up to 45s, while no bulletin
      waits for it (only with an `announcement_classifier_url`).
    * `course_announcement_past` — mark past the course announcement items
      whose days have all passed, daily at 00:05 Taipei (likewise).
    * `push_pipeline_tick` — user push_jobs delivery pipeline every 5s
      (only when a `push_worker` is provided).
    * `assignment_due_wake` — a sync trigger to the users sent an assignment
      reminder whose due time has just passed, every 30s (only with a
      `push_worker`, and not at all with its interval set to 0).
    * `session_reauth_scan` — ask devices left without a session to sign in
      again every 10 min (only with a `push_worker`, which delivers it, and
      not at all with its interval set to 0).
    * `tls_pin_watch` — check every monitored host's TLS chain hourly,
      first a minute after start (not at all with its interval set to 0).
    * `tls_pin_resign` — sign the pin document again when 7 days are left,
      checked hourly whatever the watcher's interval (only with a key).
    * `link_check` — export each link's alert state and check the links due a
      check, every minute and once at startup (not at all with its interval
      set to 0).
    * `course_catalog_refresh` — fetch the course catalog from NTUST every
      `course_catalog_refresh_interval_minutes`, first one interval after
      start (not at all with it set to 0).
    * `school_events_refresh` — read the school's published calendar every
      `school_events_refresh_interval_minutes`, first at startup (not at all
      with it set to 0).
    * `testflight_refresh` — read the newest TestFlight builds from App Store
      Connect every `testflight_refresh_interval_minutes`, first at startup
      (only with its key).

    Passing `llm=None` (the default) builds the real OpenAI-compatible
    provider; tests inject `RecordingProvider` to stay offline.
    """
    scheduler = AsyncIOScheduler(timezone="UTC")
    llm_provider = llm if llm is not None else build_llm_provider(settings)

    async def bulletin_scrape() -> None:
        await bulletin_jobs.scrape_job(session_factory, settings)

    async def bulletin_process() -> None:
        await bulletin_jobs.process_job(session_factory, settings, llm_provider)

    async def bulletin_dispatch() -> None:
        await bulletin_jobs.dispatch_job(session_factory, router, settings)

    async def device_retirement() -> None:
        await retire_dead_devices(session_factory)

    scheduler.add_job(
        bulletin_scrape,
        trigger=IntervalTrigger(seconds=settings.bulletin_scrape_interval_seconds),
        id="bulletin_scrape",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )
    scheduler.add_job(
        bulletin_process,
        trigger=IntervalTrigger(seconds=settings.bulletin_process_interval_seconds),
        id="bulletin_process",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )
    scheduler.add_job(
        bulletin_dispatch,
        trigger=IntervalTrigger(seconds=settings.bulletin_dispatch_interval_seconds),
        id="bulletin_dispatch",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )
    scheduler.add_job(
        device_retirement,
        # A wall-clock time, so a deploy cannot keep putting the run off a day;
        # before the host's 04:30 backup (deploy/launchd/ai.tigerduck.backup.plist).
        trigger=CronTrigger(hour=4, timezone="Asia/Taipei"),
        id="device_retirement",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    # After midnight, before the purges at 03:00 prune what it counts.
    scheduler.add_job(
        count_daily_trends,
        args=(session_factory, settings),
        trigger=CronTrigger(hour=0, minute=30, timezone="Asia/Taipei"),
        id="daily_trends",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        flush_school_counts,
        args=(session_factory, settings),
        trigger=IntervalTrigger(minutes=1),
        id="school_counts_flush",
        max_instances=1,
        coalesce=True,
    )
    # Wall-clock, as device_retirement: an interval restarts at every deploy.
    # Apart, so the purges do not all take a connection of the pool at once.
    for order, (job_id, purge) in enumerate(RETENTION_PURGES):
        scheduler.add_job(
            run_purge,
            args=(session_factory, settings, job_id, purge),
            trigger=CronTrigger(hour=3, minute=5 * order, timezone="Asia/Taipei"),
            id=job_id,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
    if sync_worker is not None:

        async def sync_jobs_tick() -> None:
            await run_sync_tick(sync_worker)

        scheduler.add_job(
            sync_jobs_tick,
            trigger=IntervalTrigger(seconds=settings.sync_job_tick_seconds),
            id="sync_jobs_tick",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
        )
        if settings.announcement_classifier_url:
            poller = build_poller(settings, sync_worker)

            async def course_announcement_poll() -> None:
                await run_poll_tick(poller)

            scheduler.add_job(
                course_announcement_poll,
                trigger=IntervalTrigger(minutes=1),
                id="course_announcement_poll",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=30,
            )
    if settings.announcement_classifier_url:
        extractor = build_extractor(settings, session_factory)

        async def course_announcement_extract() -> None:
            await run_extraction_tick(extractor)

        scheduler.add_job(
            course_announcement_extract,
            trigger=IntervalTrigger(seconds=TICK.total_seconds()),
            id="course_announcement_extract",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
        )

        async def course_announcement_past() -> None:
            await mark_past_items(session_factory, datetime.now(UTC))

        scheduler.add_job(
            course_announcement_past,
            # Just after midnight in Taipei, when the day's items become past.
            trigger=CronTrigger(hour=0, minute=5, timezone="Asia/Taipei"),
            id="course_announcement_past",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
    if push_worker is not None:

        async def push_pipeline_tick() -> None:
            await run_push_tick(push_worker)

        async def assignment_reminder_scan() -> None:
            await scan_assignment_reminders(session_factory, settings)

        async def assignment_due_wake() -> None:
            await wake_at_due_times(session_factory)

        async def bulletin_user_dispatch() -> None:
            await dispatch_user_bulletins(session_factory, settings)

        async def session_reauth_scan() -> None:
            await scan_sessionless_devices(session_factory, settings)

        scheduler.add_job(
            push_pipeline_tick,
            trigger=IntervalTrigger(seconds=settings.push_pipeline_tick_seconds),
            id="push_pipeline_tick",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
        )
        scheduler.add_job(
            assignment_reminder_scan,
            trigger=IntervalTrigger(
                seconds=settings.assignment_reminder_scan_interval_seconds
            ),
            id="assignment_reminder_scan",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )
        if settings.assignment_due_wake_interval_seconds > 0:
            scheduler.add_job(
                assignment_due_wake,
                trigger=IntervalTrigger(
                    seconds=settings.assignment_due_wake_interval_seconds
                ),
                id="assignment_due_wake",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=30,
            )
        scheduler.add_job(
            bulletin_user_dispatch,
            trigger=IntervalTrigger(
                seconds=settings.bulletin_user_dispatch_interval_seconds
            ),
            id="bulletin_user_dispatch",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
        )
        if settings.session_reauth_scan_interval_seconds > 0:
            scheduler.add_job(
                session_reauth_scan,
                trigger=IntervalTrigger(
                    seconds=settings.session_reauth_scan_interval_seconds
                ),
                id="session_reauth_scan",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=60,
            )
    if settings.tls_pin_watch_interval_seconds > 0:

        async def tls_pin_watch() -> None:
            await run_pin_watch(
                session_factory,
                tls_pin_signer,
                timeout=settings.tls_pin_watch_timeout_seconds,
            )

        scheduler.add_job(
            tls_pin_watch,
            trigger=IntervalTrigger(seconds=settings.tls_pin_watch_interval_seconds),
            id="tls_pin_watch",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
            # A deploy would otherwise leave the chain gauges empty for an hour.
            next_run_time=datetime.now(UTC) + timedelta(minutes=1),
        )
    if tls_pin_signer is not None:

        async def tls_pin_resign() -> None:
            async with session_scope(session_factory) as session:
                await ensure_current_document(session, tls_pin_signer)

        scheduler.add_job(
            tls_pin_resign,
            trigger=IntervalTrigger(hours=1),
            id="tls_pin_resign",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
    if settings.link_check_tick_seconds > 0:

        async def link_check() -> None:
            await run_link_checks(session_factory, settings)

        scheduler.add_job(
            link_check,
            trigger=IntervalTrigger(seconds=settings.link_check_tick_seconds),
            id="link_check",
            # At startup, so the exported alert state survives a restart.
            next_run_time=datetime.now(UTC),
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )
    if settings.course_catalog_refresh_interval_minutes > 0:

        async def course_catalog_refresh() -> None:
            await refresh_course_catalog(session_factory)

        scheduler.add_job(
            course_catalog_refresh,
            trigger=IntervalTrigger(minutes=settings.course_catalog_refresh_interval_minutes),
            id="course_catalog_refresh",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
    if settings.school_events_refresh_interval_minutes > 0:

        async def school_events_refresh() -> None:
            await refresh_school_events(session_factory, settings)

        scheduler.add_job(
            school_events_refresh,
            trigger=IntervalTrigger(minutes=settings.school_events_refresh_interval_minutes),
            id="school_events_refresh",
            next_run_time=datetime.now(UTC),
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
    if testflight_builds is not None:
        scheduler.add_job(
            testflight_builds.refresh,
            trigger=IntervalTrigger(minutes=settings.testflight_refresh_interval_minutes),
            id="testflight_refresh",
            next_run_time=datetime.now(UTC),
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
    # After every add_job, so each job's series start at zero.
    instrument_scheduler(scheduler)
    return scheduler
