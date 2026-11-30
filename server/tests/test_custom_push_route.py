"""The anonymous devices' counts across the Apple and Android classes, and
an empty class filter matching no one, in the targeting the custom push and
the bulletin dispatcher share (`server/push/custom_push_targeting.py`). The
admin listener's custom push is covered in test_custom_push_admin.py."""

from __future__ import annotations

import pytest
from sqlalchemy import insert

from server.models import DeviceRegistration
from server.push.custom_push_targeting import TargetFilter, resolve_target_device_ids
from server.tests.test_custom_push_targeting import anonymous_counts

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _seed(session, **overrides):
    # Mirror a real Apple registration: both standard APNs alert token
    # (device_token_hex) and PTS Live-Activity token (pts_token_hex). The
    # custom-push targeting gate requires device_token_hex on Apple.
    # Android callers should override platform + clear apple-specific
    # fields (FCM registration token lives in pts_token_hex).
    defaults = {
        "device_id": "d-default",
        "user_id": "u1",
        "platform": "apple",
        "pts_token_hex": "ab" * 16,
        "device_token_hex": "cd" * 32,
        "bundle_id": "org.ntust.app.TigerDuck",
        "attrs_type": "TigerDuckActivityAttributes",
        "apns_env": "development",
        "device_class": "iphone",
        "server_push_enabled": True,
    }
    defaults.update(overrides)
    await session.execute(insert(DeviceRegistration).values(**defaults))
    await session.commit()


async def test_preview_returns_per_class_counts(db_session):
    await _seed(db_session, device_id="p1", device_class="iphone")
    await _seed(db_session, device_id="p2", device_class="ipad")
    await _seed(
        db_session,
        device_id="a1",
        platform="android",
        device_class="android",
        device_token_hex=None,
        pts_token_hex="fcm-tok",
        attrs_type="",
        apns_env="",
    )
    counts = await anonymous_counts(
        db_session, TargetFilter(target_classes=["iphone", "ipad", "android"])
    )
    assert counts == {"iphone": 1, "ipad": 1, "android": 1, "total": 3}


async def test_empty_target_classes_matches_nothing(db_session):
    # The bulletin dispatcher passes a bulletin's stored classes as they are.
    await _seed(db_session, device_id="p1", device_class="iphone")
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=[])
    )
    assert ids == []
    counts = await anonymous_counts(db_session, TargetFilter(target_classes=[]))
    assert counts == {"total": 0}
