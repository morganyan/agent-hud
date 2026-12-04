"""Platform-specific paths without creating directories."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path


def _expanduser(value: str, home: Path | None) -> Path:
    # Respect an injected home for the current user's tilde as well as defaults.
    if home is not None:
        if value == "~":
            return home
        if value.startswith("~/"):
            return home / value[2:]
    return Path(value).expanduser()


def config_dir(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    if platform == "darwin":
        return home / "Library" / "Application Support" / "agent-hud"
    if platform == "win32":
        return Path(environ.get("APPDATA") or home / "AppData" / "Roaming") / "agent-hud"
    xdg = environ.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".config"
    return base / "agent-hud"


def cache_dir(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    if platform == "darwin":
        return home / "Library" / "Caches" / "agent-hud"
    if platform == "win32":
        return Path(environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "agent-hud"
    xdg = environ.get("XDG_CACHE_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".cache"
    return base / "agent-hud"


def config_path(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    environ = os.environ if environ is None else environ
    if value := environ.get("AGENT_HUD_CONFIG"):
        return _expanduser(value, home)
    return config_dir(platform=platform, environ=environ, home=home) / "config.toml"


def state_dir(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    environ = os.environ if environ is None else environ
    if value := environ.get("AGENT_HUD_STATE_DIR"):
        return _expanduser(value, home)
    return cache_dir(platform=platform, environ=environ, home=home) / "agents"


def ui_prefs_path(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    environ = os.environ if environ is None else environ
    if value := environ.get("AGENT_HUD_STATE_DIR"):
        return _expanduser(value, home).absolute().parent / "ui_prefs.json"
    return cache_dir(platform=platform, environ=environ, home=home) / "ui_prefs.json"


def user_pets_dir(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    environ = os.environ if environ is None else environ
    if value := environ.get("AGENT_HUD_ASSETS_DIR"):
        return _expanduser(value, home)
    return config_dir(platform=platform, environ=environ, home=home) / "pets"
