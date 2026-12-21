"""Home (docs/portal/MOCK-SPEC.md 2.12): the greeting rules, the default
icon order and the snow switch the apps' Home tab reads from `/v4/app-home`, and the app versions
whose devices choose among the icons they ship. Every write is audited and
stamps `home_settings`, which the icon order's save compares against."""
from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from ..audit import audit
from ..db import get_pool, jsonb
from ..operator_text import operator_text
from .app_versions import FAMILY_SQL, VERSION_SQL
from .users import ACCOUNT_DEVICES

router = APIRouter(prefix="/api/app-home")

# The first release of each app that reads these settings.
FLOORS = {"apple": "4.2.0", "android": "4.1.1"}
MAX_ICONS = 10

# Fixed text: braces and angle brackets would read as a placeholder or markup (Q38).
_MARKUP = re.compile(r"[{}<>]")


def _greeting_text(max_len: int, name: str):
    def check(value: str) -> str:
        value = operator_text(value, name=name, max_len=max_len, one_line=True)
        if not value:
            raise ValueError(f"{name} is required")
        if _MARKUP.search(value):
            raise ValueError(f"{name} cannot hold {{ }} < >")
        return value

    return Annotated[str, AfterValidator(check)]


TextZh = _greeting_text(24, "text_zh")
TextEn = _greeting_text(48, "text_en")


class GreetingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    start: time
    end: time
    weekdays: list[Annotated[int, Field(ge=1, le=7)]] = Field(max_length=7)
    date_from: date | None
    date_to: date | None
    family: Literal["apple", "android"] | None
    min_version: Annotated[str, Field(max_length=32, pattern=r"^[0-9]+(\.[0-9]+){0,2}$")] | None
    weight: int = Field(ge=1, le=100)
    text_zh: TextZh
    text_en: TextEn

    @model_validator(mode="after")
    def _consistent(self) -> GreetingBody:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        if self.min_version is not None and self.family is None:
            raise ValueError("min_version needs a family")
        if self.start.second or self.end.second:
            raise ValueError("times are HH:MM")
        return self


class IconOrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: list[Annotated[str, Field(max_length=64)]]
    expected_updated_at: datetime | None


_GREETINGS_SQL = """
SELECT id, enabled, to_char(start_time, 'HH24:MI') AS start, to_char(end_time, 'HH24:MI') AS end,
       weekdays, date_from, date_to, family, min_version, weight, text_zh, text_en,
       updated_at, updated_by
FROM home_greetings
"""

_VERSIONS_SQL = f"""
SELECT v.family, v.app_version, v.platforms, i.icons
FROM (
    SELECT family, app_version, jsonb_object_agg(platform, devices) AS platforms
    FROM (
        SELECT {FAMILY_SQL} AS family, {VERSION_SQL} AS app_version, ud.platform, count(*) AS devices
        {ACCOUNT_DEVICES}
        WHERE ud.deleted_at IS NULL AND {FAMILY_SQL} IS NOT NULL AND {VERSION_SQL} IS NOT NULL
        GROUP BY 1, 2, 3
    ) d
    GROUP BY 1, 2
) v
LEFT JOIN app_version_icons i ON i.family = v.family AND i.app_version = v.app_version
ORDER BY v.family, v.app_version
"""

# The settings row, made when a test schema or an old restore lacks it.
_SETTINGS_SQL = """
INSERT INTO home_settings (id) VALUES (1) ON CONFLICT DO NOTHING;
"""

_STAMP_SQL = """
INSERT INTO home_settings (id, updated_at, updated_by) VALUES (1, now(), $1)
ON CONFLICT (id) DO UPDATE SET updated_at = now(), updated_by = $1
"""


def _greeting(row) -> dict:
    return {**dict(row), "weekdays": sorted(row["weekdays"])}


async def _home(conn) -> dict:
    await conn.execute(_SETTINGS_SQL)
    settings = await conn.fetchrow("SELECT icon_order, snow, updated_at, updated_by FROM home_settings WHERE id = 1")
    greetings = await conn.fetch(_GREETINGS_SQL + " ORDER BY id")
    versions = await conn.fetch(_VERSIONS_SQL)
    return {
        "greetings": [_greeting(r) for r in greetings],
        "icon_order": list(settings["icon_order"]),
        "snow": settings["snow"],
        "floors": FLOORS,
        "versions": [
            {
                "family": r["family"],
                "app_version": r["app_version"],
                "platforms": jsonb(r["platforms"]) or {},
                "icons": list(r["icons"]) if r["icons"] is not None else None,
            }
            for r in versions
        ],
        "updated_at": settings["updated_at"],
        "updated_by": settings["updated_by"],
    }


