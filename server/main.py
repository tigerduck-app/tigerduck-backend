"""FastAPI entrypoint for the push notification server."""

from __future__ import annotations

# Relax OpenSSL 3 strict cert parsing before any httpx client loads — see
# server/_ssl_compat.py for the full why.
from server import _ssl_compat  # noqa: F401, E402

import asyncio  # noqa: E402
import contextlib  # noqa: E402
import json  # noqa: E402
import socket  # noqa: E402
import time  # noqa: E402
import uuid  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402
from datetime import UTC, datetime
from typing import AsyncIterator  # noqa: E402

import httpx  # noqa: E402
import structlog  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import APIRouter, Depends, FastAPI  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from sqlalchemy import text  # noqa: E402
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware  # noqa: E402

from server.security import OptionalAdminActor, require_shared_secret  # noqa: E402
from fastapi.responses import JSONResponse, PlainTextResponse, Response  # noqa: E402

from server import __version__, api_v4, metrics
from server.admin_audit import AdminAuditLog
from server.app_home.testflight import load_beta_builds
from server.auth.crypto import CredentialCipher, CredentialCipherError
from server.auth.deletions import replay_account_deletions
from server.pen_pals.endings import replay_pen_pal_endings
from server.auth.moodle import HttpMoodleVerifier
from server.auth.rate_limit import SlidingWindowLimiter
from server.config import Settings, get_settings, require_readable_files
from server.db import build_engine, build_session_factory, session_scope
from server.i18n import require_fallback_bundle
from server.logging_setup import configure as configure_logging
from server.sync.merge import CLOCK_HEADER, to_clock
from server.system_settings import SystemSetting as _SystemSetting  # noqa: F401 — register model
# noqa: F401 — imported for the side effect of registering the tables with
# Base.metadata, which is what create_all in the test fixtures walks.
from server.academic_calendar.models import (  # noqa: F401
    AcademicHoliday as _AcademicHoliday,
    SemesterTerm as _SemesterTerm,
    UserHolidayOverride as _UserHolidayOverride,
)
from server.course_announcements import models as _course_announcement_models  # noqa: F401
from server.course_announcements import routes as course_announcement_routes
from server.push.router import build_router
from server.routes import auth as auth_routes
from server.routes import academic_calendar as academic_calendar_routes
from server.routes import bulletins_feed as bulletins_feed_routes
from server.routes import course_catalog as course_catalog_routes
from server.routes import app_builds as app_builds_routes
from server.routes import app_home as app_home_routes
from server.routes import app_icons as app_icons_routes
from server.routes import feature_flags as feature_flags_routes
from server.routes import crashes as crashes_routes
from server.routes import course_evaluations as course_evaluations_routes
from server.routes import departments as departments_routes
from server.routes import pen_pals as pen_pals_routes
from server.routes import custom_push as custom_push_routes
from server.routes import student_interventions as student_interventions_routes
from server.routes import push_check as push_check_routes
from server.routes import holiday_overrides as holiday_overrides_routes
from server.routes import links as links_routes
from server.routes import moodle_reports as moodle_reports_routes
from server.routes import bulletins_v3 as bulletins_v3_routes
from server.routes import live_activities_v3 as live_activities_v3_routes
from server.routes import schedule_v3 as schedule_v3_routes
from server.routes import settings_docs as settings_docs_routes
from server.routes import overrides as overrides_routes
from server.routes import sync as sync_routes
from server.routes.sync import applies as sync_applies
from server.routes.sync import assignments as sync_assignments
from server.routes.sync import courses as sync_courses
from server.routes.sync import snapshot as sync_snapshot
from server.routes.sync import uploads as sync_uploads
from server.routes import sync_jobs as sync_jobs_routes
from server.routes import user_devices as user_devices_routes
from server.push.pipeline import PushPipelineWorker
from server.scheduler.runtime import build_scheduler, run_retention_purges
from server.syncjobs.budget import RequestBudget
from server.syncjobs.executor import SyncWorker, default_worker_id
from server.syncjobs.moodle_client import HttpAssignmentFetcher, HttpCourseFetcher
from server.syncjobs.policies import ensure_default_policies
from server.tls_pins import routes as tls_pins_routes
from server.tls_pins.document import (
    ensure_current_document,
    load_signer,
    refresh_gauges,
)
from server.tls_pins.watcher import restore_host_gauges
from server.trends import flush_school_counts

