# agent-hud

<p align="center">
  <img src="docs/demo.gif" alt="agent-hud demo" width="480" />
</p>

A small floating desktop capsule that shows what your AI coding agents are
doing. Each agent gets a badge that is idle, running or failed: by default
Claude, Gemini, Codex and a **Local** slot for a local LLM server, plus any other
agent name you track. The default **Pixel Pets** theme uses an animated cat, fox,
hamster and bunny; the **Minimal** theme uses spinners and status dots. Drag the
capsule to move it, hover over a badge for task details, or right-click to switch
themes, reload sprites, reset the badges or quit.

| Platform | Status |
| --- | --- |
| Linux (X11, or Wayland with XWayland) | Used daily. Notifications through `notify-send`. |
| macOS | Tested in CI only. Notifications through `osascript`. |
| Windows | Tested in CI only. Desktop notifications are not implemented yet. |

Requires Python 3.11+ and PyQt6. On Linux, if `DISPLAY` is set and
`QT_QPA_PLATFORM` is unset, the HUD selects `xcb` so it can place itself and stay
on top on Wayland desktops through XWayland.

## Quickstart

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e '.[dev]'
agent-hud ui
```

In another terminal, wrap your usual agent command:

```bash
agent-hud run --agent claude --task 'reviewing code' -- claude
```

## Commands

```text
agent-hud start AGENT [TASK] [--pid PID | --no-pid]
agent-hud finish AGENT [--pid PID]
agent-hud error AGENT [--pid PID]
agent-hud status [AGENT]
agent-hud ui                     (alias: hud)
agent-hud run --agent AGENT [--task TASK] -- COMMAND [ARG ...]
```

`run` tracks the command's process and inherits the terminal's input and
output. Without `--task`, the command line becomes the task text. It returns the
child's exit code, or `128 + signal number` when a signal killed the child, and
records an error for a nonzero exit or an interruption.

For hooks, `start` tracks its parent process unless `--pid` names another one.
`finish` sets the badge to idle and `error` to failed; with `--pid` they only
finish a task owned by that process. A running badge whose process has exited
turns into an error the next time status is read, so a crashed agent does not
stay "running" forever. `--no-pid` records a task without a process: only
`finish`, `error` or **Reset All to Idle** clears it.

### Agent hooks

Use your agent's own hook system so the usual command needs no wrapper. Every
hook should end in `>/dev/null 2>&1 || true` so a missing HUD never blocks the
agent. With Claude Code (`~/.claude/settings.json`):

```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command",
      "command": "agent-hud start claude Working --pid $PPID >/dev/null 2>&1 || true"}]}],
    "Stop": [{"hooks": [{"type": "command",
      "command": "agent-hud finish claude >/dev/null 2>&1 || true"}]}]
  }
}
```

`$PPID` is the agent process that runs the hook shell. Codex CLI hooks work the
same way (`UserPromptSubmit`, `Stop`). On Windows, hook shells such as Git Bash
report their own process numbers rather than Windows process IDs, so use
`--no-pid` there instead of `--pid $PPID`.

## Configuration

Settings live in `config.toml`:

| Platform | Config file |
| --- | --- |
| Linux | `$XDG_CONFIG_HOME/agent-hud/config.toml` (default `~/.config/agent-hud/config.toml`) |
| macOS | `~/Library/Application Support/agent-hud/config.toml` |
| Windows | `%APPDATA%\agent-hud\config.toml` |

`AGENT_HUD_CONFIG` points to another file. Every key is optional; restart the HUD
after editing. Example:

```toml
[[slots]]                       # badges in display order; replaces the defaults
agent = "claude"                # name used by hooks and state
label = "Claude"                # display name (default: the agent name)
pet = "cat"                     # cat, fox, hamster, bunny, or your own pack
color = "#E07A5F"               # optional accent (default: the pet's color)

[[slots]]
agent = "codex"
label = "Codex"
pet = "hamster"

[[slots]]
agent = "llama"
label = "Llama 3.3"
pet = "bunny"

[local]
agent = "llama"                 # badge driven by the local server probe
pause_units = []                # Linux only, see below
busy_interval = 1.0             # seconds between polls while a model works
idle_interval = 2.0             # ... while a server is up but idle
offline_interval = 4.0          # ... while no server is listening

