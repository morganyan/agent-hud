import pytest

from agent_hud.names import (
    UNIT_NAME,
    WINDOWS_RESERVED,
    agent_name,
    loopback_url,
    unit_names,
    url_host_port,
)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("Qwen3.8", "qwen3.8"),
        ("llama3.3", "llama3.3"),
        ("local", "local"),
        ("A_B-c.9", "a_b-c.9"),
        ("a" * 64, "a" * 64),
        ("com10", "com10"),
    ],
)
def test_agent_name(value, expected):
    assert agent_name(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "a" * 65,
        ".agent",
        "-agent",
        "_agent",
        "two..dots",
        "agent.",
        "../x",
        "a/b",
        "a\\b",
        " a",
        "a ",
        "a\n",
        "é",
        "a@b",
        "a\x00b",
        *WINDOWS_RESERVED,
        *(f"{name.upper()}.txt" for name in WINDOWS_RESERVED),
    ],
)
def test_invalid_agent_names(value):
    with pytest.raises(ValueError):
        agent_name(value)


def test_windows_reserved_set():
    assert WINDOWS_RESERVED == frozenset(
        ["con", "prn", "aux", "nul"]
        + [f"com{i}" for i in range(1, 10)]
        + [f"lpt{i}" for i in range(1, 10)]
    )


@pytest.mark.parametrize(
    "value, expected, host, port",
    [
        ("http://localhost", "http://127.0.0.1:80", "127.0.0.1", 80),
        ("http://LOCALHOST/", "http://127.0.0.1:80", "127.0.0.1", 80),
        ("http://127.0.0.1:8080/", "http://127.0.0.1:8080", "127.0.0.1", 8080),
        ("http://127.9.8.7:0", "http://127.9.8.7:0", "127.9.8.7", 0),
        ("http://[::1]:11434", "http://[::1]:11434", "::1", 11434),
        ("http://[0:0:0:0:0:0:0:1]/", "http://[::1]:80", "::1", 80),
    ],
)
def test_loopback_url(value, expected, host, port):
    assert loopback_url(value) == expected
    assert url_host_port(expected) == (host, port)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "localhost",
        "https://127.0.0.1",
        "ftp://127.0.0.1",
        "http:///",
        "http://user@127.0.0.1",
        "http://:secret@127.0.0.1",
        "http://127.0.0.1/path",
        "http://127.0.0.1/?x=1",
        "http://127.0.0.1/#x",
        "http://192.0.2.1",
        "http://0.0.0.0",
        "http://[::]",
        "http://example.test",
        "http://localhost.localdomain",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:-1",
        "http://127.0.0.1:bad",
        "http://[::1",
        "http://::1",
    ],
)
def test_invalid_loopback_url(value):
    with pytest.raises(ValueError):
        loopback_url(value)


def test_unit_names_strip_deduplicate_and_accept_iterables():
    assert unit_names(iter([" a.service ", "", "  ", "b@x:y_1-2.socket", "a.service"])) == (
        "a.service",
        "b@x:y_1-2.socket",
    )
    assert UNIT_NAME.fullmatch(r"x\x2d.service")
    assert unit_names([]) == ()


@pytest.mark.parametrize("value", ["-x.service", "--help", "a/b", "a b", "a\nb", "$x", "é"])
def test_invalid_unit_names(value):
    with pytest.raises(ValueError):
        unit_names(["good.service", value])
