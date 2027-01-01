"""What `/v4` answers differently from `/v3` on every route: it implies
TigerSync protocol 2 (`ClockProtocolDep`), and every error it sends is the
envelope `{"error", "message", ...}` (docs/api-v4.md).

The routes keep `/v3`'s `HTTPException` details. The envelope is built from
the error body afterwards, for `/v4` paths only, so `/v3` bodies stay as
they are.
"""

from __future__ import annotations

import json
from http import HTTPStatus

from starlette.requests import Request
from starlette.responses import Response

#: Every code a `/v4` error carries, with the English message sent beside it.
CODES = {
    "not_enabled": "This is not turned on for the account.",
    "device_id_required": "This session carries no device id.",
    "moodle_token_required": "Sign-in needs a Moodle token.",
    "missing_bearer_token": "No bearer token was sent.",
    "invalid_access_token": "The access token is invalid or has expired.",
    "session_revoked": "The session has ended; sign in again.",
    "session_user_mismatch": "The session belongs to another account; sign in again.",
    "invalid_refresh_token": "The refresh token is invalid.",
    "refresh_token_expired": "The refresh token has expired.",
    "moodle_verification_failed": "Moodle did not accept the token.",
    "account_suspended": "The account is suspended.",
    "device_secret_invalid": "The device secret is missing or does not match.",
    "not_found": "No such route.",
    "method_not_allowed": "The route does not take this method.",
    "device_not_found": "No such device.",
    "course_not_found": "No such course.",
    "assignment_not_found": "No such assignment.",
    "holiday_not_found": "No such holiday.",
    "settings_document_not_found": "No such settings document.",
    "subscription_not_found": "No such subscription.",
    "bulletin_not_found": "No such bulletin.",
    "term_not_found": "No such term.",
    "too_many_courses": "The request lists more courses than one request may.",
    "too_many_stored_courses": "The account holds as many courses as one may.",
    "too_many_assignments": "The account holds as many assignments as one may.",
    "course_catalog_not_found": "No course catalog for this term.",
    "school_events_not_found": "No school calendar has been read yet.",
    "app_icon_not_found": "No such app icon.",
    "testflight_builds_not_found": "The TestFlight builds have not been read yet.",
    "clock_ahead": "The hlc is ahead of the server's clock.",
    "login_conflict_retry": "Another sign-in won a race; try again.",
    "settings_conflict": "The settings document changed since base_revision.",
    "subscription_conflict": "The subscription changed since base_revision.",
    "sync_revision_expired": "The change log no longer reaches since_revision; sync in full.",
    "api_retired": "This API version is retired; update the app.",
    "app_version_retired": "This app version is no longer supported; update the app.",
    "invalid_request": "The request did not validate.",
    "hlc_required": "This write needs an age_ms or an hlc.",
    "add_not_in_courses": "Every add must name a course in courses.",
    "activity_id_mismatch": "activity_id is not scenario::source_id.",
    "unknown_namespace": "No such settings namespace.",
    "too_many_login_attempts": "Too many sign-in attempts; try again later.",
    "too_many_refresh_attempts": "Too many refresh attempts; try again later.",
    "too_many_credential_updates": "Too many credential updates; try again later.",
    "too_many_registration_attempts": "Too many registrations; try again later.",
    "too_many_sync_reports": "Too many sync reports; try again later.",
    "too_many_crash_reports": "Too many crash reports; try again later.",
    "too_many_pen_pal_codes": "Too many pairing codes tried; try again later.",
    "too_many_pen_pal_requests": "Too many pen pal requests; try again later.",
    "too_many_pen_pal_reports": "Too many reports today.",
    "too_many_captcha_reads": "Too many captchas read in 30 days; type the code instead.",
    "invalid_captcha": "The body is not a PNG of at most 64 KB.",
    "captcha_unavailable": "The captcha reader is not available; type the code instead.",
    "too_many_evaluation_reports": "Too many course evaluation reports today.",
    "code_not_found": "No such pairing code.",
    "own_code": "This is your own pairing code.",
    "request_gone": "The request to pair is no longer there.",
    "already_pen_pals": "You are already pen pals.",
    "sync_off": "This needs TigerSync and course sync on.",
    "pen_pal_unavailable": "The other student cannot pair now.",
    "pen_pal_limit": "One of you has 100 pen pals already.",
    "suspended": "An operator stopped this account's new pen pals.",
    "blocked_by_me": "You blocked this student.",
    "request_limit": "Too many requests by student ID are standing.",
    "request_not_found": "No such request.",
    "request_unavailable": "The other student cannot be paired with now.",
    "student_not_found": "No such student among your requests and pen pals.",
    "pen_pal_not_found": "No such pen pal.",
    "paused": "One of the two students shares nothing now.",
    "class_table_frozen": "The pen pal has turned the live class table off.",
    "not_allowed": "The pen pal does not share this.",
    "internal_error": "Internal server error.",
    "auth_not_configured": "Sign-in is not configured on this server.",
    "moodle_unreachable": "Moodle did not answer.",
}

