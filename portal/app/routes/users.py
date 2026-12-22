"""Users: the Status page's numbers, and the queries the student pages share.

Read from the v3 tables, as `devices.py` does. Days and weeks are Taipei
ones, the school's. Daily activity is the days a user's devices were seen
(`device_active_days`, server/auth/activity.py), where a sign-in, a token
renewal or a sync marks the day, and the days of the sessions kept of them.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from ..db import get_pool
from ..switches import acting

router = APIRouter(prefix="/api/users")

_TODAY = "(now() AT TIME ZONE 'Asia/Taipei')::date"

# For an NTUST account `ea`: signed out, a sync job that gave up, or fine.
ACCOUNT_STATE = """
CASE
    WHEN ea.id IS NULL THEN NULL
    WHEN ea.credential_status <> 'active' THEN 'needs_sign_in'
    WHEN NOT EXISTS (
        SELECT 1 FROM external_account_credentials c WHERE c.external_account_id = ea.id
    ) THEN 'needs_sign_in'
    WHEN EXISTS (
        SELECT 1 FROM sync_jobs j WHERE j.user_id = ea.user_id AND j.status = 'failed'
    ) THEN 'failing'
    ELSE 'signed_in'
END
"""

# The apps' platforms by family; a watch counts with its phone's.
ANDROID_PLATFORMS = "('android', 'wearos')"
APPLE_PLATFORMS = "('ios', 'ipados', 'macos', 'watchos')"

# One row per account: its devices' platforms and newest activity, and the
# value of each filter of the Students list (docs/portal/MOCK-SPEC.md 2.4).
# `account` is null for an account with no device; `account_state` is its
# school account's state either way.
STUDENT_ROWS_SQL = f"""
SELECT u.id::text AS id, u.student_id, u.display_name, u.created_at,
       COALESCE(d.platforms, '{{}}') AS platforms, d.last_active_at, d.cloud_sync,
       COALESCE(d.devices, 0) AS devices, COALESCE(d.device_ids, '{{}}') AS device_ids,
       {ACCOUNT_STATE} AS account_state,
       CASE WHEN d.devices IS NULL THEN NULL
            ELSE COALESCE({ACCOUNT_STATE}, 'needs_sign_in') END AS account,
       CASE WHEN d.devices IS NULL THEN 'no_device'
            ELSE COALESCE({ACCOUNT_STATE}, 'needs_sign_in') END AS account_filter,
       CASE WHEN d.last_active_at IS NULL THEN 'never'
            WHEN d.last_active_at >= (now() AT TIME ZONE 'Asia/Taipei')::date::timestamp
                                     AT TIME ZONE 'Asia/Taipei' THEN 'today'
            WHEN d.last_active_at >= now() - interval '7 days' THEN 'week'
            ELSE 'older' END AS active_filter,
       CASE WHEN d.android AND d.apple THEN 'both'
            WHEN d.android THEN 'android'
            WHEN d.apple THEN 'apple'
            ELSE 'none' END AS family_filter,
       CASE WHEN d.devices IS NULL THEN 'none'
            WHEN d.cloud_sync THEN 'on' ELSE 'off' END AS cloud_sync_filter
FROM users u
LEFT JOIN LATERAL (
    SELECT array_agg(platform ORDER BY created_at, id) AS platforms,
           max(last_seen_at) AS last_active_at,
           bool_or({acting('cloud_sync')}) AS cloud_sync,
           count(*) AS devices,
           array_agg(id::text) || array_agg(lower(client_device_id)) AS device_ids,
           bool_or(platform IN {ANDROID_PLATFORMS}) AS android,
           bool_or(platform IN {APPLE_PLATFORMS}) AS apple
    FROM user_devices WHERE user_id = u.id AND deleted_at IS NULL
    HAVING count(*) > 0
) d ON true
LEFT JOIN external_accounts ea ON ea.user_id = u.id AND ea.provider = 'ntust_sso'
WHERE u.deleted_at IS NULL
"""

_USERS_SQL = """
SELECT count(*) AS total,
       count(*) FILTER (WHERE created_at > now() - interval '7 days') AS new_7d
