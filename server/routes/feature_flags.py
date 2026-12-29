"""`GET /v4/me/flags` (docs/api-v4.md): the signed-in student's rollout flags."""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from server.auth.dependencies import CurrentAuthDep
from server.db import SessionDep
from server.feature_flags import flags_of
from server.http_cache import not_modified

router = APIRouter(prefix="/me/flags", tags=["feature-flags"])


@router.get("")
async def my_flags(request: Request, auth: CurrentAuthDep, session: SessionDep) -> Response:
    body = {"flags": await flags_of(session, request.app.state, auth.user_id)}
    etag = f'W/"{hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:32]}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if not_modified(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(body, headers=headers)
