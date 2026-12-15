"""`/v4/course-evaluations`: the captcha of NTUST's course evaluation, read
for a signed-in student (docs/api-v4.md). The apps fetch the captcha and post
the evaluation themselves; only the image comes here."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status

from server.auth.dependencies import CurrentAuthDep
from server.course_evaluations import captcha
from server.db import SessionDep

router = APIRouter(prefix="/course-evaluations", tags=["course-evaluations"])


@router.post("/captcha")
async def read_captcha(
    request: Request, response: Response, auth: CurrentAuthDep, session: SessionDep
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    reader: captcha.CaptchaReader | None = request.app.state.captcha_reader
    if reader is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "captcha_unavailable")
    image = bytearray()
    async for chunk in request.stream():
        image += chunk
        if len(image) > captcha.MAX_IMAGE_BYTES:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_captcha")
    if not captcha.readable_png(bytes(image)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_captcha")
    try:
        code = await captcha.read_for(session, auth.user_id, bytes(image), reader)
    except captcha.CaptchaUnavailable:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "captcha_unavailable") from None
    return {"code": code}