logger = structlog.get_logger(__name__)

# How long `POST /push-tick` waits for its tick before answering that it
# is still sending. Under the portal's 30s timeout on the call.
_PUSH_TICK_WAIT_SECONDS = 20.0

# Ticks `/push-tick` started that have not ended. The loop holds only weak
# references to tasks, so one nothing else references could be collected
# mid-send.
_running_ticks: set[asyncio.Task] = set()

# Each unfinished writer of a `push.tick_result` row, and the tick it waits for.
_tick_recorders: dict[asyncio.Task, asyncio.Task] = {}


def _forget_tick(task: asyncio.Task) -> None:
    _running_ticks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.error("push.force_tick_failed", exc_info=task.exception())


def _forget_recorder(task: asyncio.Task) -> None:
    _tick_recorders.pop(task, None)
    if not task.cancelled() and task.exception() is not None:
        logger.error("push.tick_result_failed", exc_info=task.exception())


# A forced tick running longer than this is taken for hung: calls stop
# joining it and start a fresh one.
_FORCED_TICK_JOIN_LIMIT_SECONDS = 120.0

# The forced tick calls join, and when it started (monotonic).
_joinable_tick: tuple[asyncio.Task, float] | None = None


def _forced_tick(worker) -> asyncio.Task:
    """The tick `/push-tick` started that is still running, or a new one:
    repeated calls join a tick rather than pile up beside it."""
    global _joinable_tick
    if _joinable_tick is not None:
        task, started = _joinable_tick
        if (
            not task.done()
            and time.monotonic() - started < _FORCED_TICK_JOIN_LIMIT_SECONDS
        ):
            return task
    from server.push import pipeline

    task = asyncio.create_task(pipeline.run_push_tick(worker))
    _running_ticks.add(task)
    task.add_done_callback(_forget_tick)
    _joinable_tick = (task, time.monotonic())
    return task


async def _audit_tick(
    session_factory, actor: str, action: str, detail: dict
) -> None:
    async with session_scope(session_factory) as session:
        session.add(AdminAuditLog(actor=actor, action=action, detail=detail))


async def _record_tick_result(
    session_factory, tick: asyncio.Task, actor: str, operation_id: str
) -> None:
    """Records how a tick an operator forced ended, however long after the
    answer to their call, or that shutdown stopped waiting for it."""
    try:
        await asyncio.wait({tick})
    except asyncio.CancelledError:
        # `_finish_running_ticks` gave up on the tick; the row still goes.
        asyncio.current_task().uncancel()
    if not tick.done():
        outcome = {"error": "interrupted"}
    elif tick.cancelled():
        outcome = {"error": "CancelledError"}
    elif tick.exception() is not None:
        outcome = {"error": type(tick.exception()).__name__}
    else:
        outcome = {"processed": tick.result()}
    await _audit_tick(
        session_factory, actor, "push.tick_result", {"operation_id": operation_id, **outcome}
    )


# Shutdown's budget within Docker's 10s stop grace period, after which
# SIGKILL cuts it short: up to 1s for the admin listener
# (`timeout_graceful_shutdown`), 6s for ticks `/push-tick` started, 1s for
# the rows recording those still running, and about 0.5s for the metrics
# server, leaving 1.5s to close the router and the database.
_SHUTDOWN_TICK_WAIT_SECONDS = 6.0
_SHUTDOWN_RECORD_WAIT_SECONDS = 1.0


async def _finish_running_ticks(timeout: float) -> None:
    """Let ticks `/push-tick` started finish before shutdown closes the
    router and database they send through. A delivery cut off mid-send
    leaves its job in `processing` until stale recovery, minutes later.
    One still running after `timeout` is recorded as interrupted."""
    if _running_ticks:
        await asyncio.wait(set(_running_ticks), timeout=timeout)
    for recorder, tick in list(_tick_recorders.items()):
        if not tick.done():
            recorder.cancel()
    if _tick_recorders:
        await asyncio.wait(set(_tick_recorders), timeout=_SHUTDOWN_RECORD_WAIT_SECONDS)


