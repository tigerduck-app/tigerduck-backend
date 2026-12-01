"""An operator's override of a device's switch (`admin_sync_overrides`): the
value the server acts on while it holds, and its release once the app
changes or reports that switch, after which the app's value wins (Q56).

The override never writes the device's column, so the cleanup that deletes
shared sync data no device needs (`server/routes/user_devices.py`) keeps
reading the app's own values."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import SWITCH_COLUMNS, AdminSyncOverride, UserDevice
from server.db import in_array


def effective(switch: str) -> ColumnElement[bool]:
    """`UserDevice`'s `switch` as the server acts on it: a held override's
    value, else the app's."""
    held = (
        select(AdminSyncOverride.value)
        .where(
            AdminSyncOverride.device_id == UserDevice.id,
            AdminSyncOverride.switch == switch,
            AdminSyncOverride.released_at.is_(None),
        )
        .scalar_subquery()
    )
    return func.coalesce(held, getattr(UserDevice, SWITCH_COLUMNS[switch]))


async def release_reported(
    session: AsyncSession, device: UserDevice, reported: dict[str, bool | None], now: datetime
) -> None:
    """Releases the device's held overrides of each switch the app sent a
    value for: `app_change` when it differs from the app's value when the
    override began, else `app_report`."""
    sent = {switch: value for switch, value in reported.items() if value is not None}
    if not sent or device.id is None:
        return
    held = (
        await session.execute(
            select(AdminSyncOverride)
            .where(
                AdminSyncOverride.device_id == device.id,
                AdminSyncOverride.switch.in_(sent),
                AdminSyncOverride.released_at.is_(None),
            )
            .with_for_update()
        )
    ).scalars()
    for override in held:
        override.released_at = now
        override.released_by = (
            "app_change" if sent[override.switch] != override.app_value_before else "app_report"
        )


async def release_signed_out(session: AsyncSession, device_ids: list, now: datetime) -> None:
    """Releases the overrides of devices that sign out or are deregistered,
    so a later sign-in on one starts from the app's own switches."""
    await session.execute(
        update(AdminSyncOverride)
        .where(
            in_array(AdminSyncOverride.device_id, device_ids),
            AdminSyncOverride.released_at.is_(None),
        )
        .values(released_at=now, released_by="signed_out")
    )
