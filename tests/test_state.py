import json
import multiprocessing
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_hud import paths, state


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUD_STATE_DIR", str(tmp_path / "agents"))


def test_start_finish_schema(monkeypatch):
    monkeypatch.setattr(state.time, "time", lambda: 100.0)
    running = state.start("Gemini", "reviewing code", os.getpid())
    assert running == {
        "agent": "gemini",
        "status": "running",
        "task": "reviewing code",
        "pid": os.getpid(),
        "started_at": 100.0,
        "updated_at": 100.0,
    }
    monkeypatch.setattr(state.time, "time", lambda: 165.0)
    finished = state.finish("gemini")
    assert finished["status"] == "idle"
    assert finished["started_at"] == 100.0
    assert state.elapsed(finished) == 65.0
    assert json.loads((state.state_directory() / "gemini.json").read_text()) == finished


@pytest.mark.parametrize(
    "name", ["", "../codex", "a/b", "..", ".hidden", "a.", "a b", "á", "x\n", "con", "NUL.x"]
)
def test_unsafe_names(name):
    with pytest.raises(ValueError):
        state.start(name)


def test_agents_are_independent():
    state.start("claude", "one")
    state.start("codex", "two")
    state.finish("claude", error=True)
    assert [item["status"] for item in state.list_agents()] == ["error", "running"]


def test_dotted_agent_has_a_safe_state_file():
    running = state.start("QWEN3.8", "fake local task")
    assert running["agent"] == "qwen3.8"
    assert (state.state_directory() / "qwen3.8.json").is_file()
    assert state.list_agents() == [running]
    assert state.finish("qwen3.8")["status"] == "idle"


def test_dead_process_becomes_error(monkeypatch):
    state.start("codex")
    monkeypatch.setattr(state, "pid_alive", lambda pid: False)
    assert state.read_agent("codex")["status"] == "error"
    assert json.loads((state.state_directory() / "codex.json").read_text())["status"] == "error"


def test_untracked_run_is_never_healed_and_ignores_pid_guards(monkeypatch):
    running = state.start("codex", "fake task", 12345, track_pid=False)
    assert running["pid"] is None
    monkeypatch.setattr(state, "pid_alive", lambda pid: pytest.fail("no PID to check"))
    assert state.read_agent("codex")["status"] == "running"
    assert state.start("codex", "other", preserve_running=True) is None
    with pytest.raises(ValueError, match="different process"):
        state.finish("codex", pid=12345)
    assert state.finish("codex")["status"] == "idle"


def test_real_process_liveness():
    assert state.pid_alive(os.getpid())
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=10)
    assert not state.pid_alive(child.pid)


@pytest.mark.parametrize(
    "contents", ["{", "[]", "null", '{"agent":"codex"}', '{"agent":"codex","status":[]}']
)
def test_corrupt_state_is_ignored(contents):
    (state.state_directory() / "codex.json").write_text(contents)
    assert state.read_agent("codex") is None
    assert state.list_agents() == []


def test_pid_guard_and_duplicate_finish():
    state.start("codex", pid=os.getpid())
    with pytest.raises(ValueError, match="different process"):
        state.finish("codex", pid=os.getpid() + 1)
    assert state.read_agent("codex")["status"] == "running"
    state.finish("codex", pid=os.getpid())
    with pytest.raises(ValueError, match="not running"):
        state.finish("codex")


def test_supervisor_cannot_finish_a_newer_run_with_the_same_pid(monkeypatch):
    monkeypatch.setattr(state.time, "time", lambda: 10.0)
    old = state.start("codex", "old run")
    monkeypatch.setattr(state.time, "time", lambda: 20.0)
    new = state.start("codex", "new run")

    with pytest.raises(ValueError, match="different run"):
        state.finish("codex", pid=old["pid"], started_at=old["started_at"])
    assert state.read_agent("codex") == new


def test_failed_replace_preserves_previous_state(monkeypatch):
    original = state.start("codex", "original")

    def fail(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(state.os, "replace", fail)
    with pytest.raises(OSError, match="simulated"):
        state.start("codex", "replacement")
    assert state.read_agent("codex") == original
    assert not list(state.state_directory().glob(".state-*"))


def _writer(directory, count):
    os.environ["AGENT_HUD_STATE_DIR"] = directory
    for index in range(count):
        state.start("codex", str(index), os.getppid())


def test_concurrent_writers_publish_complete_json():
    directory = state.state_directory()
    state.start("codex")
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_writer, args=(str(directory), 40)) for _ in range(3)]
    try:
        for worker in workers:
            worker.start()
        while any(worker.is_alive() for worker in workers):
            if sys.platform == "win32":
                # An open file blocks replacing it on Windows, so read under the lock.
                data = state.read_agent("codex")
            else:
                data = json.loads((directory / "codex.json").read_text())
            assert data["agent"] == "codex"
            assert data["status"] == "running"
        for worker in workers:
            worker.join(timeout=10)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join()


@pytest.mark.parametrize("pid", [0, -1, True, "123"])
def test_invalid_pid(pid):
    with pytest.raises(ValueError):
        state.start("codex", pid=pid)


def test_invalid_task_type():
    with pytest.raises(TypeError, match="task must be a string"):
        state.start("codex", task=123)


def test_reset_all_preserves_task_details(monkeypatch):
    monkeypatch.setattr(state.time, "time", lambda: 10.0)
    state.start("claude", "fake running task")
    state.start("codex", "fake failed task")
    failed = state.finish("codex", error=True)
    (state.state_directory() / "broken.json").write_text("{")
    monkeypatch.setattr(state.time, "time", lambda: 20.0)
    state.reset_all()
    claude, codex = state.list_agents()
    assert claude["status"] == codex["status"] == "idle"
    assert claude["task"] == "fake running task"
    assert state.elapsed(claude) == 10.0
    assert codex == {**failed, "status": "idle"}
    assert (state.state_directory() / "broken.json").read_text() == "{"


def test_default_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENT_HUD_STATE_DIR")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert state.state_directory() == paths.cache_dir() / "agents"
    assert state.state_directory().is_relative_to(tmp_path)


def test_record_without_pid_key_is_ignored():
    path = state.state_directory() / "codex.json"
    path.write_text(
        '{"agent":"codex","status":"running","task":"t","started_at":1,"updated_at":1}'
    )
    assert state.read_agent("codex") is None
    assert state.list_agents() == []