# Also bounds the wait for a pool connection, so an exhausted pool reads as not ready.
_READY_DB_TIMEOUT_SECONDS = 2.0


async def _is_ready(app: FastAPI) -> bool:
    scheduler = getattr(app.state, "scheduler", None)
    engine = getattr(app.state, "engine", None)
    if scheduler is None or not scheduler.running or engine is None:
        return False
    try:
        async with asyncio.timeout(_READY_DB_TIMEOUT_SECONDS):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("ready.db_check_failed", error=type(exc).__name__)
        return False
    return True


class _AdminServer(uvicorn.Server):
    """Serves on the API's event loop; the API server owns the signals."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def start_admin_server(
    app: FastAPI, host: str, port: int
) -> tuple[_AdminServer, asyncio.Task] | None:
    """Serve the operator endpoints on `host`:`port`; port 0 serves nothing.

    `host` is an address or a name, as for the metrics port. A host that
    doesn't resolve or a port that cannot be bound is logged and skipped:
    the scheduled push tick and the API carry on without them.
    """
    if port == 0:
        return None
    try:
        addr = socket.gethostbyname(host)
        sock = socket.create_server((addr, port))
    except (OSError, OverflowError) as exc:
        logger.error("admin.server_failed", host=host, port=port, error=str(exc))
        return None
    # log_config=None leaves the API server's logging setup alone.
    server = _AdminServer(
        uvicorn.Config(
            app,
            lifespan="off",
            log_config=None,
            proxy_headers=False,
            timeout_graceful_shutdown=1,
        )
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    logger.info("admin.serving", host=host, addr=addr, port=port)
    return server, task


async def stop_admin_server(handle: tuple[_AdminServer, asyncio.Task] | None) -> None:
    if handle is None:
        return
    server, task = handle
    server.should_exit = True
    await asyncio.wait({task})
    if not task.cancelled() and task.exception() is not None:
        logger.error("admin.server_failed", exc_info=task.exception())


# How long startup is willing to wait for the LLM endpoint, enough for a
# server that is still loading a small model's weights.
_LLM_READY_WAIT_SECONDS = 60.0
_LLM_READY_POLL_INTERVAL = 2.0


async def _wait_for_llm(settings: Settings) -> bool:
    """Poll the LLM /models endpoint until 200 or the wait budget runs out.

    Returns True if the LLM answered in time, False otherwise.

    Intentionally NON-blocking: on failure we log a warning and let the
    server finish booting. Rationale:

    * Read endpoints (`GET /v3/bulletins/...`) don't need the LLM at all.
    * The scheduler's `bulletin_process` job has its own retry/backoff,
      so transient LLM downtime self-heals without server restart.
    * launchd / Docker supervisor would otherwise pin-pong the API
      process if we hard-failed startup when the LLM server is slow to load.
    """
    base = settings.llm_base_url.rstrip("/")
    url = f"{base}/models"
    auth = {"Authorization": f"Bearer {settings.llm_api_key}"}
    deadline = time.monotonic() + _LLM_READY_WAIT_SECONDS
    attempt = 0
    async with httpx.AsyncClient(timeout=3.0) as client:
        while time.monotonic() < deadline:
            attempt += 1
            try:
                r = await client.get(url, headers=auth)
                if r.status_code < 400:
                    logger.info(
                        "llm.ready",
                        base_url=settings.llm_base_url,
                        attempt=attempt,
                    )
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(_LLM_READY_POLL_INTERVAL)
    logger.warning(
        "llm.not_ready_after_wait",
        base_url=settings.llm_base_url,
        waited_seconds=_LLM_READY_WAIT_SECONDS,
        attempts=attempt,
    )
    return False


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    logger.info(
        "server.startup",
        env=settings.env,
        api_base_path=settings.api_v3_base_path,
        apns_env=settings.apns_env,
        apns_topic=settings.apns_topic_live_activity,
    )

    # Before anything slow. Server-composed push copy resolves through the
    # fallback string bundle, so an image without it would otherwise boot
    # fine and then crash on every such push it sends. The push pipeline
    # and the sync worker both run in this process (the scheduler below),
    # so this one check covers every sender.
    require_fallback_bundle()
    require_readable_files(settings)
    # Production refuses to start without APNs or FCM; before any database work.
    router = build_router(settings)

    if settings.skip_llm_probe:
        logger.info("llm.skipped", base_url=settings.llm_base_url)
    else:
        await _wait_for_llm(settings)

    engine = build_engine(settings)
    session_factory = build_session_factory(engine)
    # Scheduled work gets a pool of its own: a push round holds its
    # connection while it sends, and API requests must not queue behind it.
    jobs_engine = build_engine(settings)
    jobs_session_factory = build_session_factory(jobs_engine)
    await replay_account_deletions(jobs_session_factory, settings)
    await replay_pen_pal_endings(jobs_session_factory, settings)
    async with session_scope(session_factory) as seed_session:
        await ensure_default_policies(seed_session)
    app.state.tls_pin_signer = load_signer(settings.tls_pin_signing_key_path)
    async with session_scope(session_factory) as pin_session:
        await ensure_current_document(pin_session, app.state.tls_pin_signer)
        await refresh_gauges(pin_session)
        await restore_host_gauges(pin_session)
    cipher = app.state.credential_cipher
    # The push pipeline's pre-send check, outside the sync worker's request
    # budget: a reminder due now cannot queue behind a sync backlog.
    assignment_fetcher = HttpAssignmentFetcher(
        base_url=settings.moodle_base_url,
        timeout_seconds=settings.moodle_fetch_timeout_seconds,
    )
    sync_worker = None
    if cipher is not None:
        budget = RequestBudget(
            settings.sync_job_requests_per_minute,
            observe=metrics.observe_sync_moodle_request,
        )
        sync_worker = SyncWorker(
            session_factory=jobs_session_factory,
            settings=settings,
            cipher=cipher,
            fetcher=HttpAssignmentFetcher(
                base_url=settings.moodle_base_url,
                timeout_seconds=settings.moodle_fetch_timeout_seconds,
                event_hooks=budget.event_hooks,
            ),
            course_fetcher=HttpCourseFetcher(
                base_url=settings.moodle_base_url,
                timeout_seconds=settings.moodle_fetch_timeout_seconds,
                event_hooks=budget.event_hooks,
            ),
            worker_id=default_worker_id(),
            budget=budget,
        )
    else:
        logger.warning("syncjobs.disabled_no_credential_keys")
    push_worker = PushPipelineWorker(
        session_factory=jobs_session_factory,
        settings=settings,
        router=router,
        worker_id=default_worker_id(),
        cipher=cipher,
        fetcher=assignment_fetcher,
    )
    app.state.testflight_builds = load_beta_builds(settings)
    scheduler = build_scheduler(
        jobs_session_factory,
        router,
        settings,
        sync_worker=sync_worker,
        push_worker=push_worker,
        tls_pin_signer=app.state.tls_pin_signer,
        testflight_builds=app.state.testflight_builds,
    )

    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.router = router
    app.state.push_worker = push_worker
    # Keep the legacy `sender` attribute pointing at the APNs sender so any
    # tooling that read `app.state.sender` for Live-Activity / iOS paths
    # keeps working without a downstream change.
    app.state.sender = router.apple
    app.state.scheduler = scheduler
    app.state.settings = settings

    # Started once everything above is up, so the metrics endpoint comes up
    # with the API: uvicorn does not accept requests until this startup
    # finishes, LLM probe included, and a scrape should not say otherwise.
    metrics.bind_engine(engine)
    metrics.publish_settings(settings)
    metrics_server = metrics.start_metrics_server(
        settings.metrics_port, settings.metrics_host
    )
    admin_server = start_admin_server(
        app.state.admin_app, settings.admin_host, settings.admin_port
    )

    # Not awaited, so a slow purge cannot hold the port closed; started after
    # every startup step that can fail, so none leaves it running, and before
    # the scheduler, which runs each purge again nightly.
    retention_purges = asyncio.create_task(run_retention_purges(jobs_session_factory, settings))
    app.state.retention_purges = retention_purges
    scheduler.start()
    logger.info("scheduler.started", jobs=len(scheduler.get_jobs()))

    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        retention_purges.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await retention_purges
        await stop_admin_server(admin_server)
        await _finish_running_ticks(_SHUTDOWN_TICK_WAIT_SECONDS)
        # After the ticks, whose school requests are counted as they answer.
        try:
            await flush_school_counts(jobs_session_factory, settings)
        except Exception:
            logger.exception("trends.school_flush_failed")
        # shutdown() blocks until the server thread's poll loop notices,
        # up to half a second; keep the event loop free while it does.
        await asyncio.to_thread(metrics.stop_metrics_server, metrics_server)
        metrics.bind_engine(None)
        await router.close()
        await engine.dispose()
        await jobs_engine.dispose()
        logger.info("server.shutdown")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    # The schema, and the docs pages built on it, list every route to anyone,
    # so only development serves them.
    app = FastAPI(
        title="TigerDuck Push Server",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/openapi.json" if settings.env == "development" else None,
    )
    app.state.settings = settings

    # Legacy /v1 and /v2 are retired. Answer any request to them with
    # 410 Gone (not a bare 404) so an out-of-date client gets an
    # unambiguous "this API version is removed — update the app" signal.
    @app.middleware("http")
    async def _legacy_api_gone(request, call_next):
        path = request.url.path
        if path in ("/v1", "/v2") or path.startswith("/v1/") or path.startswith("/v2/"):
            return JSONResponse(
                status_code=410,
                content={
                    "detail": (
                        "This API version has been retired. Update the app "
                        "to the latest version."
                    ),
                    "current_api": settings.api_v3_base_path,
                },
            )
        return await call_next(request)

    # Every /v3 and /v4 answer, an error too, carries the server's clock,
    # which the apps stamp their edits against (`server/sync/merge.py`).
    def _with_clock(request, response):
        path = request.url.path
        if api_v4.under(path, settings.api_v3_base_path) or api_v4.under(
            path, settings.api_v4_base_path
        ):
            response.headers[CLOCK_HEADER] = str(to_clock(datetime.now(UTC)))
        return response

    # A /v4 error goes out in its envelope (`server/api_v4.py`), and edits
    # are stamped against the arrival time (`ArrivalDep`).
    @app.middleware("http")
    async def _tigersync_clock(request, call_next):
        request.state.arrived_at = datetime.now(UTC)
        response = await call_next(request)
        if response.status_code >= 400 and api_v4.under(
            request.url.path, settings.api_v4_base_path
        ):
            response = await api_v4.enveloped(response)
        return _with_clock(request, response)

    # An unhandled error is answered outside every middleware, by Starlette's
    # ServerErrorMiddleware, which calls this handler and then re-raises.
    @app.exception_handler(Exception)
    async def _unhandled_error(request, _exc):
        if api_v4.under(request.url.path, settings.api_v4_base_path):
            return _with_clock(request, api_v4.error_response(500, None))
        return _with_clock(
            request, PlainTextResponse("Internal Server Error", status_code=500)
        )

    # Without the input: echoed back, a lone UTF-16 surrogate in it failed to
    # encode and turned the 422 into a 500 (tigerduck-backend#65). ASCII JSON,
    # since a dict key in `loc` can carry one too.
    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_request, exc: RequestValidationError):
        errors = [{"type": e["type"], "loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]
        return Response(
            json.dumps({"detail": errors}), status_code=422, media_type="application/json"
        )

    # Added after the 410 middleware so it wraps it (Starlette runs the
    # last-added middleware outermost) and counts those answers too.
    app.add_middleware(metrics.HttpMetricsMiddleware)
    # Last, so outermost: every middleware and route sees the client's address.
    if settings.forwarded_allow_ips:
        app.add_middleware(
            ProxyHeadersMiddleware, trusted_hosts=settings.forwarded_allow_ips
        )

    @app.get("/health", tags=["meta"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "env": settings.env}

    app.include_router(tls_pins_routes.public_router)
    # Public and unversioned: the apps follow these links whatever API they speak.
    app.include_router(links_routes.router)

    # Public, so a failure carries no detail.
    @app.get("/ready", tags=["meta"])
    async def ready() -> JSONResponse:
        if not await _is_ready(app):
            return JSONResponse({"status": "fail"}, status_code=503)
        metrics.READY_LAST_OK.set_to_current_time()
        return JSONResponse({"status": "ok"})

    @app.get("/version", tags=["meta"])
    async def version() -> dict[str, str]:
        # Unversioned on purpose — operator tooling (portal status, start.sh)
        # shouldn't have to know the prefix to ask what's running. Reports the
        # live base paths (v1/v2 are retired → 410).
        return {
            "version": __version__,
            "api_base_path": settings.api_v3_base_path,
            "api_v4_base_path": settings.api_v4_base_path,
        }

    # Unversioned (was {api_base_path}/ping) so it survives the /v1+/v2
    # sunset and infra probes don't need to know a version prefix.
    @app.get("/ping", tags=["meta"])
    async def ping() -> dict[str, str]:
        return {"pong": "tigerduck"}

    # The operator endpoints. They share the API's state but are served
    # only by the admin listener (`start_admin_server`), never on the API port.
    admin = FastAPI(title="TigerDuck admin", version=__version__, openapi_url=None)
    admin.state = app.state
    app.state.admin_app = admin

    @admin.post("/push-tick", tags=["meta"], dependencies=[Depends(require_shared_secret)])
    async def force_push_tick(
        actor: OptionalAdminActor = None,
    ) -> JSONResponse:
        """Run a push tick, and answer with its outcome if it ends in time.

        A tick drains every due job, which after a large send outlasts the
        portal's 30s wait on this call. So the tick runs as its own task:
        one that ends within `_PUSH_TICK_WAIT_SECONDS` is reported done, or
        failed with its error; one still sending is reported as such
        (`done: false`) and carries on, never cut off and never reported as
        a success it has not had.

        With an operator in `X-Admin-Actor`, a `push.tick` audit row is
        committed before the tick starts and a `push.tick_result` row under
        its operation id when it ends; a tick the portal asks for after an
        action it audited itself names none.
        """
        worker = getattr(app.state, "push_worker", None)
        if worker is None:
            return JSONResponse({"ok": False, "error": "push_worker not available"})
        operation_id = str(uuid.uuid4())
        if actor is not None:
            await _audit_tick(
                app.state.session_factory, actor, "push.tick", {"operation_id": operation_id}
            )
        task = _forced_tick(worker)
        if actor is not None:
            recorder = asyncio.create_task(
                _record_tick_result(app.state.session_factory, task, actor, operation_id)
            )
            _tick_recorders[recorder] = task
            recorder.add_done_callback(_forget_recorder)
        try:
            processed = await asyncio.wait_for(
                asyncio.shield(task), timeout=_PUSH_TICK_WAIT_SECONDS
            )
        except TimeoutError:
            return JSONResponse({"ok": True, "done": False})
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
        return JSONResponse({"ok": True, "done": True, "processed": processed})

    admin.include_router(tls_pins_routes.admin_router)

    # /v3 collaborators live on app.state (not lifespan) so tests can swap
    # them before issuing requests. The cipher is None when credential keys
    # are unconfigured — /v3 auth then answers 503 auth_not_configured.
    app.state.moodle_verifier = HttpMoodleVerifier(
        base_url=settings.moodle_base_url,
        timeout_seconds=settings.moodle_verify_timeout_seconds,
    )
    app.state.login_limiter = SlidingWindowLimiter(
        max_attempts=settings.auth_login_max_attempts,
        window_seconds=settings.auth_login_window_seconds,
    )
    from server.routes.auth import (
        _CREDENTIALS_MAX_ATTEMPTS,
        _CREDENTIALS_WINDOW_SECONDS,
        _REFRESH_MAX_ATTEMPTS,
        _REFRESH_WINDOW_SECONDS,
    )
    app.state.refresh_limiter = SlidingWindowLimiter(
        max_attempts=_REFRESH_MAX_ATTEMPTS,
        window_seconds=_REFRESH_WINDOW_SECONDS,
    )
    app.state.credentials_limiter = SlidingWindowLimiter(
        max_attempts=_CREDENTIALS_MAX_ATTEMPTS,
        window_seconds=_CREDENTIALS_WINDOW_SECONDS,
    )
    from server.routes.user_devices import (
        _ANON_DEVICE_MAX_ATTEMPTS,
        _ANON_DEVICE_WINDOW_SECONDS,
        _ANON_IP_MAX_ATTEMPTS,
        _ANON_IP_WINDOW_SECONDS,
    )
    app.state.anon_device_limiter = SlidingWindowLimiter(
        max_attempts=_ANON_DEVICE_MAX_ATTEMPTS,
        window_seconds=_ANON_DEVICE_WINDOW_SECONDS,
    )
    app.state.anon_ip_limiter = SlidingWindowLimiter(
        max_attempts=_ANON_IP_MAX_ATTEMPTS,
        window_seconds=_ANON_IP_WINDOW_SECONDS,
    )
    from server.routes.sync.applies import APPLY_MAX_REPORTS, APPLY_WINDOW_SECONDS

    app.state.sync_apply_limiter = SlidingWindowLimiter(
        max_attempts=APPLY_MAX_REPORTS, window_seconds=APPLY_WINDOW_SECONDS
    )
    from server.pen_pals.codes import (
        CODE_ATTEMPT_WINDOW_SECONDS,
        CODE_ATTEMPTS,
        PUBLIC_READ_WINDOW_SECONDS,
        PUBLIC_READS,
    )

    app.state.pen_pal_code_limiter = SlidingWindowLimiter(
        max_attempts=CODE_ATTEMPTS, window_seconds=CODE_ATTEMPT_WINDOW_SECONDS
    )
    from server.pen_pals.requests import SEND_WINDOW_SECONDS, SENDS

    app.state.pen_pal_send_limiter = SlidingWindowLimiter(max_attempts=SENDS, window_seconds=SEND_WINDOW_SECONDS)
    app.state.pen_pal_inviter_limiter = SlidingWindowLimiter(
        max_attempts=PUBLIC_READS, window_seconds=PUBLIC_READ_WINDOW_SECONDS
    )
    from server.routes.crashes import UPLOAD_IP_MAX_CALLS, UPLOAD_MAX_CALLS, UPLOAD_WINDOW_SECONDS

    app.state.crash_upload_limiter = SlidingWindowLimiter(
        max_attempts=UPLOAD_MAX_CALLS, window_seconds=UPLOAD_WINDOW_SECONDS
    )
    app.state.crash_ip_limiter = SlidingWindowLimiter(
        max_attempts=UPLOAD_IP_MAX_CALLS, window_seconds=UPLOAD_WINDOW_SECONDS
    )
    from server.course_evaluations.captcha import CaptchaReader

    app.state.captcha_reader = (
        CaptchaReader(settings.captcha_ocr_url) if settings.captcha_ocr_url else None
    )
    try:
        app.state.credential_cipher = CredentialCipher.from_settings(settings)
    except CredentialCipherError:
        app.state.credential_cipher = None
    # Loaded by the lifespan; tests set their own.
    app.state.tls_pin_signer = None
    app.state.testflight_builds = None

    admin.include_router(links_routes.admin_router)
    admin.include_router(course_announcement_routes.admin_router)
    admin.include_router(custom_push_routes.admin_router)
    admin.include_router(student_interventions_routes.admin_router)
    admin.include_router(push_check_routes.admin_router)

    if settings.api_v3_base_path:
        _mount_api_v3(app, settings.api_v3_base_path)
        admin.include_router(
            sync_jobs_routes.admin_router, prefix=settings.api_v3_base_path
        )
    if settings.api_v4_base_path:
        _mount_api_v4(app, settings.api_v4_base_path)

    return app


def _mount_api_v3(app: FastAPI, prefix: str) -> None:
    """Mount the user-account (/v3) routers. Kept separate from _mount_api:
    the v2/v1 surface is device-centric and frozen; v3 is user-centric."""
    app.include_router(auth_routes.router, prefix=prefix)
    app.include_router(user_devices_routes.router, prefix=prefix)
    app.include_router(sync_routes.router, prefix=prefix)
    app.include_router(overrides_routes.router, prefix=f"{prefix}/sync")
    app.include_router(settings_docs_routes.router, prefix=prefix)
    app.include_router(academic_calendar_routes.router, prefix=prefix)
    app.include_router(course_catalog_routes.router, prefix=prefix)
    app.include_router(bulletins_feed_routes.router, prefix=prefix)
    app.include_router(holiday_overrides_routes.router, prefix=f"{prefix}/sync")
    app.include_router(bulletins_v3_routes.subscriptions_router, prefix=prefix)
    app.include_router(schedule_v3_routes.router, prefix=prefix)
    app.include_router(live_activities_v3_routes.router, prefix=prefix)


# The /v3 handlers /v4 serves as they are (docs/api-v4.md, section 2). Its
# other routes are its own variants, mounted in `_mount_api_v4`.
_V4_SHARED = {
    auth_routes.login,
    auth_routes.refresh,
    user_devices_routes.register_device,
    user_devices_routes.register_anonymous_device,
    user_devices_routes.delete_device,
    user_devices_routes.update_device_preferences,
    sync_snapshot.poll_revision,
    sync_courses.delete_all_courses,
    sync_courses.delete_course,
    sync_assignments.upload_assignments,
    holiday_overrides_routes.set_override,
    settings_docs_routes.read_document,
    settings_docs_routes.put_document,
    schedule_v3_routes.sync_schedule,
    live_activities_v3_routes.register_live_activity,
    bulletins_feed_routes.get_taxonomy,
    bulletins_feed_routes.list_bulletins,
    bulletins_feed_routes.get_bulletin,
    academic_calendar_routes.get_academic_calendar,
    academic_calendar_routes.get_school_events,
    academic_calendar_routes.get_course_changes,
    academic_calendar_routes.query_course_changes,
    course_catalog_routes.get_course_catalog,
}


def _shared(router: APIRouter) -> APIRouter:
    """`router`'s routes in `_V4_SHARED`, in its order. They are the same
    route objects, served under both prefixes."""
    return APIRouter(
        routes=[r for r in router.routes if getattr(r, "endpoint", None) in _V4_SHARED]
    )


def _mount_api_v4(app: FastAPI, prefix: str) -> None:
    """Mount /v4 in /v3's order, which decides the route a path matches
    first. Protocol 2 is implied on every route (`ClockProtocolDep`)."""
    for router, at in (
        (_shared(auth_routes.router), ""),
        (auth_routes.v4_router, ""),
        (_shared(user_devices_routes.router), ""),
        (_shared(sync_snapshot.router), ""),
        (sync_snapshot.v4_router, ""),
        (sync_uploads.v4_router, ""),
        (_shared(sync_courses.router), ""),
        (_shared(sync_assignments.router), ""),
        (sync_applies.router, ""),
        (crashes_routes.router, ""),
        (app_home_routes.router, ""),
        (app_builds_routes.router, ""),
        (app_icons_routes.router, ""),
        (feature_flags_routes.router, ""),
        (moodle_reports_routes.router, ""),
        (course_evaluations_routes.router, ""),
        (departments_routes.router, ""),
        (pen_pals_routes.router, ""),
        (overrides_routes.v4_router, "/sync"),
        (_shared(settings_docs_routes.router), ""),
        (_shared(academic_calendar_routes.router), ""),
        (_shared(course_catalog_routes.router), ""),
        (_shared(bulletins_feed_routes.router), ""),
        (_shared(holiday_overrides_routes.router), "/sync"),
        (bulletins_v3_routes.subscriptions_v4_router, ""),
        (_shared(schedule_v3_routes.router), ""),
        (_shared(live_activities_v3_routes.router), ""),
    ):
        app.include_router(router, prefix=prefix + at)


app = create_app()
