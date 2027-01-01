"""The newest TestFlight builds, which an app installed from TestFlight cannot
ask Apple for: App Store Connect answers only a team's key, so the backend
reads them and `GET /v4/app-builds/testflight` passes them on.

They are kept in memory. The one worker (server/AGENTS.md) reads them again
as it starts.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt as pyjwt
import structlog

from server.config import Settings

logger = structlog.get_logger(__name__)

BUILDS_URL = "https://api.appstoreconnect.apple.com/v1/builds"
AUDIENCES = {"internal": "internalBuildState", "external": "externalBuildState"}
#: The beta state of a build that has been given to testers.
TESTABLE = "IN_BETA_TESTING"
PLATFORMS = {"ios": "IOS", "ipados": "IOS", "macos": "MAC_OS"}
#: Apple refuses a token that lives longer than 20 minutes.
TOKEN_SECONDS = 600


@dataclass(frozen=True)
class Build:
    version: str
    build: str


class BetaBuilds:
    """`newest["IOS"]["external"]` is the newest build in external testing on
    the phone, or None for nothing."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport
        self.newest: dict[str, dict[str, Build | None]] = {}

    async def refresh(self) -> None:
        """The scheduler job. A platform that fails keeps its last answer, and
        its error is raised once the other has been read."""
        token = await asyncio.to_thread(self._token)
        async with httpx.AsyncClient(
            transport=self._transport, timeout=20, headers={"Authorization": f"Bearer {token}"}
        ) as client:
            reads = await asyncio.gather(
                *(self._read(client, platform) for platform in set(PLATFORMS.values())),
                return_exceptions=True,
            )
        for error in filter(None, reads):
            raise error

    async def _read(self, client: httpx.AsyncClient, platform: str) -> None:
        newest = newest_builds(await self._builds(client, platform))
        if newest != self.newest.get(platform):
            logger.info("testflight.builds_changed", platform=platform, newest=newest)
        self.newest[platform] = newest

    def _token(self) -> str:
        now = int(time.time())
        return pyjwt.encode(
            {
                "iss": self._settings.app_store_connect_issuer_id,
                "iat": now,
                "exp": now + TOKEN_SECONDS,
                "aud": "appstoreconnect-v1",
            },
            self._settings.app_store_connect_key_path.read_text(),
            algorithm="ES256",
            headers={"kid": self._settings.app_store_connect_key_id},
        )

    async def _builds(self, client: httpx.AsyncClient, platform: str) -> dict[str, Any]:
        builds: dict[str, Any] = {"data": [], "included": []}
        url: str | None = BUILDS_URL
        params: dict[str, str] | None = {
            "filter[app]": self._settings.app_store_app_id,
            "filter[preReleaseVersion.platform]": platform,
            "filter[processingState]": "VALID",
            "filter[expired]": "false",
            "include": "preReleaseVersion,buildBetaDetail",
            "limit": "200",
        }
        while url:
            answer = await client.get(url, params=params)
            page = answer.raise_for_status().json()
            builds["data"] += page["data"]
            builds["included"] += page.get("included", [])
            url, params = page.get("links", {}).get("next"), None
        return builds


def load_beta_builds(settings: Settings) -> BetaBuilds | None:
    """None without the key and both its ids: the backend runs and reads no builds."""
    ids = (settings.app_store_connect_key_id, settings.app_store_connect_issuer_id)
    if not any(ids):
        return None
    path = settings.app_store_connect_key_path
    if not all(ids) or not path.is_file():
        reason = "id_missing" if not all(ids) else "no_key_file"
        logger.error("testflight.disabled", reason=reason, path=str(path))
        return None
    return BetaBuilds(settings)


def newest_builds(answer: dict[str, Any]) -> dict[str, Build | None]:
    """The highest build number in testing for each audience, out of a
    `GET /v1/builds` answer."""
    included = {
        (item["type"], item["id"]): item["attributes"] for item in answer.get("included", [])
    }

    def related(build: dict[str, Any], name: str) -> dict[str, Any]:
        link = build["relationships"].get(name, {}).get("data")
        return included.get((link["type"], link["id"]), {}) if link else {}

    newest: dict[str, Build | None] = dict.fromkeys(AUDIENCES)
    for build in answer["data"]:
        number = build["attributes"]["version"]
        version = related(build, "preReleaseVersion").get("version")
        if not version or not number.isdecimal():
            continue
        states = related(build, "buildBetaDetail")
        for audience, state in AUDIENCES.items():
            held = newest[audience]
            if states.get(state) == TESTABLE and (held is None or int(number) > int(held.build)):
                newest[audience] = Build(version, number)
    return newest
