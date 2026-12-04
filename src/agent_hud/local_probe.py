"""Read-only activity detection for a loopback llama-server or Ollama."""

import json
import math
import os
import subprocess
import sys
import threading
import time
from contextlib import suppress
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import netcheck, notifier, state
from .config import ProbeSettings, Target, load_config
from .names import url_host_port
from .probe_parsers import ollama_loaded

HTTP_TIMEOUT = 0.35
MAX_BODY = 256 * 1024
PROC_ROOT = Path("/proc")
INFERENCE = "Inferring"
MODEL_LOADED = "Model loaded"
OFFLINE = (False, False, None)
IDLE = (True, False, None)
UNSUPPORTED = {404, 501}
METRICS = {b"llamacpp:requests_processing", b"llamacpp:requests_deferred"}
SYSTEMCTL_TIMEOUT = 1.0
# States in which a unit's processes may still be running.
# Only these states let the probe connect; anything else, or no state, pauses it.
UNIT_IDLE = {"inactive", "failed", "maintenance"}

Reading = tuple[bool, bool, str | None]
CpuSample = tuple[float, dict[int, tuple[int, int]]]


class _Paused(Exception):
    """A configured unit is running, so the probe must not connect."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _units_running(units: tuple[str, ...]) -> bool:
    """Return True if any user unit may be running or its state cannot be read."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", "--property=LoadState,ActiveState", "--", *units],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=SYSTEMCTL_TIMEOUT,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    blocks = [
        dict(line.partition("=")[::2] for line in block.splitlines())
        for block in result.stdout.strip().split("\n\n")
        if block.strip()
    ]
    # Fail closed: an unknown, unloaded or unreadable unit also pauses the probe.
    return len(blocks) != len(units) or any(
        block.get("LoadState") != "loaded"
        or block.get("ActiveState") not in UNIT_IDLE
        for block in blocks
    )


def _slots_busy(body: bytes) -> bool | None:
    try:
        slots = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(slots, list):
        return None
    for slot in slots:
        if isinstance(slot, dict):
            number = slot.get("state")
            if slot.get("is_processing") is True or (
                "is_processing" not in slot and type(number) is int and number > 0
            ):
                return True
    return False


def _metrics_busy(body: bytes) -> bool:
    total = 0.0
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith(b"#"):
            continue
        # A series selector may include spaces inside quoted label values.
        fields = line.rsplit(b"}", 1) if b"{" in line else [line]
        if len(fields) == 2:
            name, values = fields[0].split(b"{", 1)[0], fields[1].split()
        else:
            name, *values = fields[0].split()
        if name in METRICS and values:
            with suppress(ValueError):
                value = float(values[0])
                if math.isfinite(value):
                    total += value
    return total > 0


def _proc_ticks() -> dict[int, tuple[int, int]]:
    samples = {}
    with suppress(OSError):
        for directory in PROC_ROOT.iterdir():
            if not directory.name.isascii() or not directory.name.isdecimal():
                continue
            with suppress(OSError, ValueError, IndexError):
                if (directory / "comm").read_bytes().strip() != b"llama-server":
                    continue
                fields = (directory / "stat").read_bytes().rsplit(b")", 1)[1].split()
                if fields[0] not in {b"Z", b"X"}:
                    # Indices start at field 3: utime=14, stime=15, starttime=22.
                    samples[int(directory.name)] = (
                        int(fields[19]),
                        int(fields[11]) + int(fields[12]),
                    )
    return samples


