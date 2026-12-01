"""Operator actions recorded in `admin_audit_log` (model: server/admin_audit.py).

Each route that changes state, shows one account's data or lists many
students or devices calls `audit()`, or `audit_each()` for a row per account
of a bulk action, itself once the action has succeeded,
inside the action's transaction where it has one: a failed or rolled-back
action leaves no row. Rows name accounts
and devices by `users.id` and `user_devices.id`; `detail` holds counts,
filters and the operator's reason (`operator_text.Reason`), never a student
id, a typed search, a push body or a token.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import Request

# ip stays null: a token holder going around Cloudflare can forge Cf-Connecting-IP.
_INSERT = """
INSERT INTO admin_audit_log (actor, action, target_user_id, target_device_id, detail)
VALUES ($1, $2, $3::uuid, $4::uuid, $5::jsonb)
"""

# Data Inspection, the Student page's tabs and the Logs page's live mode read
# again every few seconds; one row per action, actor and account per 10 min.
PER_ACCOUNT_ONCE = {"user.view", "student.view", "logs.search_by_student"}
_INSERT_PER_ACCOUNT = """
INSERT INTO admin_audit_log (actor, action, target_user_id)
SELECT $1::text, $3::text, $2::uuid
WHERE NOT EXISTS (
    SELECT 1 FROM admin_audit_log
    WHERE target_user_id = $2::uuid AND actor = $1::text
      AND action = $3::text AND ts > now() - interval '10 minutes'
)
"""

# Lists are polled as well; one per actor, action and route per 10 min.
# `user.list` lists students or devices, `audit.list` the audit log.
LIST_ACTIONS = {"user.list", "audit.list"}
_INSERT_LIST = """
INSERT INTO admin_audit_log (actor, action, detail)
SELECT $1::text, $4::text, $2::jsonb
WHERE NOT EXISTS (
    SELECT 1 FROM admin_audit_log
    WHERE actor = $1::text AND action = $4::text
      AND detail->>'route' = $3::text AND ts > now() - interval '10 minutes'
)
"""


async def _insert_once(conn, key: str, sql: str, *args: Any) -> None:
    """Runs a dedup insert under a lock on `key`, so racing polls add one row.

    The lock waits for the other request's transaction to commit, and the
    insert, a statement of its own, then sees that row. A savepoint when the
    caller already holds a transaction; the lock lasts until that one ends.
    """
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", key)
        await conn.execute(sql, *args)


async def audit(
    conn,
    request: Request,
    action: str,
    *,
    user_id: Any = None,
    device_id: Any = None,
    **detail: Any,
) -> None:
    actor = request.state.actor
    if action in PER_ACCOUNT_ONCE:
        key = f"{action}|{actor}|{user_id}"
        await _insert_once(conn, key, _INSERT_PER_ACCOUNT, actor, str(user_id), action)
        return
    if action in LIST_ACTIONS:
        # The path only: a search string stays in the query.
        route = request.url.path
        key = f"{action}|{actor}|{route}"
        await _insert_once(
            conn, key, _INSERT_LIST, actor, json.dumps({"route": route, **detail}), route, action
        )
        return
    await conn.execute(
        _INSERT,
        actor,
        action,
        None if user_id is None else str(user_id),
        None if device_id is None else str(device_id),
        json.dumps(detail),
    )


async def audit_each(
    conn, request: Request, action: str, rows: list[tuple[Any, dict[str, Any]]]
) -> None:
    """One row per (account id, detail) of a bulk action, in one round trip,
    so the action's row locks are not held across one per row."""
    if rows:
        await conn.executemany(
            _INSERT,
            [
                (request.state.actor, action, str(user_id), None, json.dumps(detail))
                for user_id, detail in rows
            ],
        )
