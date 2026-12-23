"""Async SQLAlchemy engine + session factory."""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Annotated, Any

import structlog
from fastapi import Depends, Request
from sqlalchemy import (
    ColumnElement,
    Index,
    Row,
    any_,
    delete,
    literal,
    select,
    text,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, QueryableAttribute

from server.config import Settings

logger = structlog.get_logger(__name__)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def among(column: str, values: Iterable[str]) -> str:
    """A CHECK constraint's `column IN (...)` over `values`."""
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def foreign_key_index(table: str, column: str) -> Index:
    """The index the foreign key on `table.column` finds its rows by when the
    row they refer to is deleted, which Postgres does not build by itself.
    Partial, since most rows refer to none."""
    return Index(f"idx_{table}_{column}", column, postgresql_where=text(f"{column} IS NOT NULL"))


#: Rows per INSERT for a statement that files a row per user or device.
#: asyncpg refuses a statement with more than 32,767 bind parameters, and a
#: row binds one per column it sets, so 2,000 rows leave room for 16.
INSERT_CHUNK_ROWS = 2000

#: The values a `BIGINT` column holds.
BIGINT_VALUES = range(-(2**63), 2**63)

# asyncpg sends text as UTF-8, which has no lone UTF-16 surrogate, and
# Postgres text refuses NUL.
_UNSTORABLE_CHARACTERS = re.compile("[\x00\ud800-\udfff]")


def storable_text(value: str) -> str:
    """`value` without the characters a text column cannot hold: NUL, and the
    lone surrogates a JSON `\\ud800` escape decodes to."""
    return _UNSTORABLE_CHARACTERS.sub("", value)


def in_array(
    column: QueryableAttribute[Any], values: Iterable[Any]
) -> ColumnElement[bool]:
    """`column = ANY(:values)`, with `values` bound as one array parameter.

    `column.in_(values)` binds a parameter per value, and asyncpg refuses a
    statement with more than 32,767 of them; a lookup over every user's rows
    can pass that.
    """
    return column == any_(literal(list(values), ARRAY(column.type)))


def build_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        echo=settings.database_echo,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        connect_args={
            "server_settings": {
                "statement_timeout": _milliseconds(
                    settings.database_statement_timeout_seconds
                ),
                "idle_in_transaction_session_timeout": _milliseconds(
                    settings.database_idle_in_transaction_timeout_seconds
                ),
            }
        },
    )


def _milliseconds(seconds: float) -> str:
    return str(int(seconds * 1000))


async def lift_timeouts(session: AsyncSession) -> None:
    """Turn the server-side timeouts off for the rest of the session's
    current transaction.

    For a transaction that must not be cut off: one that sends pushes before
    it commits what it sent, where a cancelled commit would send them all
    again, and a retention purge, whose statements can outlast the limit.
    """
    await session.execute(
        text(
            "SELECT set_config('statement_timeout', '0', true), "
            "set_config('idle_in_transaction_session_timeout', '0', true)"
        )
    )


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


#: Rows a retention purge deletes per transaction, so none holds its locks long.
PRUNE_BATCH_ROWS = 5000
#: Tries of one purge batch that Postgres aborts as a deadlock before the run ends.
PRUNE_BATCH_ATTEMPTS = 3
_DEADLOCK = "40P01"
#: Where a purge's caller hears of the tables whose delete stopped early.
stopped_tables: ContextVar[list[str] | None] = ContextVar("stopped_tables", default=None)


def note_stopped(table: str) -> None:
    """Tells the purge's caller that the rows of `table` due to go are left."""
    if (stopped := stopped_tables.get()) is not None:
        stopped.append(table)


def is_deadlock(exc: DBAPIError) -> bool:
    """Whether Postgres aborted the statement's transaction as a deadlock."""
    return getattr(exc.orig, "sqlstate", None) == _DEADLOCK


