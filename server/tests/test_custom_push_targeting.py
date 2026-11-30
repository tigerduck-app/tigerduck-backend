"""Resolution logic shared by /custom-push/preview, /custom-push send,
and the custom-push dispatcher."""

import pytest
from sqlalchemy import func, insert, literal, select

from server.auth.models import User, UserDevice
from server.models import DeviceList, DeviceListMember, DeviceRegistration
from server.push.custom_push_targeting import (
    TargetFilter,
    anonymous_classes,
    by_class,
    resolve_target_device_ids,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def anonymous_counts(session, filt: TargetFilter) -> dict[str, int]:
    """The anonymous devices' counts per class, as the custom push's preview
    makes them (`server/routes/custom_push.py`)."""
    ids = await resolve_target_device_ids(session, filt)
    return by_class(await anonymous_classes(session, ids), list(filt.target_classes))


async def _seed(session, **overrides):
    # Apple defaults include device_token_hex (standard APNs alert token) —
    # that's what custom-push targeting actually requires for Apple. Android
    # callers should override platform + clear apple-specific fields.
    defaults = {
        "device_id": "d-default",
        "user_id": "u",
        "platform": "apple",
        "pts_token_hex": "tok",
        "device_token_hex": "alert-tok",
        "bundle_id": "org.ntust.app.TigerDuck",
        "attrs_type": "TigerDuckActivityAttributes",
        "apns_env": "development",
        "device_class": "iphone",
        "server_push_enabled": True,
    }
    defaults.update(overrides)
    await session.execute(insert(DeviceRegistration).values(**defaults))
    await session.commit()


async def test_target_iphone_matches_only_iphone(db_session):
    await _seed(db_session, device_id="p1", device_class="iphone")
    await _seed(db_session, device_id="p2", device_class="ipad")
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["iphone"])
    )
    assert ids == ["p1"]


async def test_target_iphone_and_ipad_matches_both(db_session):
    await _seed(db_session, device_id="p1", device_class="iphone")
    await _seed(db_session, device_id="p2", device_class="ipad")
    await _seed(
        db_session, device_id="a1", platform="android",
        device_class="android", attrs_type="", apns_env="",
    )
    ids = sorted(
        await resolve_target_device_ids(
            db_session, TargetFilter(target_classes=["iphone", "ipad"])
        )
    )
    assert ids == ["p1", "p2"]


async def test_legacy_empty_apple_matches_both_iphone_and_ipad(db_session):
    await _seed(db_session, device_id="legacy-a", device_class="")
    iphone_only = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["iphone"])
    )
    ipad_only = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["ipad"])
    )
    assert iphone_only == ["legacy-a"]
    assert ipad_only == ["legacy-a"]


async def test_legacy_empty_apple_does_not_match_android_target(db_session):
    await _seed(db_session, device_id="legacy-a", device_class="")
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["android"])
    )
    assert ids == []


async def test_server_push_disabled_excluded(db_session):
    await _seed(db_session, device_id="p1", server_push_enabled=False)
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["iphone"])
    )
    assert ids == []


async def test_apple_without_device_token_excluded(db_session):
    # Apple devices need the standard APNs alert token; a PTS-only device
    # would be created-then-cancelled by the dispatcher.
    await _seed(db_session, device_id="p1", device_token_hex=None)
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["iphone"])
    )
    assert ids == []


async def test_apple_with_empty_device_token_excluded(db_session):
    await _seed(db_session, device_id="p1", device_token_hex="")
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["iphone"])
    )
    assert ids == []


async def test_android_without_fcm_token_excluded(db_session):
    await _seed(
        db_session, device_id="a1", platform="android", device_class="android",
        attrs_type="", apns_env="", device_token_hex=None, pts_token_hex="",
    )
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["android"])
    )
    assert ids == []


async def test_android_with_fcm_token_matches(db_session):
    # Android keeps the FCM registration token in pts_token_hex and has no
    # standard APNs token — make sure the new gate still admits it.
    await _seed(
        db_session, device_id="a1", platform="android", device_class="android",
        attrs_type="", apns_env="", device_token_hex=None, pts_token_hex="fcm-tok",
    )
    ids = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["android"])
    )
    assert ids == ["a1"]


async def test_user_id_filter(db_session):
    await _seed(db_session, device_id="p1", user_id="u1")
    await _seed(db_session, device_id="p2", user_id="u2")
    ids = await resolve_target_device_ids(
        db_session,
        TargetFilter(target_classes=["iphone"], user_id="u2"),
    )
    assert ids == ["p2"]


async def test_device_id_filter(db_session):
    await _seed(db_session, device_id="p1")
    await _seed(db_session, device_id="p2")
    ids = await resolve_target_device_ids(
        db_session,
        TargetFilter(target_classes=["iphone"], device_id="p1"),
    )
    assert ids == ["p1"]


