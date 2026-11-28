"""What a web pairing records of the browser asking, for the app's approve
screen and its list of web sessions (docs/web-sessions.md, section 2):
browser and system from the User-Agent, a coarse place and network from
the client's address. The raw User-Agent and the address are not kept."""

from __future__ import annotations

import ipaddress
import re

from fastapi import Request

from server.config import Settings

# Checked in order: Edge, Opera and Samsung Internet also say Chrome and
# Safari, and Chrome also says Safari.
_BROWSERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Edge", re.compile(r"\b(?:Edg|EdgA|EdgiOS)/")),
    ("Opera", re.compile(r"\b(?:OPR|OPiOS)/")),
    ("Samsung Internet", re.compile(r"\bSamsungBrowser/")),
    ("Firefox", re.compile(r"\b(?:Firefox|FxiOS)/")),
    ("Chrome", re.compile(r"\b(?:Chrome|CriOS|Chromium)/")),
    ("Safari", re.compile(r"\bVersion/[\d.]+.*\bSafari/")),
)
# Android and ChromeOS also say Linux; iPadOS in its desktop mode says Mac.
_SYSTEMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("iPadOS", re.compile(r"\biPad\b")),
    ("iOS", re.compile(r"\b(?:iPhone|iPod)\b")),
    ("Android", re.compile(r"\bAndroid\b")),
    ("ChromeOS", re.compile(r"\bCrOS\b")),
    ("macOS", re.compile(r"\bMac OS X\b|\bMacintosh\b")),
    ("Windows", re.compile(r"\bWindows\b")),
    ("Linux", re.compile(r"\bLinux\b")),
)
_MAX_PLACE_LENGTH = 64
_COUNTRY = re.compile(r"[A-Z]{2}")
# Cloudflare's codes for no country: unknown, and Tor.
_NO_COUNTRY = frozenset({"XX", "T1"})


def describe(request: Request, settings: Settings) -> dict[str, str | None]:
    browser, system = parse_user_agent(request.headers.get("user-agent", ""))
    city = region = country = None
    if settings.web_pairing_location_headers:
        city = _place(request.headers.get("cf-ipcity"))
        region = _place(request.headers.get("cf-region"))
        code = (request.headers.get("cf-ipcountry") or "").strip().upper()
        country = code if _COUNTRY.fullmatch(code) and code not in _NO_COUNTRY else None
    return {
        "browser": browser,
        "os": system,
        "city": city,
        "region": region,
        "country": country,
        "network": network_of(request.client.host if request.client else None),
    }


def parse_user_agent(user_agent: str) -> tuple[str | None, str | None]:
    browser = next((name for name, p in _BROWSERS if p.search(user_agent)), None)
    system = next((name for name, p in _SYSTEMS if p.search(user_agent)), None)
    return browser, system


def network_of(host: str | None) -> str | None:
    """The client's /24 (IPv4) or /48 (IPv6), or None for no address."""
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


def _place(value: str | None) -> str | None:
    """A header's place name. Starlette reads header bytes as Latin-1, and
    Cloudflare sends UTF-8."""
    if not value:
        return None
    try:
        value = value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    value = "".join(ch for ch in value if ch.isprintable()).strip()
    return value[:_MAX_PLACE_LENGTH] or None
