"""`/v4/course-evaluations`: the captcha of NTUST's course evaluation, read
for a signed-in student (docs/api-v4.md). The apps fetch the captcha and post
the evaluation themselves; only the image comes here."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status

from server.auth.dependencies import CurrentAuthDep
from server.course_evaluations import captcha
from server.db import SessionDep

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
