"""`/v4/course-evaluations` (docs/api-v4.md): the captcha of NTUST's course
evaluation, read for a signed-in student; the rules the apps read its pages
by; and the pages they could not read. The apps fetch the pages and post the
evaluation themselves."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, Response, status

from server.auth.dependencies import CurrentAuthDep
from server.course_evaluations import captcha, reports, rules
from server.db import SessionDep
from server.http_cache import not_modified

router = APIRouter(prefix="/course-evaluations", tags=["course-evaluations"])

# On every answer, refusals included (docs/api-v4.md).
_NO_STORE = {"Cache-Control": "no-store"}


def _refused(code: int, error: str) -> HTTPException:
    return HTTPException(code, error, headers=_NO_STORE)


@router.post("/captcha")
async def read_captcha(
    request: Request, response: Response, auth: CurrentAuthDep, session: SessionDep
) -> dict:
    response.headers.update(_NO_STORE)
    reader: captcha.CaptchaReader | None = request.app.state.captcha_reader
    if reader is None:
        raise _refused(status.HTTP_503_SERVICE_UNAVAILABLE, "captcha_unavailable")
    # The sign-in check's connection goes back to the pool while the upload arrives.
    await session.commit()
    image = bytearray()
    async for chunk in request.stream():
        image += chunk
        if len(image) > captcha.MAX_IMAGE_BYTES:
            raise _refused(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_captcha")
    if not captcha.readable_png(bytes(image)):
        raise _refused(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_captcha")
    try:
        code = await captcha.read_for(session, auth.user_id, bytes(image), reader)
    except captcha.CaptchaUnavailable:
        raise _refused(status.HTTP_503_SERVICE_UNAVAILABLE, "captcha_unavailable") from None
    except HTTPException as refusal:
        refusal.headers = {**(refusal.headers or {}), **_NO_STORE}
        raise
    return {"code": code}


@router.get("/rules")
async def read_rules(if_none_match: Annotated[str | None, Header()] = None) -> Response:
    """Unauthenticated: the apps read the school's pages before any TigerDuck
    sign-in, and the rules hold nothing of anyone's."""
    headers = {"Cache-Control": "no-cache", "ETag": rules.ETAG}
    if not_modified(if_none_match, rules.ETAG):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=rules.BODY, media_type="application/json", headers=headers)


@router.post("/reports", status_code=status.HTTP_204_NO_CONTENT)
async def report_page(report: reports.ReportIn, auth: CurrentAuthDep, session: SessionDep) -> None:
    await reports.store(session, auth.user_id, report)
