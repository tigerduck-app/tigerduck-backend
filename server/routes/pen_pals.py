"""`/v4/pen-pals`: pairing by a one-time code, the list, a student's own
switches and ending a pairing (docs/api-v4.md)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from server.auth.dependencies import CurrentAuthDep
from server.db import SessionDep
from server.pen_pals import codes, pairings

router = APIRouter(prefix="/pen-pals", tags=["pen-pals"])

_NO_STORE = {"Cache-Control": "no-store"}


class CodeBody(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class Allow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    live_class_table: StrictBool | None = None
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


@router.post("/codes/ask")
async def ask_with_code(body: CodeBody, request: Request, auth: CurrentAuthDep, session: SessionDep):
    return await codes.ask(session, auth.user_id, body.code, request.app.state.pen_pal_code_limiter)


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


@router.get("")
async def list_pen_pals(auth: CurrentAuthDep, session: SessionDep):
    return {"pen_pals": await pairings.listed(session, auth.user_id)}


@router.patch("/{pairing_id}")
async def set_switches(pairing_id: uuid.UUID, body: SwitchesPatch, auth: CurrentAuthDep, session: SessionDep):
    pen_pal = await pairings.allow(session, auth.user_id, pairing_id, body.allow.model_dump(exclude_unset=True))
    if pen_pal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "pen_pal_not_found")
    return pen_pal


@router.delete("/{pairing_id}", status_code=status.HTTP_204_NO_CONTENT)
async def end_pairing(pairing_id: uuid.UUID, auth: CurrentAuthDep, session: SessionDep) -> None:
    # One answer for a pairing that ended and one that is someone else's, so a
    # retry is a success and an id tells nobody whether its pairing still stands.
    if auth.user_id in (await pairings.find(session, pairing_id) or ()):
        await pairings.end(session, pairing_id)
