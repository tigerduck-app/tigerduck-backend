"""Portal config — pydantic-settings reads env at startup.

Cross-prefix: most keys are backend's `TIGERDUCK_*` (so a single .env
feeds both services), with a few portal-only keys under the
`TIGERDUCK_PORTAL_*` prefix.
"""
from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # --- Shared with backend (for the status page) ---
    env: str = "production"
    apns_env: str = ""
    # Needed to call the backend's internal endpoints (`/push-tick`),
    # which sit behind `require_shared_secret`. Same env var the backend
    # reads, so the shared .env supplies both.
    api_shared_secret: str = ""
    skip_llm_probe: bool = False
    llm_base_url: str = ""
    # The LLM server's Bearer key, for the status page's check only.
    llm_api_key: str = ""
    # The backend reads both at start too; the Course announcements page shows
    # shadow mode and links each announcement to Moodle.
    course_announcements_auto_apply: bool = False
    moodle_base_url: str = ""
    # The sync worker's Moodle budget; paces the Moodle page's Retry jobs.
    sync_job_requests_per_minute: int = Field(default=10, ge=1)
    # How lately the worker must have seen or pushed to a user's device to
    # run their jobs (server/syncjobs/devices.py); the Overview's queue light
    # counts by them.
    sync_job_device_active_days: int = 90
    sync_job_device_push_days: int = 14
    log_level: str = "INFO"
    database_url: str = ""
    apns_key_path: str = ""
    apns_team_id: str = ""
    apns_key_id: str = ""
    fcm_credentials_path: str = ""
    fcm_project_id: str = ""
    # For the API's Access JWT check (access.py); Grafana reads the same two.
    cf_access_team_domain: str = ""
    cf_access_aud: str = ""
    # Keys the reference a deregister's audit row keeps to the student id
    # (student_ids.deregister_reference); ./start.sh generates it into .env.
    deregister_reference_key: str = ""

    # Public URLs surfaced on the status page so an operator can hop
    # straight from "is it up?" to "open the thing." Defaults match
    # whatever print_stack_status would print: dev → localhost ports,
    # prod → proxy-net internal hostnames (override with the env vars
    # to point at your public DNS name).
    backend_public_url: str = ""
    portal_public_url: str = ""
    # Grafana's own root URL (GF_SERVER_ROOT_URL in docker-compose.yml), for
    # the sidebar's link.
    grafana_url: str = ""

    # Host LAN IPs threaded in by start.sh / _compose-files.sh — the
    # portal can't introspect the host network from inside the container.
    # Comma-separated input is parsed in from_env.
    host_lan_ips: list[str] = []

    @classmethod
    def from_env(cls) -> "Settings":
        """Map TIGERDUCK_* / TIGERDUCK_PORTAL_* env vars onto fields.

        Done manually (not via pydantic's prefix machinery) because we
        cross two prefixes. Keeps the field names clean.
        """
        import os

        env = os.environ
        # Unset counts as production (as in _compose-files.sh), so Access is checked.
        env_mode = env.get("TIGERDUCK_ENV") or "production"
        # Match _compose-files.sh's URL choices so the status page and
        # the start.sh stdout never disagree.
        if env_mode == "development":
            default_backend = "http://localhost:40000"
            default_portal = "http://localhost:40010"
            default_grafana = "http://localhost:40020/"
        else:
            default_backend = "http://tigerduck-internal:40000"
            default_portal = "http://tigerduck-portal:40010"
            default_grafana = "https://portal.tigerduck.app/grafana/"
        return cls(
            env=env_mode,
            apns_env=env.get("TIGERDUCK_APNS_ENV", ""),
            api_shared_secret=env.get("TIGERDUCK_API_SHARED_SECRET", ""),
            skip_llm_probe=(
                env.get("TIGERDUCK_SKIP_LLM_PROBE", "false").lower()
                in {"true", "1", "yes"}
            ),
            llm_base_url=env.get("TIGERDUCK_LLM_BASE_URL", ""),
            llm_api_key=env.get("TIGERDUCK_LLM_API_KEY", ""),
            course_announcements_auto_apply=(
                env.get("TIGERDUCK_COURSE_ANNOUNCEMENTS_AUTO_APPLY", "false").lower()
                in {"true", "1", "yes"}
            ),
            moodle_base_url=env.get("TIGERDUCK_MOODLE_BASE_URL", "https://moodle2.ntust.edu.tw"),
            sync_job_requests_per_minute=env.get("TIGERDUCK_SYNC_JOB_REQUESTS_PER_MINUTE", 10),
            sync_job_device_active_days=env.get("TIGERDUCK_SYNC_JOB_DEVICE_ACTIVE_DAYS", 90),
            sync_job_device_push_days=env.get("TIGERDUCK_SYNC_JOB_DEVICE_PUSH_DAYS", 14),
            log_level=env.get("TIGERDUCK_LOG_LEVEL", "INFO"),
            database_url=env.get("TIGERDUCK_DATABASE_URL", ""),
            apns_key_path=env.get("TIGERDUCK_APNS_KEY_PATH", ""),
            apns_team_id=env.get("TIGERDUCK_APNS_TEAM_ID", ""),
            apns_key_id=env.get("TIGERDUCK_APNS_KEY_ID", ""),
            fcm_credentials_path=env.get(
                "TIGERDUCK_FCM_CREDENTIALS_PATH", ""
            ),
            fcm_project_id=env.get("TIGERDUCK_FCM_PROJECT_ID", ""),
            cf_access_team_domain=env.get(
                "TIGERDUCK_CF_ACCESS_TEAM_DOMAIN", ""
            ).strip(),
            cf_access_aud=env.get("TIGERDUCK_CF_ACCESS_AUD", "").strip(),
            deregister_reference_key=env.get("TIGERDUCK_PORTAL_DEREGISTER_KEY", "").strip(),
            backend_public_url=env.get(
                "TIGERDUCK_BACKEND_PUBLIC_URL", default_backend
            ),
            portal_public_url=env.get(
                "TIGERDUCK_PORTAL_PUBLIC_URL", default_portal
            ),
            grafana_url=env.get("TIGERDUCK_GRAFANA_ROOT_URL") or default_grafana,
            host_lan_ips=[
                ip.strip()
                for ip in env.get("TIGERDUCK_HOST_LAN_IPS", "").split(",")
                if ip.strip()
            ],
        )
