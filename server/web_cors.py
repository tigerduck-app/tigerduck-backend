"""CORS for TigerDuck Web, on the routes it calls and for its origins only
(docs/web-sessions.md, section 7).

The web reads `/v4/sync/full` with its Bearer token and the public
calendar and bulletin routes with nothing, so those answer without
credentials. Only the routes that set or read its cookie allow them. Any
other route, method or origin gets no CORS headers, and a browser refuses
the answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import Response

from server.config import Settings

#: (method, path below the /v4 base, credentials). `{}` is one path segment.
WEB_ROUTES: tuple[tuple[str, str, bool], ...] = (
    ("GET", "/sync/full", False),
    ("GET", "/calendar/semesters", False),
    ("GET", "/calendar/course-changes", False),
    ("GET", "/bulletins/taxonomy", False),
    ("GET", "/bulletins", False),
    ("GET", "/bulletins/{}", False),
    ("POST", "/web-auth/pairings", False),
    ("POST", "/web-auth/pairings/{}/poll", True),
    ("POST", "/web-auth/pairings/{}/cancel", False),
    ("POST", "/web-auth/session/refresh", True),
    ("POST", "/web-auth/session/sign-out", True),
)
_ALLOW_HEADERS = "Authorization, Content-Type"
_EXPOSE_HEADERS = "Retry-After"
_MAX_AGE = "600"


@dataclass(frozen=True)
class _Route:
    method: str
    path: re.Pattern[str]
    credentials: bool


def _compile(settings: Settings) -> tuple[_Route, ...]:
    base = settings.api_v4_base_path.rstrip("/")
    return tuple(
        _Route(
            method,
            re.compile("[^/]+".join(re.escape(part) for part in f"{base}{path}".split("{}"))),
            credentials,
        )
        for method, path, credentials in WEB_ROUTES
    )


class WebCors:
    def __init__(self, settings: Settings) -> None:
        self._origins = settings.web_allowed_origins
        self._routes = _compile(settings) if settings.api_v4_base_path else ()

    def route(self, method: str, path: str) -> _Route | None:
        return next(
            (r for r in self._routes if r.method == method and r.path.fullmatch(path)),
            None,
        )

    def preflight(self, request: Request) -> Response | None:
        """The answer to a preflight for a web route from a web origin;
        None for any other, which then goes on as it would without CORS."""
        if request.method != "OPTIONS":
            return None
        method = request.headers.get("access-control-request-method")
        origin = request.headers.get("origin")
        if method is None or origin not in self._origins:
            return None
        route = self.route(method, request.url.path)
        if route is None:
            return None
        headers = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": route.method,
            "Access-Control-Allow-Headers": _ALLOW_HEADERS,
            "Access-Control-Max-Age": _MAX_AGE,
            "Vary": "Origin",
        }
        if route.credentials:
            headers["Access-Control-Allow-Credentials"] = "true"
        return Response(status_code=204, headers=headers)

    def decorate(self, request: Request, response: Response) -> Response:
        """Add CORS headers to an answer of a web route."""
        route = self.route(request.method, request.url.path)
        if route is None:
            return response
        response.headers.append("Vary", "Origin")
        origin = request.headers.get("origin")
        if origin in self._origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Expose-Headers"] = _EXPOSE_HEADERS
            if route.credentials:
                response.headers["Access-Control-Allow-Credentials"] = "true"
        return response
