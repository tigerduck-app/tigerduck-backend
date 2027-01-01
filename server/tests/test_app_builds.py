"""`/v4/app-builds/testflight` and the App Store Connect reads behind it."""

from __future__ import annotations

import httpx
import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from server.app_home.testflight import BetaBuilds, Build, load_beta_builds, newest_builds
from server.scheduler.runtime import build_scheduler

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _answer(*builds: tuple[str, str, str, str]) -> dict:
    """A `GET /v1/builds` answer of (version, build, internal state, external state)."""
    data, included = [], []
    for version, number, internal, external in builds:
        data.append({
            "type": "builds", "id": f"b{number}", "attributes": {"version": number},
            "relationships": {
                "preReleaseVersion": {"data": {"type": "preReleaseVersions", "id": f"v{number}"}},
                "buildBetaDetail": {"data": {"type": "buildBetaDetails", "id": f"d{number}"}},
            },
        })
        included += [
            {"type": "preReleaseVersions", "id": f"v{number}", "attributes": {"version": version}},
            {
                "type": "buildBetaDetails", "id": f"d{number}",
                "attributes": {"internalBuildState": internal, "externalBuildState": external},
            },
        ]
    return {"data": data, "included": included}


TESTING = "IN_BETA_TESTING"


@pytest.fixture
def key(tmp_path):
    private = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "app_store_connect.p8"
    path.write_bytes(private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))
    return path, private.public_key()


@pytest.fixture
def settings(test_settings, key):
    return test_settings.model_copy(update={
        "app_store_connect_key_id": "KEY1234567", "app_store_connect_issuer_id": "issuer-1",
        "app_store_connect_key_path": key[0],
    })


async def test_each_audience_has_its_highest_build_it_can_install():
    answer = _answer(
        ("4.3.2", "159", "PROCESSING", "PROCESSING"),
        ("4.3.1", "99", TESTING, TESTING),
        ("4.3.1", "158", TESTING, "WAITING_FOR_BETA_REVIEW"),
        ("4.3.0", "156", TESTING, TESTING),
        ("4.3.1", "157", TESTING, "READY_FOR_BETA_SUBMISSION"),
        ("4.3.1", "1.2", TESTING, TESTING),
    )

    assert newest_builds(answer) == {
        "internal": Build("4.3.1", "158"), "external": Build("4.3.0", "156"),
    }
    assert newest_builds(_answer()) == {"internal": None, "external": None}
    bare = {"data": [{"attributes": {"version": "1"}, "relationships": {"preReleaseVersion": {"data": None}}}]}
    assert newest_builds(bare) == {"internal": None, "external": None}


async def test_the_key_signs_a_short_token_and_both_platforms_are_read(settings, key):
    asked = []

    def apple(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        number = "157" if request.url.params["filter[preReleaseVersion.platform]"] == "IOS" else "150"
        return httpx.Response(200, json=_answer(("4.3.1", number, TESTING, TESTING)))

    builds = BetaBuilds(settings, transport=httpx.MockTransport(apple))
    await builds.refresh()

    assert builds.newest["IOS"]["external"] == Build("4.3.1", "157")
    assert builds.newest["MAC_OS"]["internal"] == Build("4.3.1", "150")
    assert {r.url.host for r in asked} == {"api.appstoreconnect.apple.com"}
    assert {r.url.params["filter[app]"] for r in asked} == {"6761084888"}
    token = asked[0].headers["Authorization"].removeprefix("Bearer ")
    assert pyjwt.get_unverified_header(token)["kid"] == "KEY1234567"
    claims = pyjwt.decode(token, key[1], algorithms=["ES256"], audience="appstoreconnect-v1")
    assert claims["iss"] == "issuer-1"
    assert claims["exp"] - claims["iat"] <= 20 * 60


async def test_a_failed_read_keeps_the_last_answer(settings):
    status = 200

    def apple(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=_answer(("4.3.1", "157", TESTING, TESTING)))

    builds = BetaBuilds(settings, transport=httpx.MockTransport(apple))
    await builds.refresh()
    held = dict(builds.newest)
    status = 500

    with pytest.raises(httpx.HTTPStatusError):
        await builds.refresh()
    assert builds.newest == held


@pytest.mark.parametrize(("failing", "read"), [("IOS", "MAC_OS"), ("MAC_OS", "IOS")])
async def test_a_platform_that_fails_does_not_keep_the_other_from_being_read(settings, failing, read):
    def apple(request: httpx.Request) -> httpx.Response:
        if request.url.params["filter[preReleaseVersion.platform]"] == failing:
            raise httpx.ConnectTimeout("slow")
        return httpx.Response(200, json=_answer(("4.3.1", "157", TESTING, TESTING)))

    builds = BetaBuilds(settings, transport=httpx.MockTransport(apple))
    with pytest.raises(httpx.ConnectTimeout):
        await builds.refresh()
    assert builds.newest == {read: {a: Build("4.3.1", "157") for a in ("internal", "external")}}


async def test_every_page_is_read(settings):
    def apple(request: httpx.Request) -> httpx.Response:
        if "cursor" in request.url.params:
            return httpx.Response(200, json=_answer(("4.3.0", "156", TESTING, TESTING)))
        first = _answer(("4.3.1", "157", TESTING, "WAITING_FOR_BETA_REVIEW"))
        return httpx.Response(200, json=first | {"links": {"next": f"{request.url.copy_with(query=None)}?cursor=2"}})

    builds = BetaBuilds(settings, transport=httpx.MockTransport(apple))
    await builds.refresh()

    assert builds.newest["IOS"] == {"internal": Build("4.3.1", "157"), "external": Build("4.3.0", "156")}


async def test_builds_are_read_only_with_the_key_and_both_ids(test_settings, settings, tmp_path):
    incomplete = (
        {"app_store_connect_key_id": ""}, {"app_store_connect_issuer_id": ""},
        {"app_store_connect_key_path": tmp_path / "missing.p8"},
    )
    assert isinstance(load_beta_builds(settings), BetaBuilds)
    assert load_beta_builds(test_settings) is None
    assert [load_beta_builds(settings.model_copy(update=update)) for update in incomplete] == [None] * 3


async def test_the_route_answers_the_callers_platform(client, settings):
    builds = BetaBuilds(settings)
    client.app.state.testflight_builds = None
    try:
        off = await client.get("/v4/app-builds/testflight", params={"platform": "ios"})
        client.app.state.testflight_builds = builds
        unread = await client.get("/v4/app-builds/testflight", params={"platform": "ios"})
        builds.newest = {"IOS": {"internal": Build("4.3.1", "157"), "external": None}}
        read = [
            await client.get("/v4/app-builds/testflight", params={"platform": platform})
            for platform in ("ios", "ipados", "macos", "android")
        ]
        v3 = await client.get("/v3/app-builds/testflight", params={"platform": "ios"})
    finally:
        client.app.state.testflight_builds = None

    assert [(r.status_code, r.json()["error"]) for r in (off, unread)] == [(404, "testflight_builds_not_found")] * 2
    assert read[0].json() == {"internal": {"version": "4.3.1", "build": "157"}, "external": None}
    assert [r.status_code for r in read] == [200, 200, 404, 422]
    assert v3.status_code == 404


async def test_the_job_runs_only_with_a_key(test_settings, settings):
    def jobs(builds):
        scheduler = build_scheduler(object(), object(), test_settings, llm=object(), testflight_builds=builds)
        return {job.id for job in scheduler.get_jobs()}

    assert jobs(BetaBuilds(settings)) - jobs(None) == {"testflight_refresh"}
