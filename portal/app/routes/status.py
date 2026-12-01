"""Status JSON endpoints.

`/api/env` is split out from `/api/status` so the React layout can render
the nav and env badge without paying for the (slow) docker/postgres
health checks every time the SPA mounts.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..access import access_session
from ..status import (
    apns_config,
    backend_version,
    docker_containers,
    fcm_config,
    file_presence,
    llm_health,
    postgres_health,
)

router = APIRouter(prefix="/api")


@router.get("/env")
async def env_info(request: Request) -> JSONResponse:
    """Cheap config-only payload the layout needs on every page load."""
    s = request.app.state.settings
    return JSONResponse(
        {
            "env": s.env,
            "apns_env": s.apns_env,
            "log_level": s.log_level,
            "llm_base_url": s.llm_base_url,
            "skip_llm_probe": s.skip_llm_probe,
            "backend_public_url": s.backend_public_url,
            "portal_public_url": s.portal_public_url,
            "grafana_url": s.grafana_url,
            "host_lan_ips": s.host_lan_ips,
            "fcm_config": fcm_config(s.fcm_project_id, s.fcm_credentials_path),
            "apns_config": apns_config(
                s.apns_env, s.apns_team_id, s.apns_key_id, s.apns_key_path
            ),
            # The operator whose Access token this request carried; null in dev.
            "access": access_session(request),
        },
        # The body names the signed-in operator, so no shared cache in
        # front of the portal may keep it.
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/version")
async def version_info() -> JSONResponse:
    """The backend's version for the nav, without the checks /api/status runs.

    503 while the backend cannot answer, so the nav's query fails and retries.
    """
    version = await backend_version()
    return JSONResponse(version, status_code=200 if version["ok"] else 503)


@router.get("/status")
async def status_payload(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    # Fan checks out — independent + each has its own timeout, so the
    # serial worst-case (everything down) is ~11 s. gather drops it to
    # the longest single timeout (~3 s), which matters precisely when an
    # operator hits the status page to diagnose a hung stack.
    pg, llm, containers, version_info = await asyncio.gather(
        postgres_health(settings.database_url),
        llm_health(settings.llm_base_url, settings.llm_api_key),
        docker_containers(),
        backend_version(),
    )
    return JSONResponse(
        {
            "env": {
                "env": settings.env,
                "apns_env": settings.apns_env,
                "log_level": settings.log_level,
                "llm_base_url": settings.llm_base_url,
                "skip_llm_probe": settings.skip_llm_probe,
                "backend_public_url": settings.backend_public_url,
                "portal_public_url": settings.portal_public_url,
                "host_lan_ips": settings.host_lan_ips,
            },
            "containers": containers,
            "postgres": pg,
            "llm": llm,
            "backend_version": version_info,
            "secrets": {
                "apns_key": file_presence(settings.apns_key_path),
                "fcm_credentials": file_presence(settings.fcm_credentials_path),
            },
            "fcm_config": fcm_config(
                settings.fcm_project_id, settings.fcm_credentials_path
            ),
            "apns_config": apns_config(
                settings.apns_env,
                settings.apns_team_id,
                settings.apns_key_id,
                settings.apns_key_path,
            ),
        }
    )


# `/health` stays out of /api so external healthchecks (compose,
# Cloudflare, k8s) keep working without knowing about the SPA's url
# scheme. Liveness only — no DB hits.
liveness_router = APIRouter()


@liveness_router.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"})


_READY_DB_TIMEOUT_SECONDS = 2.0


@liveness_router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        return JSONResponse({"status": "fail"}, status_code=503)
    try:
        async with asyncio.timeout(_READY_DB_TIMEOUT_SECONDS):
            await pool.fetchval("SELECT 1")
    except Exception:
        return JSONResponse({"status": "fail"}, status_code=503)
    return JSONResponse({"status": "ok"})
