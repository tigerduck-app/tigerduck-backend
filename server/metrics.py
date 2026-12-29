"""Prometheus metrics: definitions, the HTTP middleware, the scheduler
listener, the DB pool collector and the scrape endpoint.

Everything registers on prometheus_client's default registry, once, when
this module is first imported. uvicorn runs a single worker (APScheduler
lives in the FastAPI lifespan, see entrypoint.sh), so that one registry
sees every request and every job and multiprocess mode is not needed.
Because the definitions live at module level, building the app again --
the test suite does it per test -- never registers anything twice.

The metrics are served on their own port by `start_metrics_server`, never
by the FastAPI app: :40000 is what nginx-proxy-manager forwards to the
internet. In compose the metrics port is bound to the backend's address on
the internal monitoring network only, so neither the internet nor anything
else on proxy-net can reach it.
"""

from __future__ import annotations

import ipaddress
import socket
import time
import weakref
from collections.abc import Callable, Iterable
from wsgiref.simple_server import WSGIServer

import structlog
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobEvent,
)
from apscheduler.schedulers.base import BaseScheduler
from prometheus_client import (
    REGISTRY,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    start_http_server,
)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from server import __version__
from server.config import Settings

logger = structlog.get_logger(__name__)

# Every counter and histogram would otherwise carry a `_created` series per
# label set. No dashboard reads them, and they double what Prometheus
# stores for the HTTP metrics, whose label sets are the most numerous.
disable_created_metrics()


BUILD_INFO = Gauge(
    "tigerduck_build_info",
    "Always 1; the version label says which backend build is running.",
    ["version"],
)
BUILD_INFO.labels(version=__version__).set(1)


# --- HTTP ---

# Requests that matched no route: 404 scans, the /v1 + /v2 410 answers,
# trailing-slash redirects. Labelling them by raw path would hand anyone
# probing the public API the power to mint new series.
UNMATCHED_ROUTE = "unmatched"

# A client can send any token as the method, so anything else collapses
# into one value for the same reason.
_KNOWN_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
)

