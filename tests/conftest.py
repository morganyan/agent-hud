import pytest
from PyQt6.QtWidgets import QApplication


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """Never read the real config, state or sprite folders, or local probe settings."""
    config = tmp_path / "empty-config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("AGENT_HUD_CONFIG", str(config))
    monkeypatch.setenv("AGENT_HUD_STATE_DIR", str(tmp_path / "agents"))
    monkeypatch.setenv("AGENT_HUD_ASSETS_DIR", str(tmp_path / "no-pets"))
    for key in ("PROBE", "URL", "AGENT", "POLL_INTERVAL", "PAUSE_UNITS"):
        monkeypatch.delenv(f"AGENT_HUD_LOCAL_{key}", raising=False)


@pytest.fixture(scope="session")
def qt_app():
    return QApplication(["agent-hud-test", "-platform", "offscreen"])
