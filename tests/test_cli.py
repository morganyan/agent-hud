import json
import os
import select
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_hud import cli, notifier, platform_compat, state


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUD_STATE_DIR", str(tmp_path / "agents"))
    monkeypatch.delenv("AGENT_HUD_NO_NOTIFY", raising=False)


def test_start_status_finish(capsys, monkeypatch):
    notifications = []
    monkeypatch.setattr(notifier, "notify_finished", lambda result: notifications.append(result))
    assert cli.main(["start", "Claude", "fake task", "--pid", str(os.getpid())]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "running"
    assert cli.main(["status", "claude"]) == 0
    assert json.loads(capsys.readouterr().out)["task"] == "fake task"
    assert cli.main(["finish", "claude", "--pid", str(os.getpid())]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "idle"
    assert len(notifications) == 1
    assert cli.main(["finish", "claude"]) == 1
    assert len(notifications) == 1


def test_error_and_default_parent(capsys, monkeypatch):
    monkeypatch.setattr(notifier, "notify_finished", lambda result: True)
    assert cli.main(["start", "gemini"]) == 0
    assert json.loads(capsys.readouterr().out)["pid"] == os.getppid()
    assert cli.main(["error", "gemini"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_no_pid_records_an_untracked_run(capsys):
    assert cli.main(["start", "claude", "fake task", "--no-pid"]) == 0
    assert json.loads(capsys.readouterr().out)["pid"] is None
    with pytest.raises(SystemExit):
        cli.main(["start", "claude", "--pid", "1", "--no-pid"])


def test_bad_input_and_missing_agent(capsys):
    assert cli.main(["start", "../bad"]) == 1
    assert capsys.readouterr().err.startswith("agent-hud: ")
    assert cli.main(["finish", "missing"]) == 1
    assert "no valid state" in capsys.readouterr().err
    assert cli.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out) == []


@pytest.mark.parametrize(
    ("agent", "status", "title"),
    [
        ("codex", "idle", "Codex finished (1m 5s)"),
        ("local", "idle", "Local finished (1m 5s)"),
        ("custom", "error", "custom failed (1m 5s)"),
    ],
)
def test_notifier_passes_literal_arguments(monkeypatch, agent, status, title):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(platform_compat.sys, "platform", "linux")
    monkeypatch.setattr(platform_compat.subprocess, "run", fake_run)
    value = {
        "agent": agent,
        "task": "$(fake-command)",
        "status": status,
        "started_at": 100,
        "updated_at": 165,
    }
    assert notifier.notify_finished(value)
    args, kwargs = calls[0]
    assert args == [
        "notify-send",
        "--app-name=agent-hud",
        "--",
        title,
        "$(fake-command)",
    ]
    assert "shell" not in kwargs


def test_notification_commands_per_platform(monkeypatch):
    monkeypatch.setattr(platform_compat.sys, "platform", "darwin")
    command = platform_compat.notification_command("-title", "$(fake) \"quoted\"")
    assert command[0] == "osascript"
    # Text travels as run-handler arguments, never inside the AppleScript source.
    assert command[-3:] == ["--", "-title", "$(fake) \"quoted\""]
    assert "fake" not in command[2]
    monkeypatch.setattr(platform_compat.sys, "platform", "win32")
    assert platform_compat.notification_command("t", "b") is None
    monkeypatch.setattr(
        platform_compat.subprocess, "run", lambda *a, **k: pytest.fail("no notifier on Windows")
    )
    assert not platform_compat.notify("t", "b", timeout=1)


@pytest.mark.parametrize(
    "failure", [FileNotFoundError(), subprocess.TimeoutExpired("notify-send", 5)]
)
def test_unavailable_notifications(monkeypatch, failure):
    def fake_run(*args, **kwargs):
        raise failure

    monkeypatch.setattr(platform_compat.sys, "platform", "linux")
    monkeypatch.setattr(platform_compat.subprocess, "run", fake_run)
    value = {"agent": "codex", "task": "fake", "status": "error", "started_at": 0, "updated_at": 1}
    assert not notifier.notify_finished(value)


def test_elapsed_format():
    assert notifier.format_elapsed(3661) == "1h 1m 1s"


@pytest.mark.parametrize(("code", "status"), [(0, "idle"), (23, "error")])
def test_run_records_child_and_preserves_exit_code(monkeypatch, capfd, code, status):
    state_file = state.state_directory() / "codex.json"
    # Check the on-disk running record from the wrapped command itself.
    script = (
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "path = Path(sys.argv[1])\n"
        "for _ in range(500):\n"
        "    if path.exists():\n"
        "        break\n"
        "    time.sleep(0.01)\n"
        "running = json.loads(path.read_text())\n"
        "assert running['pid'] == os.getpid() and running['status'] == 'running'\n"
        "print('child output')\n"
        "sys.exit(int(sys.argv[2]))\n"
    )
    notices = []
    monkeypatch.setattr(notifier, "notify_finished", notices.append)
    original_finish = state.finish

    def finish_after_poll(agent, **kwargs):
        assert state.read_agent(agent)["status"] == "error"
        return original_finish(agent, **kwargs)

    monkeypatch.setattr(state, "finish", finish_after_poll)
    command = [sys.executable, "-c", script, str(state_file), str(code)]
    task_option = ["--task", "fake review"] if code else []
    assert cli.main(["run", "--agent", "Codex", *task_option, "--", *command]) == code
    # Windows writes text-mode output with CRLF line ends.
    assert capfd.readouterr().out.replace("\r\n", "\n") == "child output\n"
    finished = state.read_agent("codex")
    assert finished["status"] == status
    assert finished["task"] == ("fake review" if code else " ".join(command))
    assert notices == [finished]


def test_run_can_skip_notifications(monkeypatch):
    monkeypatch.setenv("AGENT_HUD_NO_NOTIFY", "1")

    def unexpected_notification(*args, **kwargs):
        pytest.fail("notify-send was called")

    monkeypatch.setattr(platform_compat.subprocess, "run", unexpected_notification)
    assert cli.main(["run", "--agent", "claude", "--", sys.executable, "-c", "pass"]) == 0
    assert state.read_agent("claude")["status"] == "idle"


@pytest.mark.parametrize("separator", [[], ["--"]])
def test_run_requires_a_command(capsys, separator):
    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "--agent", "gemini", *separator])
    assert exc.value.code == 2
    assert "a command is required" in capsys.readouterr().err
    assert state.list_agents() == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals and process groups")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_run_forwards_signals_and_finalizes(monkeypatch, signum):
    monkeypatch.setenv("AGENT_HUD_NO_NOTIFY", "1")
    monkeypatch.setenv("PYTHONPATH", str(Path(cli.__file__).resolve().parents[1]))
    script = (
        "import signal, time; signal.signal(signal.SIGINT, signal.SIG_DFL); "
        "print('ready', flush=True); time.sleep(30)"
    )
    command = [
        sys.executable,
        "-m",
        "agent_hud.cli",
        "run",
        "--agent",
        "gemini",
        "--",
        sys.executable,
        "-c",
        script,
    ]
    # Use a dedicated test process group so it can also clean up a broken wrapper.
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    ) as wrapper:
        try:
            assert select.select([wrapper.stdout], [], [], 5)[0]
            assert wrapper.stdout.readline() == "ready\n"
            wrapper.send_signal(signum)
            _, stderr = wrapper.communicate(timeout=5)
            assert wrapper.returncode == 128 + signum, stderr
        finally:
            with suppress(ProcessLookupError):
                os.killpg(wrapper.pid, signal.SIGKILL)
    assert state.read_agent("gemini")["status"] == "error"


@pytest.mark.parametrize(
    ("command", "display", "platform", "expected"),
    [("ui", ":0", None, "xcb"), ("hud", ":0", "offscreen", "offscreen"), ("ui", None, None, None)],
)
def test_hud_platform(monkeypatch, command, display, platform, expected):
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setattr(cli.sys, "platform", "linux")
    for key, value in [("DISPLAY", display), ("QT_QPA_PLATFORM", platform)]:
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    def launch():
        assert os.environ.get("QT_QPA_PLATFORM") == expected
        return 0

    monkeypatch.setitem(sys.modules, "agent_hud.hud", SimpleNamespace(run=launch))
    assert cli.main([command]) == 0
