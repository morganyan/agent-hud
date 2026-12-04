from dataclasses import FrozenInstanceError

import pytest

from agent_hud import config

VALID_FILE = """
[[slots]]
agent = "Qwen3.8"
label = "Qwen3.8"
pet = "bunny"
color = "#a78bfa"

[[slots]]
agent = "llama3.3"

[local]
enabled = true
agent = "Local.Test"
pause_units = [" x.service ", "x.service", "y@work.service", ""]
busy_interval = 3
idle_interval = 1.0
offline_interval = 2

[[local.targets]]
backend = "llama-server"
url = "http://localhost:9001/"

[[local.targets]]
backend = "ollama"
url = "http://[::1]:11434"

[[local.targets]]
backend = "auto"
url = "http://127.0.0.2"
"""


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(VALID_FILE, encoding="utf-8")
    return path


def test_missing_file_defaults(tmp_path):
    result = config.load_config(tmp_path / "missing.toml", environ={})
    assert result == config.Config(
        config.DEFAULT_SLOTS,
        config.ProbeSettings(True, "local", config.DEFAULT_TARGETS, 1.0, 2.0, 4.0, ()),
        None,
    )
    assert result.slots == (
        config.Slot("claude", "Claude", "cat", None),
        config.Slot("gemini", "Gemini", "fox", None),
        config.Slot("codex", "Codex", "hamster", None),
        config.Slot("local", "Local", "bunny", None),
    )
    assert config.DEFAULT_TARGETS == (
        config.Target("llama-server", "http://127.0.0.1:8080"),
        config.Target("ollama", "http://127.0.0.1:11434"),
    )


def test_empty_file_defaults(config_file):
    config_file.write_text("")
    result = config.load_config(config_file, {})
    assert result.slots == config.DEFAULT_SLOTS
    assert result.probe.enabled
    assert result.error is None


def test_full_file(config_file):
    result = config.load_config(config_file, {})
    assert result.error is None
    assert result.slots == (
        config.Slot("qwen3.8", "Qwen3.8", "bunny", "#A78BFA"),
        config.Slot("llama3.3", "llama3.3", "fallback", None),
    )
    assert result.probe == config.ProbeSettings(
        True,
        "local.test",
        (
            config.Target("llama-server", "http://127.0.0.1:9001"),
            config.Target("ollama", "http://[::1]:11434"),
            config.Target("auto", "http://127.0.0.2:80"),
        ),
        3.0,
        3.0,
        3.0,
        ("x.service", "y@work.service"),
    )
    for instance in (result, result.slots[0], result.probe, result.probe.targets[0]):
        assert not hasattr(instance, "__dict__")
        field = next(iter(instance.__dataclass_fields__))
        with pytest.raises(FrozenInstanceError):
            setattr(instance, field, None)


@pytest.mark.parametrize(
    "body",
    [
        "typo = true",
        "[local]\ntypo = true",
        '[[slots]]\nagent = "x"\ntypo = true',
        '[[local.targets]]\nbackend = "auto"\nurl = "http://localhost"\ntypo = true',
        'slots = "x"',
        "slots = []",
        "slots = [1]",
        "slots = [{}]",
        "slots = [{ agent = 42 }]",
        'slots = [{ agent = "CON.txt" }]',
        'slots = [{ agent = "a", label = 1 }]',
        'slots = [{ agent = "a", label = "" }]',
        'slots = [{ agent = "a", label = "' + "x" * 33 + '" }]',
        'slots = [{ agent = "a", label = "bad\\nlabel" }]',
        'slots = [{ agent = "a", label = "bad\\u200blabel" }]',
        'slots = [{ agent = "a", pet = 1 }]',
        'slots = [{ agent = "a", pet = "" }]',
        'slots = [{ agent = "a", pet = "Bunny" }]',
        'slots = [{ agent = "a", pet = "../x" }]',
        'slots = [{ agent = "a", color = 12 }]',
        'slots = [{ agent = "a", color = "red" }]',
        'slots = [{ agent = "a", color = "#12345g" }]',
        'slots = [{ agent = "a" }, { agent = "A" }]',
        "slots = [" + ",".join('{ agent = "a' + str(i) + '" }' for i in range(9)) + "]",
        "local = false",
        "[local]\nenabled = 1",
        '[local]\nenabled = "true"',
        "[local]\nagent = false",
        '[local]\nagent = "../bad"',
        '[local]\npause_units = "x.service"',
        "[local]\npause_units = [1]",
        '[local]\npause_units = ["--help"]',
        '[local]\npause_units = ["x/y"]',
        "[local]\ntargets = []",
        '[local]\ntargets = "x"',
        "[local]\ntargets = [1]",
        '[local]\ntargets = [{backend = "auto"}]',
        '[local]\ntargets = [{url = "http://localhost"}]',
        '[local]\ntargets = [{backend = false, url = "http://localhost"}]',
        '[local]\ntargets = [{backend = "other", url = "http://localhost"}]',
        '[local]\ntargets = [{backend = "auto", url = 42}]',
        '[local]\ntargets = [{backend = "auto", url = "http://192.0.2.1"}]',
        "[local]\ntargets = ["
        + ",".join('{backend = "auto", url = "http://localhost"}' for _ in range(5))
        + "]",
        "[[slots]",
    ],
)
def test_schema_and_syntax_errors_reject_whole_file(config_file, body):
    config_file.write_text(body, encoding="utf-8")
    result = config.load_config(config_file, {"AGENT_HUD_LOCAL_PAUSE_UNITS": "env.service"})
    assert result.slots == config.DEFAULT_SLOTS
    assert result.probe == config.ProbeSettings(
        False,
        "local",
        config.DEFAULT_TARGETS,
        1.0,
        2.0,
        4.0,
        ("env.service",),
    )
    assert str(config_file) in result.error
    assert len(result.error.splitlines()) == 1


