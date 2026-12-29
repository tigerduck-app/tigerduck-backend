"""Rollout flags (server/feature_flags.py): which share of the students each
one is on for, and setting it."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..audit import audit
from ..db import get_pool
from ..operator_text import Reason

router = APIRouter(prefix="/api/feature-flags")

PREFIX = "feature_flag."


class Rollout(BaseModel):
    model_config = ConfigDict(strict=True)

    enabled: bool
    percent: int = Field(ge=0, le=100)


# As `DEFAULTS` in server/feature_flags.py, with the page's name for each.
FLAGS = {
    "moodle_prefetch": ("Moodle prefetch", Rollout(enabled=True, percent=100)),
    "moodle_reports": ("Moodle reports", Rollout(enabled=False, percent=100)),
    "moodle_usage": ("Moodle request counts", Rollout(enabled=False, percent=100)),
}


def _parse(value: str) -> Rollout:
    try:
        return Rollout.model_validate_json(value)
    except ValidationError:
        # The backend serves such a row as off.
        return Rollout(enabled=False, percent=0)


async def _flags(conn) -> list[dict]:
    rows = await conn.fetch(
        "SELECT key, value, updated_at FROM system_settings WHERE key = ANY($1::text[])",
        [PREFIX + key for key in FLAGS],
    )
    saved = {r["key"].removeprefix(PREFIX): r for r in rows}
    return [
        {
            "key": key,
            "name": name,
            **(_parse(saved[key]["value"]) if key in saved else default).model_dump(),
            "updated_at": saved[key]["updated_at"] if key in saved else None,
        }
        for key, (name, default) in FLAGS.items()
    ]


@router.get("")
async def feature_flags(pool: Annotated[Any, Depends(get_pool)]) -> dict:
    async with pool.acquire() as conn:
        return {"flags": await _flags(conn)}


class FlagPut(Rollout):
    # The `updated_at` the page showed, so a save from a stale page cannot
    # undo another operator's change.
    was: datetime | None = Field(strict=False)
    reason: Reason


@router.put("/{key}")
async def set_feature_flag(
    key: str, body: FlagPut, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    if key not in FLAGS:
        raise HTTPException(404, "flag not found")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"feature_flag|{key}"
        )
        now = next(f for f in await _flags(conn) if f["key"] == key)
        if now["updated_at"] != body.was:
            raise HTTPException(409, "The flag changed since the page loaded.")
        await conn.execute(
            "INSERT INTO system_settings (key, value, updated_at) VALUES ($1, $2::jsonb, now())"
            " ON CONFLICT (key) DO UPDATE SET value = $2::jsonb, updated_at = now()",
            PREFIX + key,
            json.dumps({"enabled": body.enabled, "percent": body.percent}),
        )
        await audit(
            conn, request, "feature_flag.set", flag=key, enabled=body.enabled,
            percent=body.percent, reason=body.reason,
        )
        return next(f for f in await _flags(conn) if f["key"] == key)
