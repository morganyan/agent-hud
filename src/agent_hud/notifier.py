"""Best-effort native desktop notifications without shell interpolation."""

import os

from . import config, platform_compat
from .state import elapsed


def format_elapsed(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s"


def agent_label(agent: str) -> str:
    for slot in config.load_config().slots:
        if slot.agent == agent:
            return slot.label
    return agent


def notify_finished(state: dict, *, timeout: float = 5) -> bool:
    if os.environ.get("AGENT_HUD_NO_NOTIFY") == "1":
        return False
    outcome = "failed" if state["status"] == "error" else "finished"
    title = f"{agent_label(state['agent'])} {outcome} ({format_elapsed(elapsed(state))})"
    return platform_compat.notify(title, state["task"], timeout=timeout)