FROM users WHERE deleted_at IS NULL
"""

_WEEKLY_SQL = """
WITH joined AS (
    SELECT date_trunc('week', created_at AT TIME ZONE 'Asia/Taipei') AS week, count(*) AS users
    FROM users
    WHERE deleted_at IS NULL AND created_at > now() - interval '13 weeks'
    GROUP BY 1
)
SELECT w::date AS week, COALESCE(j.users, 0) AS users
FROM generate_series(
    date_trunc('week', now() AT TIME ZONE 'Asia/Taipei') - interval '11 weeks',
    date_trunc('week', now() AT TIME ZONE 'Asia/Taipei'),
    interval '1 week'
) AS w
LEFT JOIN joined j ON j.week = w
ORDER BY w
"""

# The days each account was active, as `a`. A device another student signs
# in on is deleted with its days, so the student it left counts by the
# sessions kept of them (server/auth/retention.py).
_ACTIVE_DAYS = """
FROM (
    SELECT s.day, d.user_id
    FROM device_active_days s JOIN user_devices d ON d.id = s.device_id
    UNION ALL
    SELECT (issued_at AT TIME ZONE 'Asia/Taipei')::date, user_id FROM auth_sessions
) AS a
JOIN users u ON u.id = a.user_id AND u.deleted_at IS NULL
"""

_DAILY_ACTIVE_SQL = f"""
WITH active AS (
    SELECT a.day, count(DISTINCT a.user_id) AS users
    {_ACTIVE_DAYS}
    WHERE a.day >= {_TODAY} - 89
    GROUP BY 1
)
SELECT d::date AS day, COALESCE(a.users, 0) AS users
FROM generate_series({_TODAY} - 89, {_TODAY}, interval '1 day') AS d
LEFT JOIN active a ON a.day = d::date
ORDER BY d
"""

_ACTIVE_7D_SQL = f"""
SELECT count(DISTINCT a.user_id) {_ACTIVE_DAYS}
WHERE a.day >= {_TODAY} - 6
"""

# The devices of accounts not deleted, as `ud` and `u`; a reader adds its
# joins, then `ud.deleted_at IS NULL`.
ACCOUNT_DEVICES = """
FROM user_devices ud
JOIN users u ON u.id = ud.user_id AND u.deleted_at IS NULL
"""

_LIVE_DEVICES = f"""
{ACCOUNT_DEVICES}
WHERE ud.deleted_at IS NULL
"""

_VERSIONS_SQL = f"""
SELECT ud.platform, COALESCE(ud.app_version, '') AS app_version, count(*) AS devices
{_LIVE_DEVICES}
GROUP BY 1, 2
ORDER BY 1, 2
"""

# Each device switch's devices over `ud`.
DEVICE_FEATURE_COUNTS = f"""
    count(*) FILTER (WHERE {acting('bulletin_push', 'ud')}) AS bulletin_push,
    count(*) FILTER (WHERE ud.sync_live_activity) AS live_activity,
    count(*) FILTER (WHERE ud.sync_assignment_reminders) AS assignment_reminders,
    count(*) FILTER (WHERE {acting('cloud_sync', 'ud')}) AS cloud_sync,
    count(*) FILTER (WHERE ud.sync_course_names) AS course_name_sync
"""

_FEATURES_SQL = f"""
SELECT {DEVICE_FEATURE_COUNTS}
{ACCOUNT_DEVICES}
WHERE ud.deleted_at IS NULL
"""

# Devices signed in at the end of each day, from their sign-in and removal stamps.
_DAILY_DEVICES_SQL = f"""
SELECT d::date AS day, (
    SELECT count(*) FROM user_devices ud JOIN users u ON u.id = ud.user_id
    WHERE ud.created_at < t.ends
      AND (ud.deleted_at IS NULL OR ud.deleted_at >= t.ends)
      AND (u.deleted_at IS NULL OR u.deleted_at >= t.ends)
) AS devices
FROM generate_series({_TODAY} - 19, {_TODAY}, interval '1 day') AS d,
     LATERAL (SELECT (d::date + 1)::timestamp AT TIME ZONE 'Asia/Taipei' AS ends) AS t
