"""Shared validation for agent names, loopback URLs and systemd units."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from urllib.parse import urlsplit

WINDOWS_RESERVED: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{number}" for number in range(1, 10)}
    | {f"lpt{number}" for number in range(1, 10)}
)
UNIT_NAME: re.Pattern[str] = re.compile(r"[A-Za-z0-9:_.\\@-]+")


def agent_name(value: str) -> str:
    value = value.lower()
    if (
        len(value) > 64
        or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", value)
        or ".." in value
        or value.endswith(".")
        or value.partition(".")[0] in WINDOWS_RESERVED
    ):
        raise ValueError("invalid agent name")
    return value


def loopback_url(value: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "http"
        or not url.hostname
        or url.username is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("expected a loopback HTTP base URL")
    # Normalize localhost without involving DNS.
    host = ipaddress.ip_address("127.0.0.1" if url.hostname == "localhost" else url.hostname)
    if not host.is_loopback:
        raise ValueError("expected a loopback address")
    address = f"[{host}]" if host.version == 6 else str(host)
    return f"http://{address}:{url.port if url.port is not None else 80}"


def url_host_port(normalized: str) -> tuple[str, int]:
    url = urlsplit(normalized)
    if url.hostname is None or url.port is None:
        raise ValueError("expected a normalized URL with a host and port")
    return url.hostname, url.port


def unit_names(values: Iterable[str]) -> tuple[str, ...]:
    result = []
    seen = set()
    for value in values:
        name = value.strip()
        if not name:
            continue
        if name.startswith("-") or not UNIT_NAME.fullmatch(name):
            raise ValueError("invalid systemd unit name")
        if name not in seen:
            result.append(name)
            seen.add(name)
    return tuple(result)
