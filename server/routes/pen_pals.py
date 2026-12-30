"""`/v4/pen-pals`: the persistent link, requests, blocks and reports, pairing by
a one-time code, the list, a student's own switches, ending a pairing and what
a pen pal reads (docs/api-v4.md)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator

from server.auth.dependencies import CurrentAuthDep
from server.db import SessionDep, storable_text
from server.http_cache import not_modified
from server.pen_pals import codes, links, pairings, requests, shared
from server.routes.auth import _client_ip

router = APIRouter(prefix="/pen-pals", tags=["pen-pals"])

_NO_STORE = {"Cache-Control": "no-store"}
#: The one page in a browser that may read an answer of these routes.
_SHARE_PAGE = {"Access-Control-Allow-Origin": "https://share.tigerduck.app", "Vary": "Origin"}


# In a body, never in an address, which the access log keeps.
StudentID = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9]{1,20}$"),
    AfterValidator(str.upper),
]


class StudentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: StudentID


class RefuseBody(StudentBody):
    block: StrictBool = False


class ReportBody(StudentBody):
    reason: Literal["harassment", "impersonation", "other"]
    details: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=500), AfterValidator(storable_text)
    ] = ""
    block: StrictBool = True


class CodeBody(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class Allow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    live_class_table: StrictBool | None = None
    latest_class_table: StrictBool | None = None
    past_class_tables: StrictBool | None = None
    clubs: StrictBool | None = None
    assignments: StrictBool | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _true_or_false(cls, value: object) -> object:
        if value is None:
            raise ValueError("a switch is true or false")
        return value


class SwitchesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow: Allow


@router.post("/codes", status_code=status.HTTP_201_CREATED)
async def issue_code(auth: CurrentAuthDep, session: SessionDep, response: Response):
    response.headers.update(_NO_STORE)
    return await codes.issue(session, auth.user_id)


@router.post("/codes/look")
async def look_at_code(body: CodeBody, request: Request, auth: CurrentAuthDep, session: SessionDep):
    return await codes.look(session, auth.user_id, body.code, request.app.state.pen_pal_code_limiter)


@router.options("/codes/inviter", include_in_schema=False)
async def allow_the_share_page() -> Response:
    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={
            **_SHARE_PAGE,
            "Access-Control-Allow-Methods": "POST",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Max-Age": "600",
        },
    )


@router.post("/codes/inviter")
async def read_inviter(body: CodeBody, request: Request, session: SessionDep) -> JSONResponse:
    """Without a session, for the page a pairing link opens in a browser."""
    headers = {**_NO_STORE, **_SHARE_PAGE}
    try:
        found = await codes.inviter(
            session, body.code, _client_ip(request), request.app.state.pen_pal_inviter_limiter
        )
    except HTTPException as refused:
        raise HTTPException(refused.status_code, refused.detail, headers=headers) from None
    return JSONResponse(found, headers=headers)


@router.post("/codes/ask")
async def ask_with_code(body: CodeBody, request: Request, auth: CurrentAuthDep, session: SessionDep):
    state = request.app.state
    return await codes.ask(session, auth.user_id, body.code, state.pen_pal_code_limiter, state.pen_pal_send_limiter)


@router.post("/codes/withdraw", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_request(body: CodeBody, auth: CurrentAuthDep, session: SessionDep) -> None:
    await codes.withdraw(session, auth.user_id, body.code)


@router.get("/codes/{code_id}")
async def read_code(code_id: uuid.UUID, auth: CurrentAuthDep, session: SessionDep):
    return await codes.read_own(session, auth.user_id, code_id)


@router.post("/codes/{code_id}/accept")
async def accept_request(code_id: uuid.UUID, auth: CurrentAuthDep, session: SessionDep):
    answer = await codes.accept(session, auth.user_id, code_id)
    if isinstance(answer, str):
        # Returned, so the session commits the code this refusal spent.
        return JSONResponse({"error": answer}, status.HTTP_409_CONFLICT)
    return answer


@router.delete("/codes/{code_id}", status_code=status.HTTP_204_NO_CONTENT)
async def take_code_back(code_id: uuid.UUID, auth: CurrentAuthDep, session: SessionDep) -> None:
    await codes.take_back(session, auth.user_id, code_id)


def _conditional(body: dict, if_none_match: str | None) -> Response:
    """`body` with its version, under that version as its ETag."""
    answered = shared.version(body)
    headers = {"ETag": f'W/"{answered}"', "Cache-Control": "private, no-cache"}
    if not_modified(if_none_match, headers["ETag"]):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return JSONResponse({**body, "version": answered}, headers=headers)


@router.get("")
async def list_pen_pals(
    auth: CurrentAuthDep,
    session: SessionDep,
    if_none_match: Annotated[str | None, Header()] = None,
):
    await shared.one_view(session)
    found = await shared.listed(session, auth.user_id, datetime.now(UTC))
    last = await pairings.last_sharing_device(session, auth.user_id, auth.device_id)
    waiting = await requests.waiting(session, auth.user_id)
    return _conditional(
        {"pen_pals": found, "last_sharing_device": last, "received_requests": waiting}, if_none_match
    )


@router.get("/link")
async def show_link(auth: CurrentAuthDep, session: SessionDep, response: Response):
    response.headers.update(_NO_STORE)
    return await links.show(session, auth.user_id)


@router.post("/link/reset")
async def reset_link(auth: CurrentAuthDep, session: SessionDep, response: Response):
    response.headers.update(_NO_STORE)
    return await links.show(session, auth.user_id, reset=True)


@router.get("/requests")
async def list_requests(
    auth: CurrentAuthDep,
    session: SessionDep,
    if_none_match: Annotated[str | None, Header()] = None,
):
    return _conditional(await requests.listed(session, auth.user_id), if_none_match)


@router.post("/requests")
async def send_request(body: StudentBody, request: Request, auth: CurrentAuthDep, session: SessionDep):
    return await requests.send(
        session, auth.user_id, body.student_id, requests.STUDENT_ID, request.app.state.pen_pal_send_limiter
    )


@router.post("/requests/withdraw", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_sent_request(body: StudentBody, auth: CurrentAuthDep, session: SessionDep) -> None:
    await requests.withdraw(session, auth.user_id, body.student_id)


@router.post("/requests/{request_id}/accept")
async def accept_received_request(request_id: uuid.UUID, auth: CurrentAuthDep, session: SessionDep):
    return await requests.accept(session, auth.user_id, request_id)


@router.post("/requests/refuse", status_code=status.HTTP_204_NO_CONTENT)
async def refuse_received_request(body: RefuseBody, auth: CurrentAuthDep, session: SessionDep) -> None:
    await requests.refuse(session, auth.user_id, body.student_id, block=body.block)


@router.get("/blocks")
async def list_blocks(auth: CurrentAuthDep, session: SessionDep):
    return {"blocks": await requests.blocked(session, auth.user_id)}


@router.post("/blocks/remove", status_code=status.HTTP_204_NO_CONTENT)
async def unblock(body: StudentBody, auth: CurrentAuthDep, session: SessionDep) -> None:
    await requests.unblock(session, auth.user_id, body.student_id)


@router.post("/reports", status_code=status.HTTP_204_NO_CONTENT)
async def report_student(body: ReportBody, auth: CurrentAuthDep, session: SessionDep) -> None:
    await requests.report(session, auth.user_id, body.student_id, body.reason, body.details, block=body.block)


async def _read(kind: str, pairing_id: uuid.UUID, viewer: uuid.UUID, session, if_none_match: str | None) -> Response:
    await shared.one_view(session)
    pairing = await shared.pairing_of(session, viewer, pairing_id)
    if pairing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "pen_pal_not_found")
    owner = pairing.other(viewer)
    refused = shared.refusal(pairing, viewer, await shared.sharing(session, {viewer, owner}), kind)
    if refused is not None:
        # Before the ETag: an old one never turns a refusal into a 304.
        paused = refused == "paused"
        raise HTTPException(status.HTTP_409_CONFLICT if paused else status.HTTP_403_FORBIDDEN, refused)
    read = await shared.bodies(session, {kind: {owner: pairing.allowed_by(owner)}}, datetime.now(UTC))
    return _conditional(read[kind][owner], if_none_match)


@router.get("/{pairing_id}/class-table")
async def read_class_table(
    pairing_id: uuid.UUID,
    auth: CurrentAuthDep,
    session: SessionDep,
    if_none_match: Annotated[str | None, Header()] = None,
):
    return await _read(shared.CLASS_TABLE, pairing_id, auth.user_id, session, if_none_match)


@router.get("/{pairing_id}/clubs")
async def read_clubs(
    pairing_id: uuid.UUID,
    auth: CurrentAuthDep,
    session: SessionDep,
    if_none_match: Annotated[str | None, Header()] = None,
):
    return await _read(shared.CLUBS, pairing_id, auth.user_id, session, if_none_match)


@router.get("/{pairing_id}/assignments")
async def read_assignments(
    pairing_id: uuid.UUID,
    auth: CurrentAuthDep,
    session: SessionDep,
    if_none_match: Annotated[str | None, Header()] = None,
):
    return await _read(shared.ASSIGNMENTS, pairing_id, auth.user_id, session, if_none_match)


@router.patch("/{pairing_id}")
async def set_switches(pairing_id: uuid.UUID, body: SwitchesPatch, auth: CurrentAuthDep, session: SessionDep):
    pen_pal = await pairings.allow(session, auth.user_id, pairing_id, body.allow.model_dump(exclude_unset=True))
    if pen_pal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "pen_pal_not_found")
    return pen_pal


@router.delete("/{pairing_id}", status_code=status.HTTP_204_NO_CONTENT)
async def end_pairing(
    pairing_id: uuid.UUID, auth: CurrentAuthDep, session: SessionDep, block: bool = False
) -> None:
    # One answer for a pairing that ended and one that is someone else's, so a
    # retry is a success and an id tells nobody whether its pairing still stands.
    await requests.remove(session, auth.user_id, pairing_id, block=block)
