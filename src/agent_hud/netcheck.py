"""Read listening TCP sockets from Linux procfs without opening sockets."""

from __future__ import annotations

import ipaddress
import sys
from pathlib import Path

Listener = tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int]


def read_listeners(
    proc_root: Path = Path("/proc"),
    *,
    platform: str | None = None,
) -> frozenset[Listener] | None:
    if not (sys.platform if platform is None else platform).startswith("linux"):
        return None
    listeners: set[Listener] = set()
    readable = False
    for filename, size in (("tcp", 4), ("tcp6", 16)):
        try:
            lines = (proc_root / "net" / filename).read_bytes().splitlines()
        except OSError:
            continue
        readable = True
        for line in lines[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != b"0A":
                continue
            try:
                address, port = fields[1].split(b":")
                if len(address) != size * 2 or len(port) != 4:
                    continue
                if any(char not in b"0123456789abcdefABCDEF" for char in port):
                    continue
                packed = bytes.fromhex(address.decode("ascii"))
                if len(packed) != size:
                    continue
                # procfs prints each 32-bit word in host byte order.
                if sys.byteorder == "little":
                    packed = b"".join(packed[i : i + 4][::-1] for i in range(0, size, 4))
                number = int(port, 16)
                if not 0 <= number <= 65535:
                    continue
                listeners.add((ipaddress.ip_address(packed), number))
            except (ValueError, UnicodeDecodeError):
                continue
    return frozenset(listeners) if readable else None


def accepts(listeners: frozenset[Listener], host: str, port: int) -> bool:
    address = ipaddress.ip_address(host)
    for listener, number in listeners:
        if number != port:
            continue
        if listener == address:
            return True
        if isinstance(listener, ipaddress.IPv6Address):
            if listener.is_unspecified or listener.ipv4_mapped == address:
                return True
        elif listener.is_unspecified and address.version == 4:
            return True
    return False