HTTP_REQUESTS = Counter(
    "tigerduck_http_requests_total",
    "HTTP requests answered, by method, matched route template and status.",
    ["method", "route", "status"],
)
HTTP_REQUEST_DURATION = Histogram(
    "tigerduck_http_request_duration_seconds",
    "Time from receiving a request to finishing its response.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
HTTP_REQUESTS_IN_PROGRESS = Gauge(
    "tigerduck_http_requests_in_progress",
    "HTTP requests currently being handled.",
)


def route_template(scope: Scope) -> str:
    """The template of the route a finished request matched, or
    `UNMATCHED_ROUTE` if it matched none. Read it after the app has run:
    the router writes the match into the scope as it dispatches."""
    route = scope.get("route")
    if route is not None:
        # FastAPI no longer flattens an included router into the app, so
        # `scope["route"]` is the router's own APIRoute and its template
        # lacks the include prefix ("/devices/{device_id}", not
        # "/v3/devices/{device_id}"). The prefixed template is on the
        # effective route context FastAPI keeps under `scope["fastapi"]`.
        # A FastAPI that flattens has no such context, and the route's own
        # template is already the full one there.
        fastapi_scope = scope.get("fastapi")
        context = (
            fastapi_scope.get("effective_route_context")
            if isinstance(fastapi_scope, dict)
            else None
        )
        if context is not None and getattr(context, "original_route", None) is route:
            template = getattr(context, "path_format", None)
            if template:
                return template
        template = getattr(route, "path_format", None)
        if template:
            return template
    # Starlette's own routes (FastAPI's /docs, /openapi.json) set the
    # endpoint they matched but not `route`. The path is used as the label
    # only when it is one of the app's own parameterless routes: a Mount
    # (static files, a sub-app) also sets the endpoint, and a raw path under
    # it is whatever the client sent, which would mint a series per request.
    app = scope.get("app")
    if "endpoint" in scope and app is not None and scope["path"] in _static_paths(app):
        return scope["path"]
    return UNMATCHED_ROUTE


_STATIC_PATHS: weakref.WeakKeyDictionary[object, frozenset[str]] = (
    weakref.WeakKeyDictionary()
)


def _static_paths(app: object) -> frozenset[str]:
    """Paths of the app's plain routes that take no parameters, worked out
    once per app."""
    paths = _STATIC_PATHS.get(app)
    if paths is None:
        paths = frozenset(
            route.path
            for route in getattr(app, "routes", ())
            if isinstance(route, Route) and "{" not in route.path
        )
        _STATIC_PATHS[app] = paths
    return paths


class HttpMetricsMiddleware:
    """Counts and times every HTTP request.

    Plain ASGI rather than `BaseHTTPMiddleware`, which runs the app in a
    separate task and breaks streaming responses and background tasks.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Stays 500 if the app raises before it starts a response; that
        # exception reaches ServerErrorMiddleware, outside this one, which
        # answers it with a 500.
        status = 500

        async def send_and_capture_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        HTTP_REQUESTS_IN_PROGRESS.inc()
        started = time.perf_counter()
        try:
            await self.app(scope, receive, send_and_capture_status)
        finally:
            elapsed = time.perf_counter() - started
            HTTP_REQUESTS_IN_PROGRESS.dec()
            method = scope["method"] if scope["method"] in _KNOWN_METHODS else "OTHER"
            route = route_template(scope)
            HTTP_REQUESTS.labels(method=method, route=route, status=str(status)).inc()
            HTTP_REQUEST_DURATION.labels(method=method, route=route).observe(elapsed)
            if status != 500:
                # Creates the route's 500 series at zero the first time the
                # route is seen. The first real 500 is then an increase that
                # rate() and increase() count, not a series that appears
                # already at one, which they can't.
                HTTP_REQUESTS.labels(method=method, route=route, status="500")


# --- Scheduler ---

JOB_OUTCOMES = ("success", "error", "missed", "skipped")

# The label is `job_id`, not `job`: Prometheus sets `job` itself, to the
# scrape target's name, and would rename ours to `exported_job`.
SCHEDULER_JOB_RUNS = Counter(
    "tigerduck_scheduler_job_runs_total",
    "Scheduler job runs by outcome: success, error, missed (past its "
    "misfire grace time) or skipped (the previous run was still going).",
    ["job_id", "outcome"],
)
SCHEDULER_JOB_DURATION = Histogram(
    "tigerduck_scheduler_job_duration_seconds",
    "Time from a job's submission to it finishing, successfully or not.",
    ["job_id"],
    # Ticks usually finish in milliseconds; an LLM classify round or a
    # long sync can take minutes.
    buckets=(
        0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120,
        300, 600,
    ),
)

# When each job last finished without raising, as a Unix time. For a job
# that raises on failure, like bulletin_scrape, this is when its work last
# actually got done, which "time since the last run" can't tell apart.
SCHEDULER_JOB_LAST_SUCCESS = Gauge(
    "tigerduck_scheduler_job_last_success_timestamp_seconds",
    "Unix time each scheduler job last finished without raising. Absent "
    "until its first success since the process started.",
    ["job_id"],
)

_SCHEDULER_EVENT_MASK = (
    EVENT_JOB_SUBMITTED
    | EVENT_JOB_EXECUTED
    | EVENT_JOB_ERROR
    | EVENT_JOB_MISSED
    | EVENT_JOB_MAX_INSTANCES
)


class SchedulerJobMetrics:
    """APScheduler listener that counts job outcomes and times each run.

    A run is timed from its EVENT_JOB_SUBMITTED to its EXECUTED or ERROR,
    keyed by job id. That pairing holds because every job is added with
    `max_instances=1`: a job cannot be submitted again while it runs, and
    the attempt is reported as EVENT_JOB_MAX_INSTANCES instead.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock
        self._wall_clock = wall_clock
        self._started: dict[str, float] = {}

    def __call__(self, event: JobEvent) -> None:
        job_id = event.job_id
        if event.code == EVENT_JOB_SUBMITTED:
            self._started[job_id] = self._clock()
            return
        if event.code in (EVENT_JOB_EXECUTED, EVENT_JOB_ERROR):
            outcome = "success" if event.code == EVENT_JOB_EXECUTED else "error"
            started = self._started.pop(job_id, None)
            # A run already going when the listener was added has no
            # start time; count it but don't invent a duration.
            if started is not None:
                SCHEDULER_JOB_DURATION.labels(job_id=job_id).observe(
                    self._clock() - started
                )
            if outcome == "success":
                SCHEDULER_JOB_LAST_SUCCESS.labels(job_id=job_id).set(self._wall_clock())
        elif event.code == EVENT_JOB_MISSED:
            outcome = "missed"
        elif event.code == EVENT_JOB_MAX_INSTANCES:
            outcome = "skipped"
        else:
            return
        SCHEDULER_JOB_RUNS.labels(job_id=job_id, outcome=outcome).inc()


def instrument_scheduler(scheduler: BaseScheduler) -> None:
    """Attach the job metrics listener to `scheduler`.

    Every job already added gets its series created at zero first. A
    series that only appears on its first increment hides that increment
    from `increase()`, so the first error a job ever has would not show up
    on an error-rate panel.
    """
    for job in scheduler.get_jobs():
        for outcome in JOB_OUTCOMES:
            SCHEDULER_JOB_RUNS.labels(job_id=job.id, outcome=outcome)
        SCHEDULER_JOB_DURATION.labels(job_id=job.id)
    scheduler.add_listener(SchedulerJobMetrics(), _SCHEDULER_EVENT_MASK)


# --- Database pool ---


class _DbPoolCollector(Collector):
    """Reports the bound engine's connection pool as it is at scrape time.

    The engine is built in the lifespan, long after this module registers
    the collector, so it is bound late with `bind_engine`. Until then a
    scrape reports no pool samples.
    """

    def __init__(self) -> None:
        self.engine: AsyncEngine | None = None

    def describe(self) -> Iterable[GaugeMetricFamily]:
        # Names only, for the registry's duplicate check; without this it
        # would call `collect` at registration, before any engine exists.
        return self._families()

    def collect(self) -> Iterable[GaugeMetricFamily]:
        engine = self.engine
        if engine is None:
            return []
        # Read `engine.pool` on every scrape rather than holding the pool:
        # `dispose()` swaps a fresh pool in.
        pool = engine.pool
        if not isinstance(pool, QueuePool):
            return []
        connections, size, max_overflow = self._families()
        connections.add_metric(["checked_out"], pool.checkedout())
        connections.add_metric(["checked_in"], pool.checkedin())
        # QueuePool counts overflow from -pool_size, so it reads negative
        # until the pool is full; only the connections beyond pool_size
        # are overflow in the sense a dashboard means.
        connections.add_metric(["overflow"], max(0, pool.overflow()))
        size.add_metric([], pool.size())
        # QueuePool has no public accessor for max_overflow.
        max_overflow.add_metric([], getattr(pool, "_max_overflow", 0))
        return [connections, size, max_overflow]

    @staticmethod
    def _families() -> tuple[GaugeMetricFamily, GaugeMetricFamily, GaugeMetricFamily]:
        return (
            GaugeMetricFamily(
                "tigerduck_db_pool_connections",
                "Database pool connections: checked out by a session, idle "
                "in the pool, and open beyond pool_size (overflow).",
                labels=["state"],
            ),
            GaugeMetricFamily(
                "tigerduck_db_pool_size",
                "Connections the database pool keeps open (pool_size).",
            ),
            GaugeMetricFamily(
                "tigerduck_db_pool_max_overflow",
                "Connections the database pool may open beyond pool_size.",
            ),
        )


_db_pool_collector = _DbPoolCollector()
REGISTRY.register(_db_pool_collector)


def bind_engine(engine: AsyncEngine | None) -> None:
    """Point the pool metrics at `engine`; None stops reporting them."""
    _db_pool_collector.engine = engine


# --- Readiness ---

READY_LAST_OK = Gauge(
    "tigerduck_ready_last_ok_timestamp_seconds",
    "Unix time GET /ready last answered ok; the compose healthcheck calls it "
    "every 30s. 0 until the first such answer since the process started.",
)


# --- Settings the dashboards compare against ---

# The stale-lock thresholds the workers actually run with. The dashboards'
# "stuck" counts read these instead of hardcoding the defaults, so changing
# TIGERDUCK_PUSH_JOB_STALE_LOCK_MINUTES or ..._SYNC_JOB_... moves them too.
STALE_LOCK_SECONDS = Gauge(
    "tigerduck_stale_lock_seconds",
    "How long a claimed job may stay locked before its worker treats it as "
    "abandoned and takes it back, per queue.",
    ["queue"],
)


def publish_settings(settings: Settings) -> None:
    STALE_LOCK_SECONDS.labels(queue="push").set(settings.push_job_stale_lock_minutes * 60)
    STALE_LOCK_SECONDS.labels(queue="sync").set(settings.sync_job_stale_lock_minutes * 60)


# --- Bulletin scraper ---

BULLETIN_SCRAPE_ROWS = Gauge(
    "tigerduck_bulletin_scrape_rows",
    "Bulletins the last scrape parsed off the list page.",
)
# The scrape job finishing without an error isn't enough: a list page that
# answers 200 but parses to nothing (NTUST changed the markup) also does.
# The board always lists something, so only a scrape that read at least one
# row counts as working.
BULLETIN_LAST_NONEMPTY_SCRAPE = Gauge(
    "tigerduck_bulletin_last_nonempty_scrape_timestamp_seconds",
    "Unix time of the last scrape that parsed and stored at least one "
    "bulletin; 0 until the first such scrape since the process started.",
)


def observe_bulletin_scrape(rows: int) -> None:
    BULLETIN_SCRAPE_ROWS.set(rows)
    if rows:
        BULLETIN_LAST_NONEMPTY_SCRAPE.set_to_current_time()


# --- Moodle requests on a RequestBudget (syncjobs/budget.py) ---

SYNC_MOODLE_REQUESTS = Counter(
    "tigerduck_sync_moodle_requests_total",
    "Moodle requests the sync worker sent, each counted once its request "
    "budget let it go.",
)


def observe_sync_moodle_request() -> None:
    SYNC_MOODLE_REQUESTS.inc()


COURSE_ANNOUNCEMENT_MOODLE_REQUESTS = Counter(
    "tigerduck_course_announcement_moodle_requests_total",
    "Moodle requests the course announcement poll sent, each counted once its "
    "own request budget let it go.",
)


def observe_course_announcement_moodle_request() -> None:
    COURSE_ANNOUNCEMENT_MOODLE_REQUESTS.inc()


MOODLE_REPORT_COURSES = Counter(
    "tigerduck_moodle_report_courses_total",
    "Courses in the students' Moodle notification reports, by what the report "
    "did to the course's poll: chase (due at once), hold (put off) or none.",
    ["outcome"],
)
for _outcome in ("chase", "hold", "none"):
    MOODLE_REPORT_COURSES.labels(outcome=_outcome)


def observe_moodle_report(outcome: str) -> None:
    MOODLE_REPORT_COURSES.labels(outcome=outcome).inc()


# --- Push providers ---

PUSH_SEND_DURATION = Histogram(
    "tigerduck_push_send_duration_seconds",
    "Time for a send to APNs or FCM to come back, by provider and outcome. "
    "One observation per message; a message in an FCM batch is observed "
    "with the whole batch's time.",
    ["provider", "outcome"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30),
)


PUSH_PROVIDERS = ("apns", "fcm")
PUSH_OUTCOMES = ("success", "failure", "timeout")

# Every provider and outcome exists from startup at zero, for the same
# reason as the scheduler's series: the first failure after a deploy has to
# be an increase, or rate() and increase() never see it.
for _provider in PUSH_PROVIDERS:
    for _outcome in PUSH_OUTCOMES:
        PUSH_SEND_DURATION.labels(provider=_provider, outcome=_outcome)


def push_send_outcome(success: bool, status: str | None) -> str:
    """Map a sender's `SendResult` onto the push histogram's outcome."""
    if success:
        return "success"
    # FcmSender reports its own send deadline as this status rather than
    # raising, so the call site cannot tell a timeout apart otherwise.
    if status == "TIMEOUT":
        return "timeout"
    return "failure"


def observe_push_send(provider: str, outcome: str, seconds: float) -> None:
    PUSH_SEND_DURATION.labels(provider=provider, outcome=outcome).observe(seconds)


# --- Pre-send check of assignment reminders (push/presend.py) ---

PRESEND_VERDICTS = ("send", "submitted", "gone", "unverified")

PUSH_PRESEND_CHECKS = Counter(
    "tigerduck_push_presend_checks_total",
    "Checks of an assignment reminder or countdown start right before its "
    "first delivery, by verdict: send; submitted or gone, both cancelled; "
    "unverified, retried until its grace runs out and then cancelled.",
    ["verdict"],
)

# At zero from startup, as the send series above.
for _verdict in PRESEND_VERDICTS:
    PUSH_PRESEND_CHECKS.labels(verdict=_verdict)


def observe_presend_check(verdict: str) -> None:
    PUSH_PRESEND_CHECKS.labels(verdict=verdict).inc()


COUNTDOWN_DEDUPE_OUTCOMES = ("left_out", "held", "unregistered")

PUSH_COUNTDOWN_DEDUPE = Counter(
    "tigerduck_push_countdown_dedupe_total",
    "Assignment reminders that come due just after the assignment's countdown "
    "start went out: left_out counts devices left out because the app "
    "registered the activity the start created; held counts reminders put "
    "back once to wait for that registration; unregistered counts devices "
    "that got the reminder anyway, their activity never registered.",
    ["outcome"],
)

for _outcome in COUNTDOWN_DEDUPE_OUTCOMES:
    PUSH_COUNTDOWN_DEDUPE.labels(outcome=_outcome)


def observe_countdown_dedupe(outcome: str, count: int = 1) -> None:
    PUSH_COUNTDOWN_DEDUPE.labels(outcome=outcome).inc(count)


# --- LLM ---

LLM_REQUEST_DURATION = Histogram(
    "tigerduck_llm_request_duration_seconds",
    "Time for one classification request to the OpenAI-compatible LLM "
    "endpoint; each retry is its own request. error covers transport "
    "errors, timeouts, HTTP errors and responses that did not parse.",
    ["outcome"],
    # A local model on Apple Silicon takes seconds to tens of seconds per
    # bulletin; the client times out at llm_timeout_seconds (120s).
    buckets=(0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 45, 60, 90, 120, 180),
)


for _outcome in ("success", "error"):
    LLM_REQUEST_DURATION.labels(outcome=_outcome)


def observe_llm_request(outcome: str, seconds: float) -> None:
    LLM_REQUEST_DURATION.labels(outcome=outcome).observe(seconds)


# --- TLS pins (server/tls_pins/) ---

TLS_HOST_LAST_SUCCESS = Gauge(
    "tigerduck_tls_host_last_success_timestamp",
    "Unix time the pin watcher last reached the host, or first checked it if "
    "it never has. Kept in the database, so a restart does not reset it.",
    ["set", "host"],
)
TLS_CHAIN_MATCHES = Gauge(
    "tigerduck_tls_chain_matches",
    "1 when the host's validated chain shares a pin with its set in the "
    "current document (the stored set before any document), else 0.",
    ["set", "host"],
)
TLS_CHAIN_TRUSTED = Gauge(
    "tigerduck_tls_chain_trusted",
    "1 when the host's chain passed system trust at the last check, else 0.",
    ["set", "host"],
)
# The chain's subjects, validity and pins as a label, so an alert joined on
# it carries them to Discord. One series per host: a new chain replaces it.
TLS_CHAIN_INFO = Gauge(
    "tigerduck_tls_chain_info",
    "Always 1; the chain label describes the host's chain at the last check.",
    ["set", "host", "chain"],
)
TLS_PIN_DOCUMENT_EXPIRY = Gauge(
    "tigerduck_tls_pin_document_expiry_timestamp",
    "Unix time the served pin document expires; 0 before the first one.",
)
TLS_PIN_SET_EXPIRY = Gauge(
    "tigerduck_tls_pin_set_expiry_timestamp",
    "Unix time each stored pin set expires.",
    ["set"],
)
TLS_PINS_PUBLISHED = Counter(
    "tigerduck_tls_pins_published_total",
    "Documents published that changed the set; a re-sign changes none.",
    ["set"],
)

# --- Links (server/links/checker.py) ---

LINK_CHECK_OK = Gauge(
    "tigerduck_link_check_ok",
    "1 while an enabled link passes its check, 0 while it fails. Set from "
    "the links table at startup, so a restart keeps the alert state.",
    ["name"],
)
LINK_CHECK_LAST = Gauge(
    "tigerduck_link_check_last_timestamp",
    "Unix time each enabled link was last checked.",
    ["name"],
)
LINK_CHECK_FAILING = Gauge(
    "tigerduck_link_check_failing",
    "1 while a link fails, 0 once it recovers or is disabled. The failure "
    "label is the detail of the check that started the latest failure, "
    "stored on the link, so the alert's labels survive a restart.",
    ["name", "failure"],
)

# The failure label each link's failing series carries, at 1 or at 0.
_link_failures: dict[str, str] = {}
_link_names: set[str] = set()


def publish_link(name: str, *, ok: bool, checked_at: float | None) -> None:
    _link_names.add(name)
    LINK_CHECK_OK.labels(name=name).set(1 if ok else 0)
    if checked_at is None:
        LINK_CHECK_LAST.remove(name)
    else:
        LINK_CHECK_LAST.labels(name=name).set(checked_at)


def publish_link_failure(name: str, failure: str, *, failing: bool) -> None:
    """The failing series under `failure`, at 1 or at 0. At 0, not removed:
    the alert then resolves at once, with the labels it fired with."""
    exported = _link_failures.get(name)
    if exported is not None and exported != failure:
        LINK_CHECK_FAILING.remove(name, exported)
    _link_failures[name] = failure
    LINK_CHECK_FAILING.labels(name=name, failure=failure).set(1 if failing else 0)


def forget_link(name: str) -> None:
    """A disabled or deleted link: its failure goes to 0, the rest go."""
    _link_names.discard(name)
    LINK_CHECK_OK.remove(name)
    LINK_CHECK_LAST.remove(name)
    exported = _link_failures.get(name)
    if exported is not None:
        LINK_CHECK_FAILING.labels(name=name, failure=exported).set(0)


def published_links() -> frozenset[str]:
    return frozenset(_link_names | _link_failures.keys())


# --- Exposition ---


def start_metrics_server(port: int, host: str = "0.0.0.0") -> WSGIServer | None:
    """Serve /metrics on `host`:`port` from a daemon thread; port 0 serves
    nothing.

    `host` is an address or a name. In compose it is the backend's alias on
    the monitoring network, which resolves to the backend's address on that
    network alone, so the port is bound there and not on proxy-net or
    tigerduck-db.

    A host that doesn't resolve or a port that cannot be bound is logged and
    skipped rather than raised. The API matters more than its metrics, and a
    target Prometheus cannot scrape already shows up as down.
    """
    if port == 0:
        return None
    try:
        addr = _resolve(host)
        server, _thread = start_http_server(port, addr=addr)
    except (OSError, OverflowError) as exc:
        # OverflowError is what bind raises for a port outside 0-65535.
        logger.error("metrics.server_failed", host=host, port=port, error=str(exc))
        return None
    logger.info("metrics.serving", host=host, addr=addr, port=port)
    return server


def _resolve(host: str) -> str:
    """`host` as an IPv4 address, looked up if it's a name."""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return socket.gethostbyname(host)


def stop_metrics_server(server: WSGIServer | None) -> None:
    if server is None:
        return
    server.shutdown()
    server.server_close()
