"""A device's switches as the server acts on them: an operator's override
while it holds (`admin_sync_overrides`), else the app's own column, as
`effective` in server/auth/switch_overrides.py reads them."""

from __future__ import annotations

# The switches an override can change, and their columns on user_devices.
OVERRIDABLE = {
    "cloud_sync": "cloud_sync_enabled",
    "server_push": "server_push_enabled",
    "bulletin_push": "bulletin_push_enabled",
}


def acting(switch: str, device: str = "user_devices") -> str:
    """SQL for `switch` on the `user_devices` row the name `device` stands for."""
    return (
        "COALESCE((SELECT o.value FROM admin_sync_overrides o"
        f" WHERE o.device_id = {device}.id AND o.switch = '{switch}' AND o.released_at IS NULL),"
        f" {device}.{OVERRIDABLE[switch]})"
    )
