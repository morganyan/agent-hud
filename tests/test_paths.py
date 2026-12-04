import pytest

from agent_hud import paths


@pytest.mark.parametrize(
    "platform, config, cache",
    [
        ("linux", ".config/agent-hud", ".cache/agent-hud"),
        ("freebsd14", ".config/agent-hud", ".cache/agent-hud"),
        ("darwin", "Library/Application Support/agent-hud", "Library/Caches/agent-hud"),
        ("win32", "AppData/Roaming/agent-hud", "AppData/Local/agent-hud"),
    ],
)
def test_platform_defaults(tmp_path, platform, config, cache):
    home = tmp_path / "fake-home"
    kwargs = {"platform": platform, "environ": {}, "home": home}
    assert paths.config_dir(**kwargs) == home / config
    assert paths.cache_dir(**kwargs) == home / cache
    assert paths.config_path(**kwargs) == home / config / "config.toml"
    assert paths.state_dir(**kwargs) == home / cache / "agents"
    assert paths.ui_prefs_path(**kwargs) == home / cache / "ui_prefs.json"
    assert paths.user_pets_dir(**kwargs) == home / config / "pets"
    assert not home.exists()


@pytest.mark.parametrize("value", ["", "relative/path"])
def test_xdg_requires_absolute_paths(tmp_path, value):
    kwargs = {
        "platform": "linux",
        "environ": {
            "XDG_CONFIG_HOME": value,
            "XDG_CACHE_HOME": value,
        },
        "home": tmp_path,
    }
    assert paths.config_dir(**kwargs) == tmp_path / ".config/agent-hud"
    assert paths.cache_dir(**kwargs) == tmp_path / ".cache/agent-hud"


def test_absolute_xdg_paths_and_windows_environment(tmp_path):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "XDG_CACHE_HOME": str(tmp_path / "xdg-cache"),
        "APPDATA": str(tmp_path / "roaming"),
        "LOCALAPPDATA": str(tmp_path / "local"),
    }
    kwargs = {"environ": env, "home": tmp_path / "home"}
    assert paths.config_dir(platform="linux", **kwargs) == tmp_path / "xdg-config/agent-hud"
    assert paths.cache_dir(platform="linux", **kwargs) == tmp_path / "xdg-cache/agent-hud"
    assert paths.config_dir(platform="win32", **kwargs) == tmp_path / "roaming/agent-hud"
    assert paths.cache_dir(platform="win32", **kwargs) == tmp_path / "local/agent-hud"
    assert paths.config_dir(platform="darwin", **kwargs) == (
        tmp_path / "home/Library/Application Support/agent-hud"
    )
    assert (
        paths.cache_dir(platform="darwin", **kwargs) == tmp_path / "home/Library/Caches/agent-hud"
    )


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_explicit_overrides_expand_injected_home(tmp_path, platform):
    kwargs = {
        "platform": platform,
        "home": tmp_path,
        "environ": {
            "AGENT_HUD_CONFIG": "~/settings.toml",
            "AGENT_HUD_STATE_DIR": "~/runtime/agents",
            "AGENT_HUD_ASSETS_DIR": "~/art",
        },
    }
    assert paths.config_path(**kwargs) == tmp_path / "settings.toml"
    assert paths.state_dir(**kwargs) == tmp_path / "runtime/agents"
    assert paths.ui_prefs_path(**kwargs) == tmp_path / "runtime/ui_prefs.json"
    assert paths.user_pets_dir(**kwargs) == tmp_path / "art"


def test_relative_state_override_preserves_ui_prefs_contract(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    kwargs = {"environ": {"AGENT_HUD_STATE_DIR": "relative/agents"}, "home": tmp_path}
    assert paths.state_dir(**kwargs) == paths.Path("relative/agents")
    assert paths.ui_prefs_path(**kwargs) == tmp_path / "relative/ui_prefs.json"


def test_empty_overrides_fall_back(tmp_path):
    kwargs = {
        "platform": "linux",
        "home": tmp_path,
        "environ": {
            "AGENT_HUD_CONFIG": "",
            "AGENT_HUD_STATE_DIR": "",
            "AGENT_HUD_ASSETS_DIR": "",
        },
    }
    assert paths.config_path(**kwargs) == tmp_path / ".config/agent-hud/config.toml"
    assert paths.state_dir(**kwargs) == tmp_path / ".cache/agent-hud/agents"
    assert paths.ui_prefs_path(**kwargs) == tmp_path / ".cache/agent-hud/ui_prefs.json"
    assert paths.user_pets_dir(**kwargs) == tmp_path / ".config/agent-hud/pets"


def test_default_arguments_use_current_platform_environment_and_fake_home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setattr(paths.os, "environ", {})
    monkeypatch.setattr(paths.Path, "home", classmethod(lambda cls: tmp_path))
    assert paths.config_dir() == tmp_path / "AppData/Roaming/agent-hud"
    assert paths.cache_dir() == tmp_path / "AppData/Local/agent-hud"
    monkeypatch.setitem(paths.os.environ, "AGENT_HUD_CONFIG", "~/alternate.toml")
    # "~" expands from HOME on POSIX and from USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert paths.config_path() == tmp_path / "alternate.toml"