@pytest.mark.parametrize("field", ["busy_interval", "idle_interval", "offline_interval"])
@pytest.mark.parametrize("value", ['"1.0"', "true", "nan", "inf", "-inf", "0.24", "-1"])
def test_invalid_file_intervals(config_file, field, value):
    config_file.write_text(f"[local]\n{field} = {value}\n")
    result = config.load_config(config_file, {})
    assert result.error
    assert not result.probe.enabled
    assert result.slots == config.DEFAULT_SLOTS


def test_late_schema_error_also_discards_valid_slots(config_file):
    config_file.write_text(VALID_FILE.replace("enabled = true", "enabled = 1"))
    result = config.load_config(config_file, {})
    assert result.slots == config.DEFAULT_SLOTS
    assert result.probe.pause_units == ()
    assert not result.probe.enabled


@pytest.mark.parametrize("kind", ["directory", "invalid-utf8"])
def test_unreadable_or_undecodable_file(tmp_path, kind):
    path = tmp_path / "config.toml"
    if kind == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"\xff")
    result = config.load_config(path, {})
    assert not result.probe.enabled
    assert result.slots == config.DEFAULT_SLOTS
    assert str(path) in result.error


def test_env_overrides(config_file):
    result = config.load_config(
        config_file,
        {
            "AGENT_HUD_LOCAL_PROBE": "0",
            "AGENT_HUD_LOCAL_AGENT": "QWEN3.8",
            "AGENT_HUD_LOCAL_URL": "http://[::1]:9002/",
            "AGENT_HUD_LOCAL_POLL_INTERVAL": "9",
            "AGENT_HUD_LOCAL_PAUSE_UNITS": "y@work.service, z.service,x.service,z.service",
        },
    )
    assert result.error is None
    assert result.slots[0].agent == "qwen3.8"
    assert result.probe == config.ProbeSettings(
        False,
        "qwen3.8",
        (config.Target("auto", "http://[::1]:9002"),),
        9.0,
        9.0,
        9.0,
        ("x.service", "y@work.service", "z.service"),
    )


@pytest.mark.parametrize("value", ["", " ", " , , ", "x.service, y@work.service"])
def test_pause_unit_env_never_removes_file_units(config_file, value):
    result = config.load_config(config_file, {"AGENT_HUD_LOCAL_PAUSE_UNITS": value})
    assert result.probe.pause_units == ("x.service", "y@work.service")
    assert result.error is None


