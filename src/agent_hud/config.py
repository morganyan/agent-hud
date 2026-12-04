"""Strict TOML configuration with fail-closed local probe settings."""

from __future__ import annotations

import math
import os
import re
import tomllib
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from . import names, paths


@dataclass(frozen=True, slots=True)
class Slot:
    agent: str
    label: str
    pet: str
    color: str | None


@dataclass(frozen=True, slots=True)
class Target:
    backend: str
    url: str


@dataclass(frozen=True, slots=True)
class ProbeSettings:
    enabled: bool
    agent: str
    targets: tuple[Target, ...]
    busy_interval: float
    idle_interval: float
    offline_interval: float
    pause_units: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Config:
    slots: tuple[Slot, ...]
    probe: ProbeSettings
    error: str | None


DEFAULT_SLOTS = (
    Slot("claude", "Claude", "cat", None),
    Slot("gemini", "Gemini", "fox", None),
    Slot("codex", "Codex", "hamster", None),
    Slot("local", "Local", "bunny", None),
)
DEFAULT_TARGETS = (
    Target("llama-server", "http://127.0.0.1:8080"),
    Target("ollama", "http://127.0.0.1:11434"),
)


def _defaults() -> ProbeSettings:
    return ProbeSettings(True, "local", DEFAULT_TARGETS, 1.0, 2.0, 4.0, ())


def _table(value: object, allowed: set[str], context: str) -> dict:
    if not isinstance(value, dict):
        raise TypeError(f"{context} must be a table")
    if unknown := value.keys() - allowed:
        raise ValueError(f"unknown {context} key: {min(unknown)}")
    return value


def _string(value: object, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{context} must be a string")
    return value


def _entries(value: object, maximum: int, context: str) -> list:
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{context} must contain 1..{maximum} entries")
    return value


def _slot(value: object) -> Slot:
    data = _table(value, {"agent", "label", "pet", "color"}, "slot")
    agent = names.agent_name(_string(data.get("agent"), "slot.agent"))
    label = _string(data.get("label", agent), "slot.label")
    if not 1 <= len(label) <= 32 or any(
        unicodedata.category(char).startswith("C") for char in label
    ):
        raise ValueError("slot.label must have 1..32 characters without controls")
    pet = _string(data.get("pet", "fallback"), "slot.pet")
    if not re.fullmatch(r"[a-z0-9_-]+", pet):
        raise ValueError("invalid slot.pet")
    color = None
    if "color" in data:
        color = _string(data["color"], "slot.color")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("slot.color must be #RRGGBB")
        color = color.upper()
    return Slot(agent, label, pet, color)


def _target(value: object) -> Target:
    data = _table(value, {"backend", "url"}, "target")
    backend = _string(data.get("backend"), "target.backend")
    if backend not in {"llama-server", "ollama", "auto"}:
        raise ValueError("invalid target.backend")
    return Target(backend, names.loopback_url(_string(data.get("url"), "target.url")))


def _interval(value: object, context: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{context} must be a number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{context} must be finite") from exc
    if not math.isfinite(number) or number < 0.25:
        raise ValueError(f"{context} must be finite and >= 0.25")
    return number


def _parse(data: dict) -> tuple[tuple[Slot, ...], ProbeSettings]:
    data = _table(data, {"slots", "local"}, "config")
    slots = DEFAULT_SLOTS
    if "slots" in data:
        slots = tuple(_slot(value) for value in _entries(data["slots"], 8, "slots"))
        if len({slot.agent for slot in slots}) != len(slots):
            raise ValueError("slot agents must be unique")
    local = _table(
        data.get("local", {}),
        {
            "enabled",
            "agent",
            "targets",
            "busy_interval",
            "idle_interval",
            "offline_interval",
            "pause_units",
        },
        "local",
    )
    enabled = local.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("local.enabled must be a boolean")
    agent = names.agent_name(_string(local.get("agent", "local"), "local.agent"))
    targets = DEFAULT_TARGETS
    if "targets" in local:
        targets = tuple(_target(value) for value in _entries(local["targets"], 4, "targets"))
    units = local.get("pause_units", [])
    if not isinstance(units, list) or any(not isinstance(unit, str) for unit in units):
        raise ValueError("local.pause_units must be an array of strings")
    pause_units = names.unit_names(units)
    busy = _interval(local.get("busy_interval", 1.0), "local.busy_interval")
    idle = max(busy, _interval(local.get("idle_interval", 2.0), "local.idle_interval"))
    offline = max(idle, _interval(local.get("offline_interval", 4.0), "local.offline_interval"))
    return slots, ProbeSettings(enabled, agent, targets, busy, idle, offline, pause_units)


def load_config(path: Path | None = None, environ: Mapping[str, str] | None = None) -> Config:
    environ = os.environ if environ is None else environ
    named_by_environment = path is None and bool(environ.get("AGENT_HUD_CONFIG"))
    path = paths.config_path(environ=environ) if path is None else path
    slots, probe = DEFAULT_SLOTS, _defaults()
    errors = []
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
        slots, probe = _parse(data)
    except FileNotFoundError:
        if named_by_environment:
            # A file named on purpose may hold pause units: missing means fail closed.
            probe = replace(_defaults(), enabled=False)
            errors.append(f"{path}: AGENT_HUD_CONFIG names a missing file")
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        probe = replace(_defaults(), enabled=False)
        errors.append(f"{path}: {' '.join(str(exc).split())[:160]}")

    if environ.get("AGENT_HUD_LOCAL_PROBE") == "0":
        probe = replace(probe, enabled=False)
    # Validate overrides separately so environment pause units still apply on any error.
    for key in ("URL", "AGENT", "POLL_INTERVAL", "PAUSE_UNITS"):
        variable = f"AGENT_HUD_LOCAL_{key}"
        value = environ.get(variable, "")
        if not value:
            continue
        try:
            if key == "URL":
                probe = replace(probe, targets=(Target("auto", names.loopback_url(value)),))
            elif key == "AGENT":
                probe = replace(probe, agent=names.agent_name(value))
            elif key == "POLL_INTERVAL":
                interval = float(value)
                if not math.isfinite(interval):
                    raise ValueError("interval must be finite")
                busy = max(0.25, interval)
                idle = max(probe.idle_interval, busy)
                probe = replace(
                    probe,
                    busy_interval=busy,
                    idle_interval=idle,
                    offline_interval=max(probe.offline_interval, idle),
                )
            else:
                probe = replace(
                    probe,
                    pause_units=names.unit_names((*probe.pause_units, *value.split(","))),
                )
        except ValueError as exc:
            probe = replace(probe, enabled=False)
            errors.append(f"{variable}: {' '.join(str(exc).split())[:160]}")
    return Config(slots, probe, "; ".join(errors) if errors else None)