async def test_a_device_list_matches_no_anonymous_registration(db_session):
    """A list holds signed-in devices (`user_devices`), never an anonymous
    registration; comparing the two ids made the query fail outright."""
    await _seed(db_session, device_id="p1")
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    phone = UserDevice(user_id=user.id, client_device_id="p1", platform="ios")
    cohort = DeviceList(name="beta")
    db_session.add_all([phone, cohort])
    await db_session.flush()
    db_session.add(DeviceListMember(list_id=cohort.id, device_id=phone.id))
    await db_session.commit()
    filt = TargetFilter(target_classes=["iphone"], list_id=cohort.id)

    assert await resolve_target_device_ids(db_session, filt) == []
    assert await anonymous_counts(db_session, filt) == {"iphone": 0, "total": 0}


async def test_anonymous_counts_basic(db_session):
    await _seed(db_session, device_id="p1", device_class="iphone")
    await _seed(db_session, device_id="p2", device_class="iphone")
    await _seed(db_session, device_id="p3", device_class="ipad")
    counts = await anonymous_counts(
        db_session, TargetFilter(target_classes=["iphone", "ipad"])
    )
    assert counts == {"iphone": 2, "ipad": 1, "total": 3}


async def test_anonymous_counts_legacy_apple_single_class_attributed(db_session):
    # Only one Apple class selected → the legacy (blank-class) row is
    # unambiguously that class for counting purposes.
    await _seed(db_session, device_id="legacy-a", device_class="")
    counts = await anonymous_counts(
        db_session, TargetFilter(target_classes=["ipad"])
    )
    assert counts == {"ipad": 1, "total": 1}


async def test_anonymous_counts_legacy_apple_both_classes_bucketed(db_session):
    # Both Apple classes selected → a blank-class row can't be told apart,
    # so it must NOT skew iphone (and leave ipad showing 0); it lands in a
    # dedicated bucket while the total still reflects it.
    await _seed(db_session, device_id="legacy-a", device_class="")
    await _seed(db_session, device_id="p1", device_class="iphone")
    counts = await anonymous_counts(
        db_session, TargetFilter(target_classes=["iphone", "ipad"])
    )
    assert counts == {
        "iphone": 1,
        "ipad": 0,
        "apple (unspecified)": 1,
        "total": 2,
    }


async def test_android_phone_and_tablet_are_separable(db_session):
    """The point of the class: `platform` says "android" for both, so
    without device_class an operator could only address them together."""
    await _seed(
        db_session, device_id="a-phone", platform="android",
        device_class="android", device_token_hex=None, attrs_type="", apns_env="",
    )
    await _seed(
        db_session, device_id="a-tab", platform="android",
        device_class="android_tablet", device_token_hex=None,
        attrs_type="", apns_env="",
    )
    phones = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["android"])
    )
    tablets = await resolve_target_device_ids(
        db_session, TargetFilter(target_classes=["android_tablet"])
    )
    assert phones == ["a-phone"]
    assert tablets == ["a-tab"]


async def test_selecting_both_android_classes_matches_both(db_session):
    await _seed(
        db_session, device_id="a-phone", platform="android",
        device_class="android", device_token_hex=None, attrs_type="", apns_env="",
    )
    await _seed(
        db_session, device_id="a-tab", platform="android",
        device_class="android_tablet", device_token_hex=None,
        attrs_type="", apns_env="",
    )
    ids = sorted(
        await resolve_target_device_ids(
            db_session,
            TargetFilter(target_classes=["android", "android_tablet"]),
        )
    )
    assert ids == ["a-phone", "a-tab"]


async def test_legacy_android_row_counts_as_unspecified_when_ambiguous(db_session):
    """A row with no class predates the column and cannot say which it is.
    It is still targeted, but the preview must not credit it to phones."""
    await _seed(
        db_session, device_id="a-legacy", platform="android",
        device_class="", device_token_hex=None, attrs_type="", apns_env="",
    )
    both = await anonymous_counts(
        db_session, TargetFilter(target_classes=["android", "android_tablet"])
    )
    assert both["android"] == 0
    assert both["android_tablet"] == 0
    assert both["android (unspecified)"] == 1
    assert both["total"] == 1

    # Only one Android class selected — no ambiguity left to preserve.
    only_phones = await anonymous_counts(
        db_session, TargetFilter(target_classes=["android"])
    )
    assert only_phones["android"] == 1


async def test_the_preview_counts_more_devices_than_one_statement_binds(db_session):
    """asyncpg allows 32,767 bind parameters per statement, and the count's
    filter on the targeted devices bound one per device (#67)."""
    n = func.generate_series(1, 32_768).column_valued("n")
    columns = {
        "device_id": literal("bulk-") + func.cast(n, DeviceRegistration.device_id.type),
        "user_id": literal("u"),
        "platform": literal("apple"),
        "pts_token_hex": literal(""),
        "device_token_hex": literal("alert-tok"),
        "bundle_id": literal("org.ntust.app.TigerDuck"),
        "attrs_type": literal(""),
        "apns_env": literal(""),
        "device_class": literal("iphone"),
    }
    await db_session.execute(
        insert(DeviceRegistration).from_select(list(columns), select(*columns.values()))
    )
    await db_session.commit()

    counts = await anonymous_counts(db_session, TargetFilter(target_classes=["iphone"]))

    assert counts == {"iphone": 32_768, "total": 32_768}
