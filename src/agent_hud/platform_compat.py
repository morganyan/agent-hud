"""Process liveness, file locking and notifications for Linux, macOS and Windows."""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

WINDOWS_LOCK_TIMEOUT = 10.0


def pid_alive(pid: int) -> bool:
    """Treat inaccessible processes as alive; Linux zombies as dead."""
    if sys.platform == "win32":
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        if exc.errno == errno.EPERM:
            return True
        raise
    if not sys.platform.startswith("linux"):
        return True
    try:
        # comm can contain spaces and parentheses, so split after its final ')'.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return fields[0] not in {"Z", "X"}
    except (OSError, IndexError):
        # A process can exit between kill(0) and reading procfs.
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return True


def _windows_pid_alive(pid: int) -> bool:
    # Never os.kill(pid, 0) on Windows: signal 0 is CTRL_C_EVENT there.
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    query_limited_information, synchronize = 0x1000, 0x00100000
    access_denied, wait_timeout = 5, 0x102

    if pid > 0xFFFFFFFF:
        return False
    handle = kernel32.OpenProcess(query_limited_information | synchronize, False, pid)
    if not handle:
        # ERROR_INVALID_PARAMETER means no such process; access denied means it exists.
        return ctypes.get_last_error() == access_denied
    try:
        return kernel32.WaitForSingleObject(handle, 0) == wait_timeout
    finally:
        kernel32.CloseHandle(handle)


@contextmanager
def locked(handle: IO) -> Iterator[None]:
    """Hold an exclusive lock on an open lock file; other processes wait."""
    if sys.platform == "win32":
        import msvcrt

        deadline = time.monotonic() + WINDOWS_LOCK_TIMEOUT
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.01)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(handle, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)


def notification_command(title: str, body: str) -> list[str] | None:
    """Return the argument list for a desktop notification, or None where unsupported."""
    if sys.platform == "win32":
        return None
    if sys.platform == "darwin":
        script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
        return ["osascript", "-e", script, "--", title, body]
    return ["notify-send", "--app-name=agent-hud", "--", title, body]


def notify(title: str, body: str, *, timeout: float) -> bool:
    command = notification_command(title, body)
    if command is None:
        return False
    try:
        result = subprocess.run(
            command, check=False, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