ORDER BY d
"""

_ANONYMOUS_SQL = "SELECT count(*) FROM device_registrations WHERE linked_user_id IS NULL"

_ACCOUNTS_SQL = f"""
SELECT {ACCOUNT_STATE} AS state, count(*) AS users
FROM external_accounts ea
JOIN users u ON u.id = ea.user_id AND u.deleted_at IS NULL
WHERE ea.provider = 'ntust_sso'
GROUP BY 1
"""

# Push jobs and their deliveries are kept a year (server/push/retention.py), so
# each part reads only the last 8 days by the time its index holds; a delivery
# is updated when it is sent. A job that found no device, or ran out of
# attempts with a delivery still pending, fails with no sent or failed
# delivery. One whose deliveries were all skipped (`all_tokens_skipped`), or
# that found no token to send to (`no_active_tokens`, server/push/pipeline.py),
# offered nothing and is not counted. Anonymous devices take bulletins
# without a job.
PUSH_OUTCOMES = """
WITH outcomes AS (
    SELECT j.channel, pd.status, COALESCE(pd.sent_at, pd.updated_at) AS at
    FROM push_deliveries pd JOIN push_jobs j ON j.id = pd.push_job_id
    WHERE pd.status IN ('sent', 'failed') AND pd.updated_at > now() - interval '8 days'
    UNION ALL
    SELECT j.channel, j.status, j.updated_at
    FROM push_jobs j
    WHERE j.status = 'failed' AND j.updated_at > now() - interval '8 days'
      AND COALESCE(j.last_error, '') NOT IN ('all_tokens_skipped', 'no_active_tokens') AND NOT EXISTS (
        SELECT 1 FROM push_deliveries pd
        WHERE pd.push_job_id = j.id AND pd.status IN ('sent', 'failed')
    )
    UNION ALL
    SELECT 'bulletin', status, COALESCE(sent_at, updated_at)
    FROM bulletin_dispatches
    WHERE status IN ('sent', 'failed') AND COALESCE(sent_at, updated_at) > now() - interval '8 days'
)
"""

_CHANNELS_SQL = f"""
{PUSH_OUTCOMES}
SELECT channel,
       count(*) FILTER (WHERE status = 'sent') AS sent,
       count(*) FILTER (WHERE status = 'failed') AS failed
FROM outcomes
WHERE at > now() - interval '24 hours'
GROUP BY channel
ORDER BY sent DESC, channel
"""

_DAILY_PUSHES_SQL = f"""
{PUSH_OUTCOMES}
SELECT d::date AS day,
       count(o.status) FILTER (WHERE o.status = 'sent') AS sent,
       count(o.status) FILTER (WHERE o.status = 'failed') AS failed
