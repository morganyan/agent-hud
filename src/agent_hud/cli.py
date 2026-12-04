"""Command-line state hooks; Qt is imported only for the HUD command."""

import argparse
import json
import os
import signal
import subprocess
import sys

from . import notifier, state


def _launch_hud() -> int:
    if (
        sys.platform.startswith("linux")
        and "QT_QPA_PLATFORM" not in os.environ
        and "DISPLAY" in os.environ
    ):
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    try:
        from .hud import run
    except ImportError as exc:
        print(f"agent-hud: PyQt6 is required for the HUD: {exc}", file=sys.stderr)
        return 1
    return run()


def _forward_signal(child: subprocess.Popen, signum: int, *, before_start: bool = False) -> None:
    if sys.platform != "win32":
        child.send_signal(signum)
    elif before_start or signum != signal.SIGINT:
        # Ctrl+C already reaches every process on the console; SIGTERM has no Windows peer.
        child.terminate()


def _run_command(agent: str, task: str | None, command: list[str]) -> int:
    name = state.sanitize_agent(agent)
    task = " ".join(command) if task is None else task
    child = None
    received_signal = None

    def forward(signum, _frame):
        nonlocal received_signal
        if child is None or child.returncode is None:
            received_signal = signum
            if child is not None:
                _forward_signal(child, signum)

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {signum: signal.getsignal(signum) for signum in signals}
    try:
        for signum in signals:
            signal.signal(signum, forward)
        # Keep the child in the foreground terminal group with inherited streams.
        child = subprocess.Popen(command)
        running = None
        try:
            if received_signal is not None:
                # On Windows the child missed a Ctrl+C that arrived before it started.
                _forward_signal(child, received_signal, before_start=True)
            running = state.start(name, task, pid=child.pid)
            code = child.wait()
        finally:
            if child.returncode is None:
                # Reap the child even if state setup or waiting fails.
                child.kill()
                child.wait()
            if running is not None:
                try:
                    result = state.finish(
                        name,
                        error=child.returncode != 0 or received_signal is not None,
                        pid=child.pid,
                        started_at=running["started_at"],
                    )
                    notifier.notify_finished(result)
                except (ValueError, OSError) as exc:
                    print(f"agent-hud: could not finalize {name}: {exc}", file=sys.stderr)
        return code if code >= 0 else 128 - code
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Desktop status HUD for AI agents")
    commands = parser.add_subparsers(dest="command", required=True)
    begin = commands.add_parser("start", help="mark an agent running")
    begin.add_argument("agent")
    begin.add_argument("task", nargs="?", default="")
    tracking = begin.add_mutually_exclusive_group()
    tracking.add_argument("--pid", type=int, default=None, help="tracked PID (default: parent)")
    tracking.add_argument(
        "--no-pid", action="store_true", help="do not track a process; only finish clears it"
    )
    for name in ("finish", "error"):
        end = commands.add_parser(name, help="mark an agent idle or failed and notify")
        end.add_argument("agent")
        end.add_argument("--pid", type=int, help="only finish a matching process")
    status = commands.add_parser("status", help="print JSON state")
    status.add_argument("agent", nargs="?")
    commands.add_parser("hud", aliases=["ui"], help="show the floating desktop capsule")
    wrapper = commands.add_parser("run", help="track an agent command until it exits")
    wrapper.add_argument("--agent", required=True)
    wrapper.add_argument("--task")
    wrapper.add_argument("child_command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.command in {"hud", "ui"}:
            return _launch_hud()
        if args.command == "run":
            command = args.child_command
            if command[:1] == ["--"]:
                command = command[1:]
            if not command:
                wrapper.error("a command is required")
            return _run_command(args.agent, args.task, command)
        if args.command == "start":
            pid = os.getppid() if args.pid is None else args.pid
            result = state.start(args.agent, args.task, pid, track_pid=not args.no_pid)
        elif args.command in {"finish", "error"}:
            result = state.finish(args.agent, error=args.command == "error", pid=args.pid)
            notifier.notify_finished(result)
        else:
            result = state.read_agent(args.agent) if args.agent else state.list_agents()
        print(json.dumps(result))
        return 0
    except (ValueError, OSError) as exc:
        print(f"agent-hud: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
