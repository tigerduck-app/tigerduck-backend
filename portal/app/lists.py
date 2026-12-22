"""The server-paged lists the portal's Students and Devices pages read
(docs/portal/MOCK-SPEC.md 1.2): one page of rows, the total, and each
filter's values counted under every other filter and the search.

A list is a SELECT whose columns include one per filter and one per sort;
the search text arrives as `$1` and never reaches a log or an audit row.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_PER_PAGE = 50
MAX_PER_PAGE = 200
FACET_MAX = 100

# A search, or one value of a filter. Postgres text cannot hold a NUL.
Text = Annotated[str, Field(max_length=128, pattern=r"^[^\x00]*$")]
# The pages offer a facet's values to pick from, so more is never a person's choice.
FilterValues = Annotated[list[Text], Field(max_length=100)]


class ListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = 1
    per_page: int = DEFAULT_PER_PAGE
    sort: str = ""
    filters: dict[str, FilterValues] = Field(default_factory=dict, max_length=20)
    q: Text = ""


def list_query(page: int, per_page: int, sort: str, filters: dict[str, str | list[str]]) -> ListQuery:
    """A GET list's query, each filter's values repeated or comma-joined."""
    try:
        return ListQuery(
            page=page, per_page=per_page, sort=sort,
            filters={
                key: value if isinstance(value, list) else value.split(",")
                for key, value in filters.items()
                if value
            },
        )
    except ValidationError as error:
        raise HTTPException(422, "Invalid list query") from error


def version_order(column: str) -> str:
    """`column`'s app version as numbers, so 4.10.0 sorts after 4.9.0; a stored
    version is whatever the app sent."""
    return f"string_to_array(substring({column} FROM '^[0-9]+(?:\\.[0-9]+)*'), '.')::numeric[]"


# Chinese names by stroke count, as a class roster in Taiwan lists them; a column's own order is by byte.
NAME_ORDER = 'display_name COLLATE "zh-Hant-x-icu"'


@dataclass(frozen=True)
class ListSpec:
    # Each row's columns, among them every filter's and sort's.
    base_sql: str
    # True for a row the search text `$1` finds.
    match_sql: str
    # Filter key -> the column holding its value.
    filters: dict[str, str]
    # Sort key -> the column it orders by.
    sorts: dict[str, str]
    default_sort: str
    # Columns unique per row, so equal sort values page in a fixed order.
    unique: str
    facet_order_sql: dict[str, str] = field(default_factory=dict)


def _where(spec: ListSpec, query: ListQuery, *, skip: str | None = None) -> tuple[str, list]:
    """The conditions of the search and every filter but `skip`, and their
    parameters after `$1`."""
    clauses = [f"($1::text = '' OR {spec.match_sql})"]
    args: list = []
    for key, values in query.filters.items():
        if key == skip or not values:
            continue
        args.append(values)
        clauses.append(f"{spec.filters[key]} = ANY(${len(args) + 1}::text[])")
    return " AND ".join(clauses), args


def _check(spec: ListSpec, query: ListQuery) -> str:
    unknown = sorted(set(query.filters) - set(spec.filters))
    if unknown:
        raise HTTPException(422, f"Unknown filter: {', '.join(unknown)}")
    sort = query.sort or spec.default_sort
    if sort.removeprefix("-") not in spec.sorts:
        raise HTTPException(422, f"Unknown sort: {sort}")
    return sort


async def matching_rows(conn, spec: ListSpec, query: ListQuery, columns: str) -> list:
    """`columns` of every row the search and filters keep, as a bulk action
    on "every row the filters match" reaches them."""
    _check(spec, query)
    where, args = _where(spec, query)
    return await conn.fetch(f"SELECT {columns} FROM ({spec.base_sql}) r WHERE {where}", query.q.strip(), *args)


async def list_page(conn, spec: ListSpec, query: ListQuery) -> dict:
    sort = _check(spec, query)
    # One snapshot, so the total, the page and the facets agree.
    async with conn.transaction(isolation="repeatable_read", readonly=True):
        return await _read_page(conn, spec, query, sort)


async def _read_page(conn, spec: ListSpec, query: ListQuery, sort: str) -> dict:
    q = query.q.strip()
    per_page = min(MAX_PER_PAGE, max(1, query.per_page))
    where, args = _where(spec, query)
    total = await conn.fetchval(f"SELECT count(*) FROM ({spec.base_sql}) r WHERE {where}", q, *args)
    # An out-of-range page answers the last one.
    page = min(max(1, query.page), max(1, math.ceil(total / per_page)))
    direction = "DESC" if sort.startswith("-") else "ASC"
    ties = ", ".join(f"{c.strip()} {direction}" for c in spec.unique.split(","))
    order = f"{spec.sorts[sort.removeprefix('-')]} {direction} NULLS LAST, {ties}"
    rows = await conn.fetch(
        f"SELECT * FROM ({spec.base_sql}) r WHERE {where} ORDER BY {order}"
        f" LIMIT {per_page} OFFSET {(page - 1) * per_page}",
        q, *args,
    )
    facets = {}
    for key, column in spec.filters.items():
        others, other_args = _where(spec, query, skip=key)
        listed = spec.facet_order_sql.get(key, "count(*) DESC")
        counted = await conn.fetch(
            f"SELECT {column} AS value, count(*) AS count FROM ({spec.base_sql}) r"
            f" WHERE {others} GROUP BY 1 ORDER BY {listed}, 1 LIMIT {FACET_MAX}",
            q, *other_args,
        )
        facets[key] = [{"value": r["value"], "count": r["count"]} for r in counted]
    return {"items": rows, "total": total, "page": page, "per_page": per_page, "facets": facets}