@pytest.mark.parametrize(
    "variable, value",
    [
        ("URL", "https://localhost"),
        ("URL", "http://192.0.2.1"),
        ("AGENT", "nul.txt"),
        ("AGENT", " "),
        ("POLL_INTERVAL", "bad"),
        ("POLL_INTERVAL", "nan"),
        ("POLL_INTERVAL", "inf"),
        ("POLL_INTERVAL", "-inf"),
        ("PAUSE_UNITS", "--bad"),
        ("PAUSE_UNITS", "x/y"),
    ],
)
def test_invalid_env_disables_probe_but_keeps_slots(config_file, variable, value):
    result = config.load_config(config_file, {f"AGENT_HUD_LOCAL_{variable}": value})
    assert not result.probe.enabled
    assert result.slots[0] == config.Slot("qwen3.8", "Qwen3.8", "bunny", "#A78BFA")
    assert result.probe.pause_units == ("x.service", "y@work.service")
    assert f"AGENT_HUD_LOCAL_{variable}" in result.error
    assert len(result.error.splitlines()) == 1


def test_valid_pause_env_still_applies_after_other_env_error(config_file):
    result = config.load_config(
        config_file,
        {
            "AGENT_HUD_LOCAL_URL": "invalid",
            "AGENT_HUD_LOCAL_PAUSE_UNITS": "safe.service",
        },
    )
    assert not result.probe.enabled
    assert result.probe.pause_units == ("x.service", "y@work.service", "safe.service")


@pytest.mark.parametrize("value", ["-5", "0", "0.1", "0.25"])
def test_env_interval_clamped_to_minimum(config_file, value):
    result = config.load_config(config_file, {"AGENT_HUD_LOCAL_POLL_INTERVAL": value})
    assert result.error is None
    assert result.probe.busy_interval == 0.25
    assert result.probe.idle_interval == result.probe.offline_interval == 3.0


@pytest.mark.parametrize("value", ["0", "1", "", "false"])
def test_rejected_file_cannot_be_enabled_by_env(config_file, value):
    config_file.write_text("unknown = 1")
    result = config.load_config(config_file, {"AGENT_HUD_LOCAL_PROBE": value})
    assert not result.probe.enabled
    assert str(config_file) in result.error


@pytest.mark.parametrize("value", ["0", "1", "", "false"])
def test_disabled_file_cannot_be_enabled_by_env(config_file, value):
    config_file.write_text("[local]\nenabled = false")
    result = config.load_config(config_file, {"AGENT_HUD_LOCAL_PROBE": value})
    assert not result.probe.enabled
    assert result.error is None


@pytest.mark.parametrize("value, enabled", [("0", False), ("1", True), ("", True), (" 0", True)])
def test_only_exact_zero_disables(config_file, value, enabled):
    assert (
        config.load_config(config_file, {"AGENT_HUD_LOCAL_PROBE": value}).probe.enabled is enabled
    )


def test_empty_env_overrides_do_not_change_settings(config_file):
    result = config.load_config(
        config_file,
        {f"AGENT_HUD_LOCAL_{key}": "" for key in ("URL", "AGENT", "POLL_INTERVAL", "PAUSE_UNITS")},
    )
    assert result == config.load_config(config_file, {})


def test_config_path_environment_override(config_file, monkeypatch):
    assert config.load_config(environ={"AGENT_HUD_CONFIG": str(config_file)}).slots[0].agent == (
        "qwen3.8"
    )
    monkeypatch.setattr(config.os, "environ", {"AGENT_HUD_CONFIG": str(config_file)})
    assert config.load_config().slots[0].agent == "qwen3.8"


def test_explicit_path_takes_precedence_over_config_env(config_file, tmp_path):
    result = config.load_config(tmp_path / "missing", {"AGENT_HUD_CONFIG": str(config_file)})
    assert result.slots == config.DEFAULT_SLOTS
    assert result.error is None


def test_maximum_slot_and_target_counts(config_file):
    config_file.write_text(
        "slots = [" + ",".join('{ agent = "x' + str(i) + '" }' for i in range(8)) + "]\n"
        "[local]\nbusy_interval = 0.25\ntargets = ["
        + ",".join('{backend = "auto", url = "http://localhost"}' for _ in range(4))
        + "]"
    )
    result = config.load_config(config_file, {})
    assert result.error is None
    assert len(result.slots) == 8
    assert len(result.probe.targets) == 4
    assert result.probe.busy_interval == 0.25


def test_missing_file_named_by_environment_disables_the_probe(tmp_path):
    missing = tmp_path / "missing.toml"
    result = config.load_config(
        environ={"AGENT_HUD_CONFIG": str(missing), "AGENT_HUD_LOCAL_PAUSE_UNITS": "job.service"}
    )
    assert not result.probe.enabled
    assert result.probe.pause_units == ("job.service",)
    assert "missing file" in result.error