async def delete_in_batches(
    factory: async_sessionmaker[AsyncSession],
    model: Any,
    *where: ColumnElement[bool],
    returning: Sequence[Any] = (),
    then: Callable[[AsyncSession, Sequence[Row[Any]]], Awaitable[None]] | None = None,
) -> tuple[int, bool]:
    """Delete `model`'s rows that match `where`, in primary key order and
    `PRUNE_BATCH_ROWS` per transaction; return how many went and whether it
    stopped early.

    Each batch reads on from the last key the one before read. `then` runs in
    each batch's transaction with the rows it deleted: their primary key and
    the `returning` columns. A `model` with a `user_id` first locks the
    accounts of a batch's rows (server/AGENTS.md has the order). A batch
    aborted as a deadlock is tried again; after `PRUNE_BATCH_ATTEMPTS` it stops
    early, and the next night's run picks up the rest.
    """
    key = tuple(model.__table__.primary_key.columns)
    deleted, after = 0, None
    while True:
        for attempt in range(1, PRUNE_BATCH_ATTEMPTS + 1):
            try:
                batch, rows = await _delete_batch(
                    factory, model, key, where, after, returning, then
                )
                break
            except DBAPIError as exc:
                if not is_deadlock(exc):
                    raise
                logger.warning(
                    "retention.batch.deadlock",
                    table=model.__tablename__,
                    after_key=str(after),
                    attempt=attempt,
                )
                if attempt < PRUNE_BATCH_ATTEMPTS:
                    # Jittered, so the transaction it lost to can finish first.
                    await asyncio.sleep(random.uniform(0.1, 0.5))
        else:
            logger.error(
                "retention.batch.gave_up",
                table=model.__tablename__,
                after_key=str(after),
                deleted=deleted,
            )
            note_stopped(model.__tablename__)
            return deleted, True
        deleted += len(rows)
        if len(batch) < PRUNE_BATCH_ROWS:
            return deleted, False
        after = tuple(batch[-1])[: len(key)]


async def _delete_batch(
    factory: async_sessionmaker[AsyncSession],
    model: Any,
    key: tuple[Any, ...],
    where: Sequence[ColumnElement[bool]],
    after: tuple[Any, ...] | None,
    returning: Sequence[Any],
    then: Callable[[AsyncSession, Sequence[Row[Any]]], Awaitable[None]] | None,
) -> tuple[Sequence[Row[Any]], Sequence[Row[Any]]]:
    """One batch of `delete_in_batches`: the rows it read, and those it deleted."""
    # server.auth.models imports this module.
    from server.auth.models import User

    accounts = [model.user_id] if hasattr(model, "user_id") else []
    async with session_scope(factory) as session:
        # The last batch reads every row the purge keeps, past the limit.
        await lift_timeouts(session)
        past = (
            []
            if after is None
            else [tuple_(*key) > tuple_(*(literal(v, c.type) for v, c in zip(after, key)))]
        )
        batch = (
            await session.execute(
                select(*key, *accounts)
                .where(*past, *where)
                .order_by(*key)
                .limit(PRUNE_BATCH_ROWS)
            )
        ).all()
        if accounts:
            await session.execute(
                select(User.id)
                .where(in_array(User.id, {row.user_id for row in batch}))
                .order_by(User.id)
                .with_for_update(read=True, key_share=True)
            )
        if len(key) == 1:
            among = in_array(key[0], [row[0] for row in batch])
        else:
            among = tuple_(*key).in_([tuple(row[: len(key)]) for row in batch])
        rows = (
            await session.execute(
                delete(model).where(among, *where).returning(*key, *returning)
            )
        ).all()
        if then is not None and rows:
            await then(session, rows)
    return batch, rows


@asynccontextmanager
async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Usage: `async with session_scope(factory) as session:`.
    Commits on success, rolls back on exception."""
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: yields a session that auto-commits or rolls back."""
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with session_scope(factory) as session:
        yield session


# scope="function" commits before the response goes out, so a write that fails
# to commit answers 500 rather than a success the client then relies on.
SessionDep = Annotated[AsyncSession, Depends(get_session, scope="function")]