[[local.targets]]               # replaces the defaults below
backend = "llama-server"        # llama-server, ollama, or auto
url = "http://127.0.0.1:8080"
```

Without a config file the slots are Claude, Gemini, Codex and Local, and the
probe watches `llama-server` on `http://127.0.0.1:8080` and Ollama on
`http://127.0.0.1:11434`. Unknown keys and invalid values reject the whole file:
the HUD then shows the default slots, turns the local probe off and explains why
in the badge tooltip.

Environment variables override the file:

| Variable | Effect |
| --- | --- |
| `AGENT_HUD_LOCAL_PROBE` | `0` turns the local probe off. |
| `AGENT_HUD_LOCAL_URL` | One loopback server, backend `auto`. |
| `AGENT_HUD_LOCAL_AGENT` | Badge the probe updates. |
| `AGENT_HUD_LOCAL_POLL_INTERVAL` | `busy_interval` (minimum `0.25`). |
| `AGENT_HUD_LOCAL_PAUSE_UNITS` | Comma-separated units, **added** to `pause_units` from the file. |
| `AGENT_HUD_STATE_DIR` | Folder for agent state files. |
| `AGENT_HUD_ASSETS_DIR` | Folder for your own sprite packs. |
| `AGENT_HUD_NO_NOTIFY` | `1` turns desktop notifications off. |

To use your own PNG sprites, see the [asset pack guide](src/agent_hud/assets/pets/README.md).

## Local LLM detection

A background thread in the HUD watches local servers with read-only `GET`
requests on loopback only: no `POST`, no redirects, no proxies, no DNS, a
0.35-second timeout and a 256 KiB response limit. It never starts, stops or
switches a model.

- **llama-server**: `/slots`, then `/metrics`, then `/health`. On Linux, when
  only `/health` answers, CPU use of `llama-server` processes is the last resort
  (a heuristic that can also catch work other than inference). A run finishes
  after two idle polls or when the server goes away, with a notification.
- **Ollama**: `/api/ps`. Ollama only reports which models are *loaded*, not
  whether a request is in progress, so the badge shows **Model loaded** while a
  model stays in memory. That includes Ollama's keep-alive time after the last
  request (5 minutes by default). For this reason Ollama runs send no completion
  notification.
- **auto** (used for `AGENT_HUD_LOCAL_URL`): llama-server endpoints first; when
  `/health` does not exist, `/api/ps`.

On Linux the probe first reads `/proc/net/tcp` and `/proc/net/tcp6`. When no
target port is listening it starts no process and opens no connection, and polls
again after `offline_interval`.

### Pausing for other jobs (Linux)

Some jobs treat any other connection to the model server as shared use. Name
such a job's systemd user service in `pause_units` (or
`AGENT_HUD_LOCAL_PAUSE_UNITS`). Once a target port is listening, the probe runs
`systemctl --user show` for those units before every request. While any of them
is `activating`, `active`, `reloading` or `deactivating`, it opens no connection
and quietly ends a run it started; it resumes after they stop. If a unit is not
loaded or its state cannot be read, the probe stays paused. List the service,
not its timer: a timer stays `active` between runs. On macOS and Windows,
configured pause units keep the probe off.

## Files

| | Linux | macOS | Windows |
| --- | --- | --- | --- |
| State and HUD position | `~/.cache/agent-hud/` | `~/Library/Caches/agent-hud/` | `%LOCALAPPDATA%\agent-hud\` |
| Your sprite packs | `pets/` next to `config.toml` | same | same |

Each agent has `agents/<agent>.json` with `agent`, `status`, `task`, `pid`
(`null` for `--no-pid`), `started_at` and `updated_at`. Writers lock the record
and replace it atomically; malformed records are ignored. Agent names are
lowercased and use ASCII letters, digits, `.`, `-` and `_`. One task per agent
name: starting a name again replaces its task, so give concurrent instances
different names. PID reuse can make a stale record look alive.

Task text is stored in the state folder and shown in notifications, so keep it
free of sensitive content.

## Development

```bash
pytest -q
ruff check .
python scripts/check_public.py   # no private files, home paths or emails in the tree
QT_QPA_PLATFORM=offscreen agent-hud ui  # optional GUI smoke test (Ctrl+C to exit)
```

Tests use temporary folders, fake task text and fake local servers on random
loopback ports, and stub notifications. The CLI and state code work without
importing Qt.

## License

The code is released under the [MIT License](LICENSE). The bundled sprites are
from [Frakassets — Free Pets Pack](https://frakassets.itch.io/free-pets-pack),
licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); see
[LICENSE-ASSETS.md](src/agent_hud/assets/pets/LICENSE-ASSETS.md).
