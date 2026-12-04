import ipaddress

import pytest

from agent_hud import netcheck


def write_table(proc, filename, *rows):
    net = proc / "net"
    net.mkdir(parents=True, exist_ok=True)
    (net / filename).write_bytes(b"sl local_address rem_address st\n" + b"\n".join(rows))


def row(address, port="1F90", state="0A"):
    return f"0: {address}:{port} 00000000:0000 {state} 0 0".encode()


def test_read_ipv4_ipv6_listeners_and_skip_bad_rows(tmp_path):
    write_table(
        tmp_path,
        "tcp",
        row("0100007F"),
        row("00000000", "2CAA"),
        row("0100007F", state="01"),
        row("0100007F"),
        b"garbage",
        b"",
        b"0: missing colon 0A",
        row("XX00007F"),
        row("010000"),
        row("0100007F", "FFFFF"),
        row("0100007F", "ZZZZ"),
        row("0100007F", "-001"),
        row("0100007F", "+001"),
        row("0100007F", "1_F0"),
        b"0: \xff000007F:1F90 00000000:0000 0A",
    )
    write_table(
        tmp_path,
        "tcp6",
        row("00000000000000000000000001000000"),
        row("00000000000000000000000000000000", "2CAA"),
        row("0000000000000000FFFF00000100007F"),
        row("00000000000000000000000001000000", state="06"),
        row("00000000"),
        row("X" * 32),
    )
    assert netcheck.read_listeners(tmp_path, platform="linux") == frozenset(
        {
            (ipaddress.ip_address("127.0.0.1"), 8080),
            (ipaddress.ip_address("0.0.0.0"), 11434),
            (ipaddress.ip_address("::1"), 8080),
            (ipaddress.ip_address("::"), 11434),
            (ipaddress.ip_address("::ffff:127.0.0.1"), 8080),
        }
    )


@pytest.mark.parametrize(
    "filename, address, expected",
    [
        ("tcp", "0100007F", "127.0.0.1"),
        ("tcp6", "00000000000000000000000001000000", "::1"),
    ],
)
def test_one_missing_file_is_supported(tmp_path, filename, address, expected):
    write_table(tmp_path, filename, row(address))
    assert netcheck.read_listeners(tmp_path, platform="linux2") == frozenset(
        {
            (ipaddress.ip_address(expected), 8080),
        }
    )


def test_unreadable_files_and_empty_readable_file(tmp_path):
    assert netcheck.read_listeners(tmp_path, platform="linux") is None
    (tmp_path / "net/tcp").mkdir(parents=True)
    (tmp_path / "net/tcp6").mkdir()
    assert netcheck.read_listeners(tmp_path, platform="linux") is None
    (tmp_path / "net/tcp6").rmdir()
    (tmp_path / "net/tcp6").write_bytes(b"")
    assert netcheck.read_listeners(tmp_path, platform="linux") == frozenset()


@pytest.mark.parametrize("platform", ["darwin", "win32", "freebsd"])
def test_other_platforms_do_not_read_proc(tmp_path, monkeypatch, platform):
    def forbidden(*args):
        raise AssertionError("must not read procfs")

    monkeypatch.setattr(netcheck.Path, "read_bytes", forbidden)
    assert netcheck.read_listeners(tmp_path, platform=platform) is None


def test_default_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(netcheck.sys, "platform", "linux")
    write_table(tmp_path, "tcp")
    assert netcheck.read_listeners(tmp_path) == frozenset()


@pytest.mark.parametrize(
    "listener, host, expected",
    [
        ("127.0.0.1", "127.0.0.1", True),
        ("127.0.0.2", "127.0.0.1", False),
        ("0.0.0.0", "127.0.0.1", True),
        ("0.0.0.0", "::1", False),
        ("::1", "::1", True),
        ("::1", "127.0.0.1", False),
        ("::", "::1", True),
        ("::", "127.0.0.1", True),
        ("::ffff:127.0.0.1", "127.0.0.1", True),
        ("::ffff:127.0.0.2", "127.0.0.1", False),
        ("127.0.0.1", "::ffff:127.0.0.1", False),
    ],
)
def test_accepts_address_and_port(listener, host, expected):
    listeners = frozenset({(ipaddress.ip_address(listener), 8080)})
    assert netcheck.accepts(listeners, host, 8080) is expected
    assert not netcheck.accepts(listeners, host, 8081)
    assert not netcheck.accepts(frozenset(), host, 8080)