class LocalLlmProbe:
    def __init__(self, settings: ProbeSettings | None = None) -> None:
        settings = load_config().probe if settings is None else settings
        self.settings = settings
        self.agent = settings.agent
        self.targets = settings.targets
        self.pause_units = settings.pause_units
        # Pausing needs systemd; elsewhere configured pause units keep the probe off.
        self.enabled = settings.enabled and (
            not self.pause_units or sys.platform.startswith("linux")
        )
        self.interval = settings.busy_interval
        self.idle_streak = 0
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())
        self._unsupported: dict[str, set[str]] = {}
        self._cpu_sample: CpuSample | None = None
        self._record: dict | None = None
        self._notify_on_finish = True
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def probe_active(self) -> bool:
        return self._record is not None

    def start(self) -> None:
        if not self.enabled or (self._thread is not None and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="agent-hud-local-probe", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 1.5) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self.poll_once()
                if self._stop.wait(min(self.interval, threading.TIMEOUT_MAX)):
                    break
        finally:
            with suppress(OSError):
                self._finish(notify=False)
            self._reset_targets()

    def _listening_targets(self) -> tuple[Target, ...]:
        """Targets with a listening socket; all of them when procfs cannot tell."""
        listeners = netcheck.read_listeners(PROC_ROOT)
        if listeners is None:
            return self.targets
        return tuple(
            target
            for target in self.targets
            if netcheck.accepts(listeners, *url_host_port(target.url))
        )

    def poll_once(self) -> Reading | None:
        """Read the servers once, then apply any state transition owned by the probe."""
        if not self.enabled or self._stop.is_set():
            return None
        settings = self.settings
        # No listener means no systemctl call and no connection at all.
        targets = self._listening_targets()
        try:
            reading, notify = self._detect(targets) if targets else (self._offline(), True)
        except _Paused:
            with suppress(OSError):
                self._finish(notify=False)
            self._reset_targets()
            self.interval = settings.offline_interval
            return None
        if not self._stop.is_set():
            with suppress(OSError):
                self._apply(*reading, notify=notify)
        reachable, busy, _ = reading
        if busy or self.probe_active:
            self.interval = settings.busy_interval
        else:
            self.interval = settings.idle_interval if reachable else settings.offline_interval
        return reading

    def _get(self, base_url: str, endpoint: str) -> tuple[int, bytes] | None:
        if self._stop.is_set():
            return None
        # Checked before every connection so a unit that starts mid-poll is never contacted.
        if self.pause_units and _units_running(self.pause_units):
            raise _Paused
        request = Request(base_url + endpoint, method="GET")
        try:
            try:
                response = self._opener.open(request, timeout=HTTP_TIMEOUT)
            except HTTPError as exc:
                response = exc
            with response:
                status = response.code
                wanted = 503 if endpoint == "/health" else 200
                return status, response.read(MAX_BODY) if status == wanted else b""
        except (OSError, HTTPException, ValueError):
            return None

    def _reset_targets(self) -> None:
        self._unsupported.clear()
        self._cpu_sample = None

    def _offline(self, target: Target | None = None) -> Reading:
        if target is None:
            self._reset_targets()
        else:
            self._unsupported.pop(target.url, None)
            if target.backend != "ollama":
                self._cpu_sample = None
        return OFFLINE

    def _detect(self, targets: tuple[Target, ...]) -> tuple[Reading, bool]:
        """Return the first busy reading and whether finishing it should notify."""
        first: Reading = OFFLINE
        for target in targets:
            if target.backend == "ollama":
                reading, notify = self._detect_ollama(target), False
            else:
                reading, notify = self._detect_llama(target)
            if reading[1]:
                return reading, notify
            if reading[0] and not first[0]:
                first = reading
        return first, True

    def _detect_llama(self, target: Target) -> tuple[Reading, bool]:
        unsupported = self._unsupported.setdefault(target.url, set())
        for endpoint, parse in (("/slots", _slots_busy), ("/metrics", _metrics_busy)):
            if endpoint in unsupported:
                continue
            response = self._get(target.url, endpoint)
            if response is None:
                return self._offline(target), True
            status, body = response
            if status in UNSUPPORTED:
                unsupported.add(endpoint)
            if status == 200 and (busy := parse(body)) is not None:
                return (True, busy, INFERENCE), True

        if "/health" not in unsupported:
            response = self._get(target.url, "/health")
            if response is None:
                return self._offline(target), True
            status, body = response
            if status in UNSUPPORTED and target.backend == "auto":
                # Not a llama-server: from now on ask the Ollama endpoint only.
                unsupported.add("/health")
            else:
                return self._llama_health(status, body), True
        return self._detect_ollama(target), False

    def _llama_health(self, status: int, body: bytes) -> Reading:
        if status == 503:
            message = body.lower()
            if b"loading" in message:
                return True, True, "Loading model"
            if b"no slot" in message or b"busy" in message:
                return True, True, INFERENCE
        if status == 200 and self._cpu_busy():
            return True, True, INFERENCE
        if status != 200:
            self._cpu_sample = None
        return IDLE

    def _detect_ollama(self, target: Target) -> Reading:
        # Ollama reports loaded models only, not requests in flight.
        unsupported = self._unsupported.setdefault(target.url, set())
        if "/api/ps" in unsupported:
            return IDLE
        response = self._get(target.url, "/api/ps")
        if response is None:
            return self._offline(target)
        status, body = response
        if status in UNSUPPORTED:
            unsupported.add("/api/ps")
        if status == 200 and (loaded := ollama_loaded(body)) is not None and loaded[0]:
            name = loaded[1]
            return True, True, f"{MODEL_LOADED}: {name}" if name else MODEL_LOADED
        return IDLE

    def _cpu_busy(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        try:
            tick_rate = os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError, AttributeError):
            return False
        now = time.monotonic()
        samples = _proc_ticks()
        previous = self._cpu_sample
        self._cpu_sample = (now, samples)
        if previous is None or tick_rate <= 0 or now <= previous[0]:
            return False
        old_time, old_samples = previous
        ticks = sum(
            max(0, total - old_samples[pid][1])
            for pid, (start, total) in samples.items()
            if pid in old_samples and old_samples[pid][0] == start
        )
        return ticks / (tick_rate * (now - old_time)) >= 0.05

    def _apply(self, reachable: bool, busy: bool, task: str | None, *, notify: bool = True) -> None:
        record = self._record
        if busy:
            self.idle_streak = 0
            label = task or INFERENCE
            if record is None:
                self._record = state.start(
                    self.agent, label, pid=os.getpid(), preserve_running=True
                )
                self._notify_on_finish = notify
            elif record["task"] != label:
                self._record = state.update_task(
                    self.agent, label, pid=record["pid"], started_at=record["started_at"]
                )
        elif record is not None:
            self.idle_streak += 1
            if self.idle_streak >= 2 or not reachable:
                self._finish(notify=self._notify_on_finish)

    def _finish(self, *, notify: bool) -> None:
        if self._record is None:
            return
        try:
            finished = state.finish(
                self.agent,
                pid=self._record["pid"],
                started_at=self._record["started_at"],
                allow_reconciled_error=False,
            )
        except ValueError:
            # A manual run or reset took ownership of this agent.
            pass
        else:
            if notify:
                # Bound notification delivery so the worker can still stop promptly.
                notifier.notify_finished(finished, timeout=0.4)
        self._record = None
        self.idle_streak = 0
