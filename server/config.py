"""Application settings loaded from environment / .env."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SERVER_DIR.parent
# Every secret in .env.example holds a value with this in it.
EXAMPLE_PLACEHOLDER = "CHANGE_ME"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        env_prefix="TIGERDUCK_",
        extra="ignore",
        case_sensitive=False,
        # A refused setting stops startup, and the error would otherwise
        # print the settings' values, secrets included, into the logs.
        hide_input_in_errors=True,
    )

    # --- App ---
    # Unset means production, as for ./start.sh: development has to be asked
    # for, since it lets an empty shared secret through.
    env: Literal["development", "production"] = "production"
    log_level: str = "INFO"
    # Shared secret the admin endpoints check in X-Push-Token, on top of
    # being served on the admin listener only. Empty string disables the
    # check in development; production refuses to start without one.
    api_shared_secret: str = ""

    # --- Metrics ---
    # Port the Prometheus /metrics endpoint is served on. It is kept off the
    # API port on purpose: :40000 is forwarded to the internet by
    # nginx-proxy-manager. 0 disables the endpoint.
    metrics_port: int = 9000
    # Address (or name) the metrics port binds to. docker-compose.yml sets
    # the backend's alias on the internal monitoring network, which resolves
    # to its address on that network only; binding every interface would
    # also expose it to everything on proxy-net and tigerduck-db.
    metrics_host: str = "0.0.0.0"

    # --- Admin listener ---
    # Port of the operator endpoints (`POST /push-tick`,
    # `/v3/admin/sync-policies`), which the API port does not serve. 0 turns
    # them off.
    admin_port: int = 9001
    # Address (or name) it binds to. docker-compose.yml sets the backend's
    # alias on the internal admin network, which only the portal joins.
    admin_host: str = "127.0.0.1"

    # --- v3 user accounts / auth ---
    api_v3_base_path: str = "/v3"
    # The same accounts and data on the v4 wire (docs/api-v4.md).
    api_v4_base_path: str = "/v4"
    # HS256 signing key for access JWTs. Empty means /v3 auth is unconfigured
    # (login returns 503) in development; production refuses to start.
    auth_jwt_secret: str = ""
    # Separate HMAC-SHA-256 key for refresh-token hashing (key separation:
    # a leaked JWT secret must not let an attacker forge refresh hashes).
    auth_refresh_hmac_key: str = ""
    auth_access_token_ttl_seconds: int = 900  # 15 min
    auth_refresh_token_ttl_days: int = 90
    # Days an auth_sessions row is kept past its expiry, pruned nightly; with
    # the 90-day token, 97 from issue.
    auth_session_retention_days: int = 7
    # Days a session replaced by one the client has used is kept past its
    # replacement, which is most rows: an app renews every 15 minutes.
    auth_replaced_session_retention_days: int = Field(default=14, ge=1)
    # Days a device_active_days row and a version_reporting_days row are
    # kept, by their day.
    device_active_day_retention_days: int = 365
    version_report_retention_days: int = 365
    # Days a user_activity_5m row is kept, by the Taipei day of its bucket;
    # the day's count stays in active_users_daily.
    user_activity_retention_days: int = 365
    # Days a soft-deleted user_devices row is kept past its deleted_at, and a
    # push token past the last update that left it inactive or past its expiry.
    retired_device_retention_days: int = 365
    push_token_retention_days: int = 30
    # A token sent again this soon after it was replaced is taken for a late
    # duplicate of the request that replaced it. That changes only how the
    # send is recorded, in the logs and reuse_detected_at, never whether it
    # is rotated again or refused (`_handle_revoked_reuse`, `_rotate_again`).
    auth_refresh_reuse_grace_seconds: int = 60
    # Login rate limit: N attempts per window, applied independently to the
    # student_id and the client IP. Protects both against credential
    # stuffing and against our single server IP getting blocked by Moodle.
    auth_login_max_attempts: int = 5
    # The campus network shares a few addresses, so a small limit would let one student lock out all.
    auth_login_max_attempts_per_address: int = 100
    auth_login_window_seconds: int = 900
    # The reverse proxy's addresses and networks, comma-separated, as
    # uvicorn's --forwarded-allow-ips takes them. Only a request from one of
    # them has its X-Forwarded-For and X-Forwarded-Proto read, and the client
    # is the last X-Forwarded-For entry none of them is: the entries left of
    # it are the client's own, which it can write freely. Empty reads the
    # headers from nobody; docker-compose.yml sets production's.
    forwarded_allow_ips: str = ""
    # On, `POST /devices/anonymous` refuses every request that carries no
    # device secret the row holds or can bind (403 device_secret_invalid),
    # which ends what released apps without one can change (MIGRATE.md).
    device_secret_required: bool = False

    # --- Credential envelope encryption ---
    # key_id -> base64-encoded 32-byte AES-256 key. Multiple entries allow
    # key rotation: new rows encrypt with `credential_active_key_id`, old
    # rows decrypt with whichever key_id they were written under.
    # Env format: TIGERDUCK_CREDENTIAL_KEYS='{"v1":"<base64 32 bytes>"}'
    credential_keys: dict[str, str] = Field(default_factory=dict)
    credential_active_key_id: str = ""

    # --- Moodle token verification (login-time check only) ---
    # Must be the SAME instance the apps harvest the wstoken from
    # (moodle2.ntust.edu.tw) — a wstoken only validates on its issuing host.
    # `moodle.ntust.edu.tw` (no "2") does not resolve → login 503 'moodle_unreachable'.
    moodle_base_url: str = "https://moodle2.ntust.edu.tw"
    moodle_verify_timeout_seconds: float = 10.0
    # Default daily maintenance window (Asia/Taipei). During this window,
    # Moodle token-invalid / unreachable errors are treated as transient
    # and the sync job reschedules after the window ends (no notification).
    moodle_maintenance_start: str = "00:00"
    moodle_maintenance_end: str = "05:00"

    # --- Database ---
    # e.g. postgresql+asyncpg://tigerduck:password@localhost:5432/tigerduck
    database_url: str = Field(
        default="postgresql+asyncpg://tigerduck:tigerduck@localhost:5432/tigerduck"
    )
    database_echo: bool = False
    # Server-side limits on every pooled connection, so a stuck statement or
    # a transaction left open cannot hold a connection and its locks for
    # good; 0 turns one off. `db.lift_timeouts` lifts both for a transaction.
    database_statement_timeout_seconds: float = 30.0
    database_idle_in_transaction_timeout_seconds: float = 60.0

    # --- APNs ---
    apns_bundle_id: str = "org.ntust.app.TigerDuck"
    apns_team_id: str = ""
    apns_key_id: str = ""
    apns_key_path: Path = SERVER_DIR / "secrets" / "apns_auth_key.p8"
    # "development" talks to api.sandbox.push.apple.com (debug builds via Xcode)
    # "production" talks to api.push.apple.com (TestFlight / App Store)
    apns_env: Literal["development", "production"] = "development"
    # How long an unused APNs connection stays open. Apple asks providers to
    # reuse a connection rather than reconnect per batch (and may block one
    # that keeps opening and closing as a denial-of-service); aioapns on its
    # own closes after 10s, shorter than every scheduler tick that sends.
    apns_connection_idle_seconds: int = 600
    # Cap on a single APNs send. aioapns waits for the answer with no
    # timeout, and a connection that died silently is only noticed when TCP
    # gives up, minutes later — a stall the non-overlapping push tick would
    # wait out. On timeout the connection is dropped and the next send opens
    # a new one.
    apns_send_timeout_seconds: float = 15.0

    # --- App Store Connect ---
    # A team API key with the Developer role, read for the newest TestFlight
    # builds (server/app_home/testflight.py). With an empty id they are not
    # read. In server/signing, which the portal does not mount.
    app_store_connect_key_id: str = ""
    app_store_connect_issuer_id: str = ""
    app_store_connect_key_path: Path = SERVER_DIR / "signing" / "app_store_connect.p8"
    app_store_app_id: str = "6761084888"
    testflight_refresh_interval_minutes: int = Field(default=10, ge=1)

    # --- FCM (Android) ---
    # Firebase project id. Empty string means "use the recording stub" in
    # development, same convention as APNs; production refuses to start
    # without it or the file below.
    fcm_project_id: str = ""
    # Path to the service-account JSON downloaded from the Firebase console.
    # When the file is missing, development falls back to RecordingFcmSender.
    fcm_credentials_path: Path = SERVER_DIR / "secrets" / "fcm_service_account.json"
    # Timeout of each HTTP request firebase-admin makes (its `httpTimeout`
    # app option; 120s when unset). Google asks for at least 10s.
    fcm_http_timeout_seconds: float = 10.0
    # Hard cap on a single FCM send, waited on from the event loop. Without
    # it a stuck token-mint or unreachable googleapis lookup blocks the
    # bulletin_dispatch tick indefinitely and APScheduler skips every
    # following tick. Keep it above twice fcm_http_timeout_seconds:
    # firebase-admin retries a timed-out request once, and a send this cap
    # abandons keeps running on its thread and may still be delivered.
    fcm_send_timeout_seconds: float = 30.0


    # --- Sync change log retention ---
    # Entries older than this are purged; clients further behind than the
    # purge watermark get HTTP 410 and full-sync.
    sync_changelog_retention_days: int = 30
    # Finished sync_runs older than this are deleted nightly. Only operators
    # read them; Loki keeps the logs as long.
    sync_history_retention_days: int = 365
    # sync_log_entries, the detail of each run and upload, are deleted sooner.
    sync_log_retention_days: int = Field(default=90, ge=1)
    # /sync/full asks for the current term's roster when none arrived for
    # this long: only the apps can read course selection.
    sync_roster_request_days: int = Field(default=7, ge=1)

    # --- Server-side sync jobs (Phase 3) ---
    sync_job_tick_seconds: int = 30
    # Max jobs claimed per tick by ONE worker.
    sync_job_batch_size: int = 5
    # Jobs one worker runs at once, never two of one user. They share the
    # request budget below, so more in flight only fills the time a job
    # spends waiting on a slow Moodle answer.
    sync_job_concurrency: int = Field(default=2, ge=1)
    # Moodle requests a minute across the sync worker, evenly spaced, for the
    # school behind our single egress IP. An HTTP 429 holds every request
    # back for sync_job_backoff_base_seconds.
    sync_job_requests_per_minute: int = Field(default=10, ge=1)
    # Cap on `status='running'` rows ACROSS all workers — counted before
    # claiming so multiple instances can't collectively hammer the school
    # APIs from our single egress IP.
    sync_job_global_concurrency: int = 5
    sync_job_stale_lock_minutes: int = 10
    # Retriable-failure backoff: base * 2^(attempts-1), capped.
    sync_job_backoff_base_seconds: int = 300
    sync_job_backoff_cap_seconds: int = 3600
    # A user's jobs wait unless a device with TigerSync on was seen within
    # the first or took a standard push within the second. The first matches
    # auth_refresh_token_ttl_days: a device that can still sign in counts.
    sync_job_device_active_days: int = 90
    sync_job_device_push_days: int = 14
    # Moodle webservice fetch timeout (sync worker, not login verify).
    moodle_fetch_timeout_seconds: float = 20.0

    # --- User push pipeline (Phase 4) ---
    # How often the pipeline looks for due jobs: the most a job waits past
    # its fire_at when the queue is empty. A Live Activity's end is one of
    # them, so this is how long a finished class can stay on screen. Each
    # tick drains every due job, `push_pipeline_batch_size` at a time.
    push_pipeline_tick_seconds: int = 5
    push_pipeline_batch_size: int = 10
    push_job_stale_lock_minutes: int = 5
    # Delay before a job with still-pending deliveries gets another round.
    push_retry_round_delay_seconds: int = 60
    # Finished push_jobs, with their push_deliveries, are deleted this long
    # after they were created.
    push_job_retention_days: int = 365
    # Portal audit rows (admin_audit.py) older than this are deleted daily.
    admin_audit_retention_days: int = 1095
    # The accounts the portal deleted, which the backend deletes again as it
    # starts (server/auth/deletions.py); a volume both mount (docker-compose.yml).
    account_deletions_log: Path = Path("/var/lib/tigerduck/deletions/deletions.jsonl")
    # Pre-send check (push/presend.py). An assignment reminder or countdown
    # start whose submission state nobody could confirm is retried this often
    # until this long after its fire time, and then cancelled.
    push_presend_retry_seconds: int = 60
    push_presend_grace_minutes: int = 10
    # Budget for the check's Moodle call and the timeout of each of its
    # requests, independent of moodle_fetch_timeout_seconds. Running out of
    # it opens the tick's breaker.
    push_presend_timeout_seconds: float = 5.0
    # An assignment reminder leaves out a device that the assignment's
    # countdown start reached at most this long before the reminder's fire
    # time, once the app registered the activity it started; 0 turns that off.
    # A lead time equal to the offset gives both one fire time and the start
    # goes first, so this only takes in a start that fired a little ahead,
    # far short of the 30 minutes between the app's lead times (1 to 8 hours,
    # in half hours) and any other reminder offset. It ships off: 300 turns it
    # on once a start's alert is heard to sound on a device (MIGRATE.md).
    push_countdown_dedupe_window_seconds: int = 0
    # How often push/session_reauth.py looks for devices left without a
    # session, to ask them to sign in again; 0 turns the pushes off.
    session_reauth_scan_interval_seconds: int = 600

    # --- Submission status probe (v2.1.0) ---
    # Only assignments due within this many hours either side of now get
    # probed, and those with an extension; the answer also carries the
    # student's extension, granted before the due date or after. The Moodle API is
    # one request per assignment, so a full sweep would multiply load by the
    # user's whole assignment count on every sync tick; only assignments
    # about to enter a reminder window need an accurate answer. It reaches past
    # the largest reminder the apps offer, 48 h before the due time, by more
    # than an assignment sync interval (8 h), so a submission made before that
    # reminder is probed before it fires; at 48 h the reminder always went out.
    submission_status_window_hours: int = 72
    submission_status_max_concurrency: int = 4

    # --- Assignment reminders (Phase 4a) ---
    assignment_reminder_scan_interval_seconds: int = 300
    # How often push/reminders.py asks the devices of a user sent a reminder
    # whose due time has passed to sync, so the app removes it: within a
    # minute of the due time with the pipeline's tick. 0 turns it off.
    assignment_due_wake_interval_seconds: int = 30
    # Server-side default when a user has no `notification` settings
    # document. Deliberately lighter than the client's six-offset default.
    assignment_reminder_default_offsets_hours: list[float] = Field(
        default_factory=lambda: [24.0, 2.0]
    )
    # Assignments due further out than this are picked up by a later scan;
    # offsets larger than the window are unsupported (the reminder would
    # be born in the past).
    assignment_reminder_window_hours: int = 168

    # --- Classes ---
    # The school's zone, for the class Live Activity's day and the terms.
    course_reminder_timezone: str = "Asia/Taipei"
    # NTUST period number → local class start time (HH:MM), for the course
    # announcement extractor.
    course_period_start_times: dict[str, str] = Field(
        default_factory=lambda: {
            "1": "08:10",
            "2": "09:10",
            "3": "10:20",
            "4": "11:20",
            "5": "12:20",
            "6": "13:20",
            "7": "14:20",
            "8": "15:30",
            "9": "16:30",
            "10": "17:30",
            "A": "18:25",
            "B": "19:20",
            "C": "20:15",
            "D": "21:10",
        }
    )

    # --- TLS pin document (server/tls_pins/) ---
    # Ed25519 private key that signs the document, as PKCS #8 PEM named
    # `tls-pins-<key_id>.pem` (scripts/generate_tls_pin_key.py writes one),
    # in server/signing, which only the backend mounts. Without the file the
    # backend publishes nothing.
    tls_pin_signing_key_path: Path | None = (
        SERVER_DIR / "signing" / "tls-pins-td-pins-2026a.pem"
    )
    # How often the pin watcher checks every monitored host; 0 turns it off.
    tls_pin_watch_interval_seconds: int = 3600
    # Cap on one host's check, each TLS connection and AIA fetch included.
    tls_pin_watch_timeout_seconds: float = 30.0

    # --- Bulletins ---
    bulletin_list_url: str = (
        "https://bulletin.ntust.edu.tw/p/403-1045-1391-1.php"
    )
    bulletin_scrape_interval_seconds: int = 600   # 10 min
    bulletin_process_interval_seconds: int = 60
    bulletin_dispatch_interval_seconds: int = 60
    # Phase 4c: user-level (logged-in) bulletin fan-out via push_jobs.
    bulletin_user_dispatch_interval_seconds: int = 60
    bulletin_user_dispatch_batch_size: int = 10
    # Rows whose last_seen_at is older than N scrape cycles get is_deleted=true.
    bulletin_stale_cycles: int = 3
    # Max processing retries before giving up on a bulletin.
    bulletin_max_process_attempts: int = 3
    # Delete is_deleted=true rows this old to keep the table bounded. Rows
    # still visible on the bulletin board keep refreshing last_seen_at and
    # stay forever; only the ones that fell off the list and aged out go.
    bulletin_retention_days: int = 365
    # bulletin_user_matches older than this are deleted; the bulletin's
    # bulletin_user_match_runs row stays, so it is never matched again.
    bulletin_match_retention_days: int = 365
    # More CA certificates for bulletin fetches, PEM, on top of certifi's roots
    # and server/bulletins/ntust_intermediates.pem: for a CA NTUST moves to
    # before a release bundles it. A root in it becomes a trust anchor.
    bulletin_ca_bundle: Path | None = None

    # --- Links (`/links/{name}`, server/links/) ---
    # Hosts a link may redirect to, each with its subdomains; checked when a
    # target is saved, when it is served and on every hop the checker follows.
    links_allowed_hosts: list[str] = Field(default_factory=lambda: ["ntust.edu.tw"])
    # How often the checker looks for links due a check; 0 turns it off.
    link_check_tick_seconds: int = 60

    # --- Course catalog (`/v3/course-catalog`, server/course_catalog/) ---
    # How often the catalog is refreshed from NTUST's course query, first one
    # interval after start; 0 turns it off. en is swept on the day's first
    # run after 05:00 Taipei time.
    course_catalog_refresh_interval_minutes: int = Field(default=120, ge=0)

    # --- School calendar (`/v4/calendar/school-events`) ---
    # How often the school's published calendar is read again, first at
    # start; 0 turns it off.
    school_events_refresh_interval_minutes: int = Field(default=360, ge=0)

    # --- Course announcements (server/course_announcements/) ---
    # The classifier service (deploy/launchd/ai.tigerduck.classifier.plist),
    # e.g. http://host.docker.internal:40002. Empty turns course announcements
    # off: no course news forum is polled.
    announcement_classifier_url: str = ""
    # Moodle requests a minute for the course news forums, on a budget of their
    # own beside sync_job_requests_per_minute.
    course_announcement_requests_per_minute: int = Field(default=20, ge=1)
    # On, a course change extracted from an announcement that passes every
    # check is written to course_changes; off, every one waits for review in
    # the portal. Read at start.
    course_announcements_auto_apply: bool = False
    # Days after its term's last day (semester_terms.end_date) a course
    # announcement keeps its text, and its extractions' output and items'
    # evidence, which quote it. A term with no semester_terms row keeps them.
    announcement_text_retention_days: int = 365

    # --- Course evaluations (`/v4/course-evaluations`, server/course_evaluations/) ---
    # The captcha reader (ocr/, the captcha-ocr service in docker-compose.yml),
    # e.g. http://captcha-ocr:40003. Empty answers 503, and the apps ask the
    # student to type the code.
    captcha_ocr_url: str = ""

    # --- LLM (OpenAI-compatible endpoint: llama.cpp, Gemini, vLLM, ...) ---
    llm_base_url: str = "http://localhost:8080/v1"
    llm_api_key: str = "sk-local"
    llm_model: str = "qwen3.5-9b"
    # Generous because a server sharing one GPU across concurrent requests
    # slows each of them, so per-request latency grows with the backfill
    # `--concurrency`.
    llm_timeout_seconds: float = 120.0
    llm_max_retries: int = 2
    llm_temperature: float = 0.2
    # Dev-only escape hatch: when true, server/main.py's _wait_for_llm
    # returns immediately instead of polling the LLM /models endpoint
    # for up to 60s. Useful when iterating locally without an LLM server
    # running (e.g. UI / push work that doesn't touch bulletins). The
    # bulletin classification job still tries the LLM on its own ticks
    # and self-heals once the LLM server is back up.
    skip_llm_probe: bool = False

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if self.env != "production":
            return self
        secrets = {
            "TIGERDUCK_API_SHARED_SECRET": self.api_shared_secret,
            "TIGERDUCK_AUTH_JWT_SECRET": self.auth_jwt_secret,
            "TIGERDUCK_AUTH_REFRESH_HMAC_KEY": self.auth_refresh_hmac_key,
            "TIGERDUCK_CREDENTIAL_KEYS": "".join(self.credential_keys.values()),
            "TIGERDUCK_DATABASE_URL": self.database_url,
        }
        refused = [
            name
            for name, value in secrets.items()
            if not value or EXAMPLE_PLACEHOLDER in value
        ]
        if refused:
            raise ValueError(
                f"{', '.join(refused)} must be set in production, and not to "
                f"the {EXAMPLE_PLACEHOLDER} placeholder from .env.example. An "
                "unset TIGERDUCK_ENV means production; for local development "
                "set TIGERDUCK_ENV=development."
            )
        return self

    @property
    def apns_topic_live_activity(self) -> str:
        return f"{self.apns_bundle_id}.push-type.liveactivity"


def get_settings() -> Settings:
    return Settings()


def require_readable_files(settings: Settings) -> None:
    """Fails startup on a configured file this process cannot read. A missing
    key file turns its feature off (in development only for APNs and FCM,
    `server/push/router.py`), but one hidden by its permissions, as after a
    change of the container's user, must not do that silently."""
    files = {
        "TIGERDUCK_APNS_KEY_PATH": settings.apns_key_path,
        "TIGERDUCK_FCM_CREDENTIALS_PATH": settings.fcm_credentials_path,
        "TIGERDUCK_TLS_PIN_SIGNING_KEY_PATH": settings.tls_pin_signing_key_path,
        "TIGERDUCK_APP_STORE_CONNECT_KEY_PATH": settings.app_store_connect_key_path,
        "TIGERDUCK_BULLETIN_CA_BUNDLE": settings.bulletin_ca_bundle,
    }
    for name, path in files.items():
        if path is None:
            continue
        try:
            path.open("rb").close()
        except FileNotFoundError:
            # The bundle has no default, so a missing one was asked for.
            if name == "TIGERDUCK_BULLETIN_CA_BUNDLE":
                raise RuntimeError(f"{name} names {path}, which does not exist") from None
        except OSError as exc:
            raise RuntimeError(
                f"{name} names {path}, which this process cannot read: {exc.strerror}"
            ) from None
