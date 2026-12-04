import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from agent_hud import local_probe, notifier, state
from agent_hud.config import ProbeSettings, Target
from agent_hud.local_probe import LocalLlmProbe

AGENT = "local"
linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="pause units need systemd"
)


@pytest.fixture(autouse=True)
def isolate_probe(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUD_STATE_DIR", str(tmp_path / "agents"))
    monkeypatch.setenv("AGENT_HUD_NO_NOTIFY", "1")
    for key in ("PROBE", "URL", "AGENT", "POLL_INTERVAL", "PAUSE_UNITS"):
        monkeypatch.delenv(f"AGENT_HUD_LOCAL_{key}", raising=False)
    monkeypatch.setattr(local_probe, "PROC_ROOT", tmp_path / "proc")


@contextmanager
def mock_server():
    routes = {}
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            response = routes.get(self.path, (404, b""))
            if callable(response):
                response = response()
            if response is None:
                # Close without responding to simulate losing the connection.
                return
            code, body, *headers = response
            self.send_response(code)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body)

        def log_message(self, _format, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", routes, seen
        finally:
            server.shutdown()
            worker.join(timeout=1)


def test_offline_never_writes_or_replaces_manual_state(monkeypatch, capsys):
    with mock_server() as (url, _, _):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
    probe = LocalLlmProbe()

    assert probe.poll_once() == (False, False, None)
    assert state.list_agents() == []
    manual = state.start(AGENT, "manual task")
    assert probe.poll_once() == (False, False, None)
    assert state.read_agent(AGENT) == manual
    assert not probe.probe_active
    assert capsys.readouterr().err == ""


def test_slots_edges_debounce_and_send_one_notification(monkeypatch):
    notifications = []
    monkeypatch.setattr(
        notifier, "notify_finished", lambda result, **_: notifications.append(result)
    )
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        probe = LocalLlmProbe()
        # An explicit is_processing flag takes precedence over the old integer state.
        routes["/slots"] = (200, b'[{"is_processing":false,"state":1}]')
        assert probe.poll_once() == (True, False, "Inferring")
        assert state.list_agents() == []

        routes["/slots"] = (200, b'[{"is_processing":true}]')
        assert probe.poll_once() == (True, True, "Inferring")
        running = state.read_agent(AGENT)
        assert running["status"] == "running"
        assert running["task"] == "Inferring"
        assert running["pid"] == os.getpid()

        routes["/slots"] = (200, b"[]")
        probe.poll_once()
        assert state.read_agent(AGENT) == running
        routes["/slots"] = (200, b'[{"state":1}]')
        probe.poll_once()
        assert probe.idle_streak == 0
        assert state.read_agent(AGENT) == running

        routes["/slots"] = (200, b"[]")
        probe.poll_once()
        assert probe.probe_active
        probe.poll_once()
        finished = state.read_agent(AGENT)
        assert finished["status"] == "idle"
        assert finished["started_at"] == running["started_at"]
        assert not probe.probe_active
        probe.poll_once()
        assert notifications == [finished]
        assert set(seen) == {"/slots"}


def test_metrics_fallback_caches_unsupported_endpoints_until_disconnect(monkeypatch):
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        probe = LocalLlmProbe()
        routes["/slots"] = (501, b"")
        routes["/metrics"] = (
            200,
            (
                b"\n# HELP llamacpp:requests_processing desc\nllamacpp:requests_processing 0\n"
                b'llamacpp:requests_deferred{queue="first batch"} 1e0\n'
            ),
        )
        assert probe.poll_once() == (True, True, "Inferring")
        assert probe.poll_once() == (True, True, "Inferring")
        assert seen == ["/slots", "/metrics", "/metrics"]

        routes["/metrics"] = None
        assert probe.poll_once() == (False, False, None)
        assert state.read_agent(AGENT)["status"] == "idle"
        routes["/slots"] = (200, b'[{"state":1}]')
        assert probe.poll_once() == (True, True, "Inferring")
        assert seen[-1] == "/slots"


def test_health_loading_switches_to_inferring_without_restarting_timer(monkeypatch):
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        probe = LocalLlmProbe()
        routes["/slots"] = (501, b"")
        routes["/metrics"] = (501, b"")
        routes["/health"] = (503, b'{"error":"Loading model"}')
        assert probe.poll_once() == (True, True, "Loading model")
        loading = state.read_agent(AGENT)
        assert loading["task"] == "Loading model"

        routes["/health"] = (503, b'{"error":"No slot available"}')
        assert probe.poll_once() == (True, True, "Inferring")
        running = state.read_agent(AGENT)
        assert running["task"] == "Inferring"
        assert running["started_at"] == loading["started_at"]
        assert seen == ["/slots", "/metrics", "/health", "/health"]


def test_health_uses_cpu_delta_and_ignores_pid_reuse(monkeypatch):
    if not local_probe.sys.platform.startswith("linux"):
        pytest.skip("Linux procfs only")
    proc = local_probe.PROC_ROOT / "123"
    proc.mkdir(parents=True)
    (proc / "comm").write_text("llama-server\n")
    ticks = os.sysconf("SC_CLK_TCK")
    clock = 0.0
    monkeypatch.setattr(local_probe, "time", SimpleNamespace(monotonic=lambda: clock))

    def write_stat(started, usage):
        fields = ["S", *(["0"] * 19)]
        fields[11], fields[19] = str(usage), str(started)
        (proc / "stat").write_text("123 (llama-server) " + " ".join(fields))

    with mock_server() as (url, routes, _):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        routes["/health"] = (200, b"{}")
        probe = LocalLlmProbe()
        write_stat(started=1, usage=12)
        assert probe.poll_once() == (True, False, None)
        clock = 1.0
        write_stat(started=1, usage=12 + max(1, ticks // 10))
        assert probe.poll_once() == (True, True, "Inferring")
        clock = 2.0
        write_stat(started=2, usage=1000 * ticks)
        assert probe.poll_once() == (True, False, None)


def test_manual_run_can_take_over_without_probe_finishing_it(monkeypatch):
    with mock_server() as (url, routes, _):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        routes["/slots"] = (200, b'[{"state":1}]')
        probe = LocalLlmProbe()
        original = state.start(AGENT, "manual first")
        probe.poll_once()
        assert state.read_agent(AGENT) == original
        assert not probe.probe_active

        state.finish(AGENT)
        probe.poll_once()
        assert probe.probe_active
        newer = state.start(AGENT, "manual takeover")
        routes["/slots"] = (200, b"[]")
        probe.poll_once()
        probe.poll_once()
        assert not probe.probe_active
        assert state.read_agent(AGENT) == newer


def test_ignores_proxies_and_does_not_follow_redirects(monkeypatch):
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url.replace("127.0.0.1", "localhost"))
        monkeypatch.setenv("http_proxy", url)
        monkeypatch.setenv("no_proxy", "")
        routes["/slots"] = (302, b"", ("Location", f"{url}/redirected"))
        routes["/metrics"] = (200, b"llamacpp:requests_processing 1")
        assert LocalLlmProbe().poll_once() == (True, True, "Inferring")
        assert seen == ["/slots", "/metrics"]


def test_slow_slots_request_times_out_without_trying_other_endpoints(monkeypatch):
    release = threading.Event()
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)

        def late_response():
            release.wait(2)
            return 200, b"[]"

        routes["/slots"] = late_response
        probe = LocalLlmProbe()
        start = time.monotonic()
        try:
            assert probe.poll_once() == (False, False, None)
            assert time.monotonic() - start < 1
            assert seen == ["/slots"]
        finally:
            release.set()


@pytest.mark.parametrize(
    "url", ["http://192.0.2.1:8080", "http://example.test", "file:///tmp/test"]
)
def test_disables_non_loopback_or_non_http_targets(monkeypatch, url):
    monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
    probe = LocalLlmProbe()
    assert not probe.enabled
    assert probe.poll_once() is None


def test_thread_stops_and_releases_owned_state_without_notification(monkeypatch):
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        monkeypatch.setenv("AGENT_HUD_LOCAL_AGENT", "local-test")
        monkeypatch.setenv("AGENT_HUD_LOCAL_POLL_INTERVAL", "0.01")
        routes["/slots"] = (200, b'[{"state":1}]')
        notices = []
        monkeypatch.setattr(notifier, "notify_finished", lambda result, **_: notices.append(result))
        probe = LocalLlmProbe()
        assert probe.interval == 0.25
        probe.start()
        try:
            worker = probe._thread
            assert worker.is_alive() and worker.daemon
            deadline = time.monotonic() + 2
            while not probe.probe_active and time.monotonic() < deadline:
                time.sleep(0.01)
            assert probe.probe_active
            assert state.read_agent("local-test")["status"] == "running"
        finally:
            probe.stop()
        assert not worker.is_alive()
        assert state.read_agent("local-test")["status"] == "idle"
        assert notices == []
        assert seen


def test_disabled_probe_does_not_start_or_poll(monkeypatch):
    monkeypatch.setenv("AGENT_HUD_LOCAL_PROBE", "0")
    with mock_server() as (url, _, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        probe = LocalLlmProbe()
        probe.start()
        assert probe.poll_once() is None
        probe.stop()
        assert probe._thread is None
        assert seen == []


def fake_systemctl(monkeypatch, units):
    """Answer `systemctl show` from `units`: a list of (LoadState, ActiveState) or an error."""
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        current = units[0]
        if isinstance(current, BaseException):
            raise current
        stdout = "\n\n".join(f"LoadState={load}\nActiveState={active}" for load, active in current)
        return subprocess.CompletedProcess(argv, 0, stdout + "\n", "")

    monkeypatch.setattr(local_probe.subprocess, "run", run)
    return calls


def record_connections(monkeypatch):
    connections = []
    real = socket.create_connection

    def create_connection(address, *args, **kwargs):
        connections.append(address)
        return real(address, *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", create_connection)
    return connections


@linux_only
@pytest.mark.parametrize("active", ["activating", "active", "reloading", "deactivating"])
def test_running_pause_unit_blocks_every_connection_and_resumes(monkeypatch, active):
    units = [[("loaded", active)]]
    calls = fake_systemctl(monkeypatch, units)
    connections = record_connections(monkeypatch)
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        monkeypatch.setenv("AGENT_HUD_LOCAL_PAUSE_UNITS", " briefing.service ,")
        routes["/slots"] = (200, b'[{"is_processing":true}]')
        probe = LocalLlmProbe()
        assert probe.pause_units == ("briefing.service",)

        assert probe.poll_once() is None
        assert probe.poll_once() is None
        assert connections == [] and seen == []
        assert state.list_agents() == []
        assert calls[0] == [
            "systemctl", "--user", "show", "--property=LoadState,ActiveState",
            "--", "briefing.service",
        ]

        units[0] = [("loaded", "inactive")]
        assert probe.poll_once() == (True, True, "Inferring")
        assert seen == ["/slots"]
        assert len(connections) == 1
        assert state.read_agent(AGENT)["status"] == "running"


@linux_only
def test_pause_ends_owned_run_silently_and_checks_before_each_request(monkeypatch):
    notices = []
    monkeypatch.setattr(notifier, "notify_finished", lambda result, **_: notices.append(result))
    units = [[("loaded", "inactive"), ("loaded", "failed")]]
    fake_systemctl(monkeypatch, units)
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        monkeypatch.setenv("AGENT_HUD_LOCAL_PAUSE_UNITS", "a.service,b.service")
        probe = LocalLlmProbe()
        routes["/slots"] = (200, b'[{"is_processing":true}]')
        assert probe.poll_once() == (True, True, "Inferring")
        assert probe.probe_active

        def start_unit_then_unsupported():
            # The unit starts while /slots is answering: /metrics must not be tried.
            units[0] = [("loaded", "inactive"), ("loaded", "activating")]
            return (501, b"")

        routes["/slots"] = start_unit_then_unsupported
        assert probe.poll_once() is None
        assert seen == ["/slots", "/slots"]
        assert not probe.probe_active
        assert state.read_agent(AGENT)["status"] == "idle"
        assert notices == []


@linux_only
@pytest.mark.parametrize(
    "answer",
    [
        [("not-found", "inactive")],
        [("masked", "inactive")],
        [("loaded", "")],
        [("loaded", "refreshing")],
        [],
        FileNotFoundError("systemctl"),
        subprocess.TimeoutExpired("systemctl", 1.0),
        subprocess.CalledProcessError(1, "systemctl"),
    ],
)
def test_unreadable_pause_unit_fails_closed(monkeypatch, answer):
    fake_systemctl(monkeypatch, [answer])
    connections = record_connections(monkeypatch)
    with mock_server() as (url, _, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        monkeypatch.setenv("AGENT_HUD_LOCAL_PAUSE_UNITS", "briefing.service")
        probe = LocalLlmProbe()
        assert probe.poll_once() is None
        assert connections == [] and seen == []


@pytest.mark.parametrize("units", ["-H.service", "bad unit.service", "a;b.service"])
def test_invalid_pause_unit_disables_probe(monkeypatch, units):
    calls = fake_systemctl(monkeypatch, [[("loaded", "inactive")]])
    monkeypatch.setenv("AGENT_HUD_LOCAL_PAUSE_UNITS", units)
    probe = LocalLlmProbe()
    assert not probe.enabled
    assert probe.poll_once() is None
    assert calls == []


def test_without_pause_units_systemctl_is_never_called(monkeypatch):
    calls = fake_systemctl(monkeypatch, [[("loaded", "active")]])
    with mock_server() as (url, routes, seen):
        monkeypatch.setenv("AGENT_HUD_LOCAL_URL", url)
        routes["/slots"] = (200, b"[]")
        assert LocalLlmProbe().poll_once() == (True, False, "Inferring")
    assert calls == []
    assert seen == ["/slots"]


def settings(*targets, pause_units=(), **intervals):
    values = {"busy_interval": 1.0, "idle_interval": 2.0, "offline_interval": 4.0, **intervals}
    return ProbeSettings(
        enabled=True,
        agent=AGENT,
        targets=tuple(targets),
        pause_units=tuple(pause_units),
        **values,
    )


def write_listeners(proc_root, *ports, address="0100007F"):
    """Write a fake /proc/net/tcp with LISTEN rows (and one connected row) for `ports`."""
    net = proc_root / "net"
    net.mkdir(parents=True, exist_ok=True)
    rows = ["  sl  local_address rem_address   st tx_queue rx_queue"]
    rows += [f"   {i}: {address}:{port:04X} 00000000:0000 0A 0:0" for i, port in enumerate(ports)]
    rows.append("   9: 0100007F:2328 0100007F:9999 01 0:0")  # established, not listening
    (net / "tcp").write_text("\n".join(rows) + "\n")
    (net / "tcp6").write_text(rows[0] + "\n")


def port_of(url):
    return int(url.rsplit(":", 1)[1])


@linux_only
def test_no_listener_means_no_systemctl_and_no_connection(monkeypatch):
    calls = fake_systemctl(monkeypatch, [[("loaded", "active")]])
    connections = record_connections(monkeypatch)
    with mock_server() as (url, routes, seen):
        routes["/slots"] = (200, b'[{"is_processing":true}]')
        # Port 9000 is listening, but the target's own port is not.
        write_listeners(local_probe.PROC_ROOT, 9000)
        probe = LocalLlmProbe(settings(Target("llama-server", url), pause_units=["job.service"]))
        assert probe.poll_once() == (False, False, None)
        assert probe.interval == 4.0
        assert calls == [] and connections == [] and seen == []


@linux_only
def test_listening_port_still_passes_the_fail_closed_pause(monkeypatch):
    units = [[("loaded", "activating")]]
    calls = fake_systemctl(monkeypatch, units)
    connections = record_connections(monkeypatch)
    with mock_server() as (url, routes, seen):
        routes["/slots"] = (200, b'[{"is_processing":true}]')
        write_listeners(local_probe.PROC_ROOT, port_of(url))
        probe = LocalLlmProbe(settings(Target("llama-server", url), pause_units=["job.service"]))
        assert probe.poll_once() is None
        assert probe.interval == 4.0
        assert len(calls) == 1 and connections == [] and seen == []

        units[0] = [("loaded", "inactive")]
        assert probe.poll_once() == (True, True, "Inferring")
        assert seen == ["/slots"]


def test_wildcard_listener_counts_and_unreadable_procfs_falls_through(monkeypatch):
    with mock_server() as (url, routes, seen):
        routes["/slots"] = (200, b"[]")
        write_listeners(local_probe.PROC_ROOT, port_of(url), address="00000000")
        probe = LocalLlmProbe(settings(Target("llama-server", url)))
        assert probe.poll_once() == (True, False, "Inferring")
        for name in ("tcp", "tcp6"):
            (local_probe.PROC_ROOT / "net" / name).unlink()
        assert probe.poll_once() == (True, False, "Inferring")
        assert seen == ["/slots", "/slots"]


def test_poll_interval_follows_activity(monkeypatch):
    with mock_server() as (url, routes, _):
        probe = LocalLlmProbe(settings(Target("llama-server", url)))
        routes["/slots"] = (200, b'[{"is_processing":true}]')
        probe.poll_once()
        assert probe.interval == 1.0
        routes["/slots"] = (200, b"[]")
        probe.poll_once()
        # Still owns the run until the second idle poll, so it keeps the busy pace.
        assert probe.interval == 1.0
        probe.poll_once()
        assert not probe.probe_active and probe.interval == 2.0
    probe.poll_once()
    assert probe.interval == 4.0


def test_ollama_loaded_model_shows_without_completion_notification(monkeypatch):
    monkeypatch.delenv("AGENT_HUD_NO_NOTIFY")
    notices = []
    monkeypatch.setattr(notifier, "notify_finished", lambda result, **_: notices.append(result))
    with mock_server() as (url, routes, seen):
        probe = LocalLlmProbe(settings(Target("ollama", url)))
        routes["/api/ps"] = (200, b'{"models":[{"name":"fake-model:7b","size_vram":1}]}')
        assert probe.poll_once() == (True, True, "Model loaded: fake-model:7b")
        assert state.read_agent(AGENT)["task"] == "Model loaded: fake-model:7b"
        routes["/api/ps"] = (200, b'{"models":[]}')
        probe.poll_once()
        probe.poll_once()
        assert state.read_agent(AGENT)["status"] == "idle"
        assert set(seen) == {"/api/ps"}
    assert notices == []


def test_auto_target_falls_back_to_ollama_once_llama_endpoints_are_missing(monkeypatch):
    with mock_server() as (url, routes, seen):
        routes["/api/ps"] = (200, b'{"models":[]}')
        probe = LocalLlmProbe(settings(Target("auto", url)))
        assert probe.poll_once() == (True, False, None)
        assert seen == ["/slots", "/metrics", "/health", "/api/ps"]
        assert probe.poll_once() == (True, False, None)
        assert seen[4:] == ["/api/ps"]


def test_llama_server_target_never_asks_for_ollama_endpoints(monkeypatch):
    with mock_server() as (url, _, seen):
        probe = LocalLlmProbe(settings(Target("llama-server", url)))
        assert probe.poll_once() == (True, False, None)
        assert "/api/ps" not in seen


def test_second_target_reports_activity_when_the_first_is_offline(monkeypatch):
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        offline_url = f"http://127.0.0.1:{closed.getsockname()[1]}"
    with mock_server() as (url, routes, _):
        routes["/slots"] = (200, b'[{"is_processing":true}]')
        probe = LocalLlmProbe(settings(Target("llama-server", offline_url), Target("auto", url)))
        assert probe.poll_once() == (True, True, "Inferring")


def test_pause_units_keep_the_probe_off_without_systemd(monkeypatch):
    monkeypatch.setattr(local_probe.sys, "platform", "darwin")
    probe = LocalLlmProbe(settings(Target("llama-server", "http://127.0.0.1:1"), pause_units=["x"]))
    assert not probe.enabled
    assert probe.poll_once() is None
    assert LocalLlmProbe(settings(Target("llama-server", "http://127.0.0.1:1"))).enabled
