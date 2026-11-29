"""What a web pairing records of the browser (server/auth/web_client.py)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from server.auth.web_client import describe, network_of, parse_user_agent
from server.config import Settings


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
            " (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            ("Chrome", "macOS"),
        ),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15"
            " (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
            ("Safari", "iOS"),
        ),
        (
            "Mozilla/5.0 (iPad; CPU OS 18_1 like Mac OS X) AppleWebKit/605.1.15"
            " (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1",
            ("Chrome", "iPadOS"),
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko)"
            " Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
            ("Edge", "Windows"),
        ),
        (
            "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
            ("Firefox", "Linux"),
        ),
        (
            "Mozilla/5.0 (Linux; Android 14; SM-S921B) AppleWebKit/537.36 (KHTML, like Gecko)"
            " SamsungBrowser/26.0 Chrome/122.0.0.0 Mobile Safari/537.36",
            ("Samsung Internet", "Android"),
        ),
        (
            "Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko)"
            " Chrome/131.0.0.0 Safari/537.36 OPR/115.0.0.0",
            ("Opera", "ChromeOS"),
        ),
        ("curl/8.7.1", (None, None)),
        ("", (None, None)),
    ],
)
def test_browsers_and_systems(user_agent: str, expected: tuple) -> None:
    assert parse_user_agent(user_agent) == expected


def test_limit_keys_count_ipv4_by_address_and_ipv6_by_its_64() -> None:
    from server.auth.web_client import limit_key

    assert limit_key("203.0.113.77") == "203.0.113.77"
    assert limit_key("2001:db8:1234:5678::1") == "2001:db8:1234:5678::/64"
    assert limit_key("2001:db8:1234:5678:ffff:ffff:ffff:ffff") == "2001:db8:1234:5678::/64"
    assert limit_key("fe80::1%eth0") == "fe80::/64"
    assert limit_key("::ffff:203.0.113.77") == "203.0.113.77"
    assert limit_key("testclient") == "testclient"
    assert limit_key(None) == "unknown"


def test_networks() -> None:
    assert network_of("203.0.113.77") == "203.0.113.0/24"
    assert network_of("2001:db8:1234:5678::1") == "2001:db8:1234::/48"
    assert network_of("::ffff:203.0.113.77") == "203.0.113.0/24"
    assert network_of("testclient") is None
    assert network_of(None) is None


def _request(headers: dict) -> SimpleNamespace:
    return SimpleNamespace(headers=headers, client=SimpleNamespace(host="203.0.113.77"))


def test_the_place_comes_from_cloudflare_only_when_turned_on() -> None:
    headers = {
        "user-agent": "",
        "cf-ipcity": "Taipei",
        "cf-region": "Taipei City",
        "cf-ipcountry": "tw",
    }
    off = describe(_request(headers), Settings(_env_file=None, env="development"))
    on = describe(
        _request(headers),
        Settings(_env_file=None, env="development", web_pairing_location_headers=True),
    )

    assert (off["city"], off["region"], off["country"]) == (None, None, None)
    assert (on["city"], on["region"], on["country"]) == ("Taipei", "Taipei City", "TW")
    assert on["network"] == off["network"] == "203.0.113.0/24"


def _place_on() -> Settings:
    return Settings(_env_file=None, env="development", web_pairing_location_headers=True)


def test_the_map_point_is_kept_to_a_tenth_of_a_degree() -> None:
    headers = {"cf-iplatitude": "25.03297", "cf-iplongitude": "121.56541"}
    on = describe(_request(headers), _place_on())
    off = describe(_request(headers), Settings(_env_file=None, env="development"))

    assert (on["latitude"], on["longitude"]) == (25.0, 121.6)
    assert (off["latitude"], off["longitude"]) == (None, None)
    south_west = describe(
        _request({"cf-iplatitude": "-33.86882", "cf-iplongitude": "-0.04"}), _place_on()
    )
    assert (south_west["latitude"], south_west["longitude"]) == (-33.9, 0.0)
    assert str(south_west["longitude"]) == "0.0"


@pytest.mark.parametrize(
    "value", ["", "north", "nan", "NaN", "inf", "-inf", "1e400", "90.1", "-90.5", "0x10"]
)
def test_a_latitude_that_is_no_number_in_range_is_none(value: str) -> None:
    described = describe(_request({"cf-iplatitude": value}), _place_on())
    assert described["latitude"] is None


@pytest.mark.parametrize("value", ["180.01", "-181", "nan", "garbage"])
def test_a_longitude_that_is_no_number_in_range_is_none(value: str) -> None:
    described = describe(_request({"cf-iplongitude": value}), _place_on())
    assert described["longitude"] is None


def test_the_edges_of_the_ranges_are_kept() -> None:
    described = describe(
        _request({"cf-iplatitude": "-90", "cf-iplongitude": "180"}), _place_on()
    )
    assert (described["latitude"], described["longitude"]) == (-90.0, 180.0)


def test_a_place_is_read_as_utf8_and_kept_short() -> None:
    settings = Settings(_env_file=None, env="development", web_pairing_location_headers=True)
    city = "臺北".encode().decode("latin-1")
    described = describe(
        _request({"cf-ipcity": city, "cf-region": "x" * 200, "cf-ipcountry": "XX"}), settings
    )
    assert described["city"] == "臺北"
    assert len(described["region"]) == 64
    assert described["country"] is None


def test_a_long_user_agent_is_read_in_linear_time() -> None:
    """W1 parses it on the event loop for anyone who asks for a pairing."""
    import time

    for user_agent in ("Version/1." + "1" * 8000 + " " * 8000, "Version/1 " * 1600):
        started = time.perf_counter()
        parse_user_agent(user_agent)
        assert time.perf_counter() - started < 0.05
