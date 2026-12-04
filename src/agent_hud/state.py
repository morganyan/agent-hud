"""Atomic, serialized per-agent state storage."""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import paths
from .names import agent_name
from .platform_compat import locked, pid_alive

STATUSES = frozenset({"running", "idle", "error"})


def sanitize_agent(agent: str) -> str:
    """Normalize case and reject unsafe names rather than causing name collisions."""
    return agent_name(agent)


def state_directory() -> Path:
    directory = paths.state_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


@contextmanager
def _locked(name: str) -> Iterator[Path]:
    directory = state_directory()
    # Keep the lock inode stable across replacements of the JSON file.
    with (directory / f".{name}.lock").open("a") as lock, locked(lock):
        yield directory / f"{name}.json"


def _read(path: Path, name: str) -> dict | None:
    try:
        value = json.loads(path.read_text())
    except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    status = value.get("status")
    if value.get("agent") != name or not isinstance(status, str) or status not in STATUSES:
        return None
    if not isinstance(value.get("task"), str):
        return None
    if "pid" not in value:
        return None
    pid = value["pid"]
    # None marks a run started with --no-pid, which is never healed by liveness checks.
    if pid is not None and (type(pid) is not int or pid <= 0):
        return None
    for field in ("started_at", "updated_at"):
        stamp = value.get(field)
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
            return None
    return value


def _write(path: Path, state: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, prefix=".state-", delete=False
        ) as out:
            temporary = Path(out.name)
            json.dump(state, out, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _alive(record: dict) -> bool:
    return record["pid"] is None or pid_alive(record["pid"])


def start(
    agent: str,
    task: str = "",
    pid: int | None = None,
    *,
    preserve_running: bool = False,
    track_pid: bool = True,
) -> dict | None:
    name = sanitize_agent(agent)
    if not track_pid:
        pid = None
    elif pid is None:
        pid = os.getpid()
    if pid is not None and (type(pid) is not int or pid <= 0):
        raise ValueError("pid must be a positive integer")
    if not isinstance(task, str):
        raise TypeError("task must be a string")
    with _locked(name) as path:
        if preserve_running:
            current = _read(path, name)
            if current and current["status"] == "running" and _alive(current):
                return None
        now = time.time()
        state = {
            "agent": name,
            "status": "running",
            "task": task,
            "pid": pid,
            "started_at": now,
            "updated_at": now,
        }
        _write(path, state)
        return state


def finish(
    agent: str,
    *,
    error: bool = False,
    pid: int | None = None,
    started_at: float | None = None,
    allow_reconciled_error: bool = True,
) -> dict:
    """Finish a task; its supervisor can replace an error from dead-PID polling."""
    name = sanitize_agent(agent)
    with _locked(name) as path:
        state = _read(path, name)
        if state is None:
            raise ValueError(f"no valid state for {name}")
        if pid is not None and state["pid"] != pid:
            raise ValueError(f"{name} belongs to a different process")
        if started_at is not None and state["started_at"] != started_at:
            raise ValueError(f"{name} belongs to a different run")
        supervised_error = (
            allow_reconciled_error
            and pid is not None
            and started_at is not None
            and state["status"] == "error"
        )
        if state["status"] != "running" and not supervised_error:
            raise ValueError(f"{name} is not running")
        state.update(status="error" if error else "idle", updated_at=time.time())
        _write(path, state)
        return state


def update_task(agent: str, task: str, *, pid: int, started_at: float) -> dict | None:
    """Change the label only while the matching task is still running."""
    name = sanitize_agent(agent)
    with _locked(name) as path:
        state = _read(path, name)
        if (
            state is None
            or state["status"] != "running"
            or state["pid"] != pid
            or state["started_at"] != started_at
        ):
            return None
        if state["task"] != task:
            state.update(task=task, updated_at=time.time())
            _write(path, state)
        return state


def read_agent(agent: str) -> dict | None:
    """Reconcile dead running processes under the same lock used by writers."""
    name = sanitize_agent(agent)
    with _locked(name) as path:
        state = _read(path, name)
        if state and state["status"] == "running" and not _alive(state):
            state.update(status="error", updated_at=time.time())
            _write(path, state)
        return state


def _stored_names() -> Iterator[str]:
    for path in sorted(state_directory().glob("*.json")):
        try:
            name = sanitize_agent(path.stem)
        except ValueError:
            continue
        if name == path.stem:
            yield name


def list_agents() -> list[dict]:
    states = []
    for name in _stored_names():
        state = read_agent(name)
        if state is not None:
            states.append(state)
    return states


def reset_all() -> None:
    """Set all stored agents idle and preserve details of their last task."""
    for name in _stored_names():
        with _locked(name) as path:
            state = _read(path, name)
            if state is None or state["status"] == "idle":
                continue
            if state["status"] == "running":
                state["updated_at"] = time.time()
            state["status"] = "idle"
            _write(path, state)


def elapsed(state: dict) -> float:
    end = time.time() if state["status"] == "running" else state["updated_at"]
    return max(0.0, end - state["started_at"])