FROM generate_series({_TODAY} - 6, {_TODAY}, interval '1 day') AS d
LEFT JOIN outcomes o ON (o.at AT TIME ZONE 'Asia/Taipei')::date = d::date
GROUP BY d
ORDER BY d
"""


@router.get("/stats")
async def user_stats(pool=Depends(get_pool)) -> dict:
    """Counts only, so no audit row: no student is named."""
    async with pool.acquire() as conn:
        users = await conn.fetchrow(_USERS_SQL)
        weekly = await conn.fetch(_WEEKLY_SQL)
        daily_active = await conn.fetch(_DAILY_ACTIVE_SQL)
        active_7d = await conn.fetchval(_ACTIVE_7D_SQL)
        versions = await conn.fetch(_VERSIONS_SQL)
        features = dict(await conn.fetchrow(_FEATURES_SQL))
        daily_devices = await conn.fetch(_DAILY_DEVICES_SQL)
        anonymous = await conn.fetchval(_ANONYMOUS_SQL)
        accounts = {r["state"]: r["users"] for r in await conn.fetch(_ACCOUNTS_SQL)}
        channels = await conn.fetch(_CHANNELS_SQL)
        daily_pushes = await conn.fetch(_DAILY_PUSHES_SQL)
    return {
        "users": {**dict(users), "weekly": [dict(r) for r in weekly]},
        "active": {"last_7d": active_7d, "daily": [dict(r) for r in daily_active]},
        "devices": {
            "versions": [dict(r) for r in versions],
            "features": features,
            "daily": [dict(r) for r in daily_devices],
        },
        "anonymous_devices": anonymous,
        "accounts": {k: accounts.get(k, 0) for k in ("signed_in", "needs_sign_in", "failing")},
        "pushes": {
            "channels": [dict(r) for r in channels],
            "daily": [dict(r) for r in daily_pushes],
        },
    }


# The term the apps take as current (server/academic_calendar/terms.py), or
# while none is published the earliest term, then the user's newest enrolled semester.
TERM_SQL = f"""
SELECT COALESCE(
    (SELECT code FROM semester_terms WHERE start_date <= {_TODAY}
     ORDER BY start_date DESC, code DESC LIMIT 1),
    (SELECT code FROM semester_terms ORDER BY start_date, code DESC LIMIT 1),
    (SELECT semester FROM user_courses
     WHERE user_id = $1 AND enrollment_status = 'enrolled'
       AND schedule_json NOT IN ('{{}}'::jsonb, '[]'::jsonb)
     ORDER BY (source = 'ntust_portal' OR semester ~ '^[0-9]{{3}}[12H]$') DESC,
              semester COLLATE "C" DESC
     LIMIT 1)
)
"""

WEEK_SQL = f"SELECT {_TODAY} - (extract(isodow FROM {_TODAY})::int - 1)"

# Enrolled courses of the term, each meeting as course_meetings reads it.
COURSES_SQL = """
SELECT c.id, c.course_no, c.course_name AS name, c.classroom,
       (SELECT coalesce(jsonb_agg(jsonb_build_object('day', weekday, 'periods', periods)
                                 ORDER BY weekday), '[]')
        FROM course_meetings(c.schedule_json)) AS schedule,
       COALESCE(
           array_agg(s.skipped_on ORDER BY s.skipped_on) FILTER (WHERE s.id IS NOT NULL),
           '{}'
       ) AS skipped
FROM user_courses c
LEFT JOIN user_course_skipped_dates s
    ON s.user_course_id = c.id AND s.deleted_at IS NULL
   AND s.skipped_on BETWEEN $3 AND $3 + 6
WHERE c.user_id = $1 AND c.semester = $2 AND c.enrollment_status = 'enrolled'
GROUP BY c.id
ORDER BY c.course_name, c.id
"""

# The school's changes to those courses still reaching a class day this week.
CHANGES_SQL = """
SELECT ch.course_no, ch.kind, ch.mode, ch.start_date, ch.end_date,
       ch.excluded_weekdays, ch.periods, ch.room, ch.start_time, ch.end_time,
       ch.note_zh, ch.note_en,
       course_class_days(ch.term_code, uc.schedule_json, greatest(ch.start_date, $3),
                         ch.end_date, ch.excluded_weekdays, ch.periods) AS class_days
FROM course_changes ch
CROSS JOIN LATERAL (
    SELECT schedule_json FROM user_courses
    WHERE user_id = $1 AND semester = ch.term_code AND course_no = ch.course_no
      AND enrollment_status = 'enrolled'
    ORDER BY id LIMIT 1
) AS uc
WHERE ch.term_code = $2 AND ch.end_date >= $3
ORDER BY ch.start_date, ch.id
"""

PUSH_AT = "COALESCE(pd.sent_at, pd.updated_at, j.cancelled_at, j.updated_at)"
SETTLED_DELIVERIES = "('sent', 'failed')"
# One row per delivery that settled, or per job that ended without one, of account $1.
PUSH_OUTCOME_ROWS = f"""
FROM push_jobs j
LEFT JOIN push_deliveries pd ON pd.push_job_id = j.id AND pd.status IN {SETTLED_DELIVERIES}
WHERE j.user_id = $1
  AND (pd.id IS NOT NULL OR j.status IN ('failed', 'cancelled'))
"""
