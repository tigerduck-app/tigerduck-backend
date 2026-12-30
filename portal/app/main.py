"""TigerDuck Backend Portal — FastAPI entrypoint.

Serves a React SPA (built by `portal/web` and copied to `web/dist`)
plus a JSON API under `/api/*` that the SPA consumes. Stateless:
postgres is owned by the backend container, status data is fetched on
each request. Every `/api/*` request must carry a valid Cloudflare
Access JWT outside development (`access.py`); the static bundle and
`/health` carry no data and are served to anyone.

Routing order matters:
  1. `/static/*` — favicon + logo (legacy assets the layout still uses)
  2. `/assets/*` — Vite-built JS/CSS hashed bundles
  3. `/api/*`  — JSON endpoints
  4. `/health` — liveness (outside /api so external probes don't need
                 to know about the SPA's URL scheme)
  5. anything else → `index.html` so the React Router can handle it
                     (client-side routes like /logs, /backup, etc.)
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .access import build_verifier, require_access
from .config import Settings
from .db import close_pool, open_pool
from .restore import journal_deletions, journal_on_a_timer
from .routes import (
    academic_calendar,
    app_home,
    announcement,
    app_minimums,
    app_versions,
    audit,
    backup,
    backup_status,
    course_announcements,
    course_changes,
    crashes,
    custom_push,
    deregister,
    device_lists,
    device_page,
    devices,
    feature_flags,
    pen_pal_reports,
    links,
    logs,
    moodle,
    overview,
    review_inbox,
    status,
    student,
    students,
    tls_pins,
    trends,
    users,
)


_APP_DIR = Path(__file__).resolve().parent
_STATIC_DIR = _APP_DIR / "static"
# web/ lives one level up from app/ in the source tree. Inside the
# container both end up under /app per the Dockerfile COPY layout.
_WEB_DIST = _APP_DIR.parent / "web" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.settings = Settings.from_env()
    app.state.access_verifier = build_verifier(app.state.settings)
    # Operator routes read/write postgres directly over tigerduck-db.
    await open_pool(app)
    journal = None
    if app.state.pool is not None:
        await journal_deletions(app.state.pool)
        journal = asyncio.create_task(journal_on_a_timer(app.state.pool))
    try:
        yield
    finally:
        if journal is not None:
            journal.cancel()
        await close_pool(app)


# The schema and docs pages sit outside /api, so they would skip the Access check.
app = FastAPI(
    title="TigerDuck Backend Portal",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

def _without_query(record: logging.LogRecord) -> bool:
    """Leaves the query string out of the access log, which is kept for a year: a search in one can
    name a student."""
    if isinstance(record.args, tuple) and len(record.args) == 5:
        client, method, path, version, status = record.args
        record.args = (client, method, str(path).split("?", 1)[0], version, status)
    return True


logging.getLogger("uvicorn.access").addFilter(_without_query)

# The last one added runs first, so the restore gate answers only after Access.
app.middleware("http")(backup.hold_requests_during_restore)
app.middleware("http")(require_access)

# Legacy static assets (favicon, logo) — kept at /static so deep links
# from earlier portal versions (e.g. bookmarked icons) still resolve.
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

# Vite emits hashed bundles into web/dist/assets/. Only mount it if
# the build artifact exists so `npm run dev` (which serves assets via
# its own dev server at :5173) doesn't crash the portal on startup.
if (_WEB_DIST / "assets").exists():
    app.mount(
        "/assets",
        StaticFiles(directory=str(_WEB_DIST / "assets")),
        name="assets",
    )

app.include_router(academic_calendar.router)
app.include_router(course_changes.router)
app.include_router(course_announcements.router)
app.include_router(review_inbox.router)
app.include_router(status.router)
app.include_router(status.liveness_router)
app.include_router(logs.router)
app.include_router(backup.router)
app.include_router(backup_status.router)
app.include_router(announcement.router)
app.include_router(custom_push.router)
app.include_router(deregister.router)
app.include_router(devices.router)
app.include_router(device_lists.router)
app.include_router(links.router)
app.include_router(moodle.router)
app.include_router(audit.router)
app.include_router(tls_pins.router)
app.include_router(users.router)
app.include_router(app_versions.router)
app.include_router(app_minimums.router)
app.include_router(overview.router)
app.include_router(students.router)
app.include_router(student.router)
app.include_router(device_page.router)
app.include_router(crashes.router)
app.include_router(app_home.router)
app.include_router(feature_flags.router)
app.include_router(pen_pal_reports.router)
app.include_router(trends.router)


@app.get("/{full_path:path}", include_in_schema=False)
async def spa(full_path: str, request: Request):
    """SPA catch-all.

    Falls through every other route (mounts and APIRouters are matched
    first, FastAPI evaluates routes in registration order). Anything
    that reaches here is treated as a client-side route — we return
    the same index.html and let React Router pick the view.

    If the bundle hasn't been built yet, return a clear instruction
    instead of a 500 so a fresh checkout knows what to do.
    """
    # Defensive: in case a path slips past the /api router (typo, version
    # skew between SPA and backend), 404 instead of returning the SPA
    # shell as JSON — the SPA would just render a "Page not found" view.
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "not found"}, status_code=404)

    index = _WEB_DIST / "index.html"
    if not index.exists():
        return JSONResponse(
            {
                "detail": (
                    "Portal SPA bundle not found. Run `npm run build` in "
                    "portal/web/ (the Dockerfile does this automatically)."
                )
            },
            status_code=503,
        )
    # Each build renames the page chunks the shell loads, so a cached shell
    # would ask for files a deploy removed.
    return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})