@router.get("")
async def app_home(pool: Annotated[Any, Depends(get_pool)]) -> dict:
    async with pool.acquire() as conn:
        return await _home(conn)


def _values(body: GreetingBody) -> tuple:
    return (
        body.enabled, body.start, body.end, sorted(set(body.weekdays)), body.date_from, body.date_to,
        body.family, body.min_version, body.weight, body.text_zh, body.text_en,
    )


@router.post("/greetings")
async def create_greeting(
    body: GreetingBody, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    actor = request.state.actor
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "INSERT INTO home_greetings (enabled, start_time, end_time, weekdays, date_from, date_to,"
            " family, min_version, weight, text_zh, text_en, updated_by)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) RETURNING id",
            *_values(body), actor,
        )
        await conn.execute(_STAMP_SQL, actor)
        await audit(conn, request, "home.greeting.create", greeting_id=row["id"])
        return _greeting(await conn.fetchrow(_GREETINGS_SQL + " WHERE id = $1", row["id"]))


@router.put("/greetings/{greeting_id}")
async def update_greeting(
    greeting_id: int, body: GreetingBody, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    actor = request.state.actor
    async with pool.acquire() as conn, conn.transaction():
        updated = await conn.fetchval(
            "UPDATE home_greetings SET enabled = $1, start_time = $2, end_time = $3, weekdays = $4,"
            " date_from = $5, date_to = $6, family = $7, min_version = $8, weight = $9,"
            " text_zh = $10, text_en = $11, updated_at = now(), updated_by = $12"
            " WHERE id = $13 RETURNING id",
            *_values(body), actor, greeting_id,
        )
        if updated is None:
            raise HTTPException(404, "greeting not found")
        await conn.execute(_STAMP_SQL, actor)
        await audit(conn, request, "home.greeting.update", greeting_id=greeting_id)
        return _greeting(await conn.fetchrow(_GREETINGS_SQL + " WHERE id = $1", greeting_id))


@router.delete("/greetings/{greeting_id}")
async def delete_greeting(
    greeting_id: int, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        deleted = await conn.fetchval("DELETE FROM home_greetings WHERE id = $1 RETURNING id", greeting_id)
        if deleted is None:
            raise HTTPException(404, "greeting not found")
        await conn.execute(_STAMP_SQL, request.state.actor)
        await audit(conn, request, "home.greeting.delete", greeting_id=greeting_id)
    return {"deleted": greeting_id}


@router.put("/icon-order")
async def set_icon_order(
    body: IconOrderBody, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    order = list(dict.fromkeys(body.order))
    if len(order) > MAX_ICONS:
        raise HTTPException(422, f"at most {MAX_ICONS} icons")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(_SETTINGS_SQL)
        stored = await conn.fetchval("SELECT updated_at FROM home_settings WHERE id = 1 FOR UPDATE")
        if stored != body.expected_updated_at:
            raise HTTPException(409, "Home changed since it was loaded")
        shipped = set(await conn.fetchval("SELECT array(SELECT DISTINCT unnest(icons) FROM app_version_icons)"))
        unknown = [name for name in order if name not in shipped]
        if unknown:
            raise HTTPException(422, f"No reporting version ships: {', '.join(unknown)}")
        await conn.execute("UPDATE home_settings SET icon_order = $1 WHERE id = 1", order)
        await conn.execute(_STAMP_SQL, request.state.actor)
        await audit(conn, request, "home.icon_order", count=len(order))
        return await _home(conn)


class SnowBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snow: bool


@router.put("/snow")
async def set_snow(body: SnowBody, request: Request, pool: Annotated[Any, Depends(get_pool)]) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(_SETTINGS_SQL)
        await conn.execute("UPDATE home_settings SET snow = $1 WHERE id = 1", body.snow)
        await conn.execute(_STAMP_SQL, request.state.actor)
        await audit(conn, request, "home.snow", snow=body.snow)
        return await _home(conn)