# `/v3` details that are prose, and the code `/v4` sends for each. Starlette's
# own 404 and 405 details become codes from their status phrase (`_code`).
_PROSE = {
    "device not found": "device_not_found",
    "settings document not found": "settings_document_not_found",
    "subscription not found": "subscription_not_found",
    "bulletin not found": "bulletin_not_found",
    "too many refresh attempts, try again later": "too_many_refresh_attempts",
}


def under(path: str, prefix: str) -> bool:
    """`path` is `prefix` or below it; an empty prefix holds nothing."""
    prefix = prefix.rstrip("/")
    return bool(prefix) and (path == prefix or path.startswith(prefix + "/"))


def speaks_v4(request: Request) -> bool:
    return under(request.url.path, request.app.state.settings.api_v4_base_path)


def _code(status: int, detail: object) -> str:
    if isinstance(detail, str):
        if detail.startswith("unknown namespace "):
            return "unknown_namespace"
        if detail in _PROSE:
            return _PROSE[detail]
        if detail.isidentifier() and detail.islower():
            return detail
    if status == 500:
        return "internal_error"
    return HTTPStatus(status).phrase.lower().replace(" ", "_").replace("-", "_")


def envelope(status: int, content: object) -> dict:
    """The `/v4` body for an error whose `/v3` body is `content` (None when
    it had no JSON one). A body that already names its `error`, such as
    `settings_conflict`, keeps its fields beside it."""
    if isinstance(content, dict) and isinstance(content.get("error"), str):
        code = content["error"]
        fields = {k: v for k, v in content.items() if k != "error"}
    elif isinstance(content, dict) and isinstance(content.get("detail"), list):
        code, fields = "invalid_request", {"fields": content["detail"]}
    else:
        detail = content.get("detail") if isinstance(content, dict) else None
        code, fields = _code(status, detail), {}
        if code not in CODES and isinstance(detail, str):
            fields["message"] = detail
    message = fields.pop("message", None) or CODES.get(code) or HTTPStatus(status).phrase
    return {"error": code, "message": message, **fields}


def error_response(status: int, content: object, headers=()) -> Response:
    # ASCII JSON, as for the `/v3` 422 (`main.py`): a lone surrogate in a
    # `loc` key would fail to encode as UTF-8.
    answer = Response(
        json.dumps(envelope(status, content)), status_code=status, media_type="application/json"
    )
    for name, value in headers:
        if name not in ("content-length", "content-type"):
            answer.headers.append(name, value)
    return answer


async def enveloped(response: Response) -> Response:
    """`response`, an error a `/v4` route sent, with its body in the envelope."""
    body = b"".join([chunk async for chunk in response.body_iterator])
    try:
        content = json.loads(body)
    except ValueError:
        content = None
    return error_response(response.status_code, content, response.headers.items())
