import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PyQt6.QtGui import QColor, QContextMenuEvent, QImage, QMouseEvent, QPixmap
from PyQt6.QtWidgets import QMenu

from agent_hud import hud, paths, state
from agent_hud.config import load_config
from agent_hud.hud import StatusCapsule
from agent_hud.ui_prefs import (
    Preferences,
    clamp_position,
    load_preferences,
    preferences_path,
    save_preferences,
)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUD_STATE_DIR", str(tmp_path / "agents"))
    monkeypatch.setenv("AGENT_HUD_ASSETS_DIR", str(tmp_path / "pets"))


def test_preferences_round_trip_in_state_directory_parent(tmp_path):
    assert preferences_path() == tmp_path / "ui_prefs.json"
    assert load_preferences() == Preferences()
    save_preferences("minimal", QPoint(-80, 120))
    assert json.loads(preferences_path().read_text()) == {"theme": "minimal", "x": -80, "y": 120}
    assert load_preferences() == Preferences("minimal", QPoint(-80, 120))


def test_default_preferences_path(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_HUD_STATE_DIR")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert preferences_path() == paths.cache_dir() / "ui_prefs.json"
    assert paths.ui_prefs_path(platform="linux", environ={}, home=tmp_path) == (
        tmp_path / ".cache/agent-hud/ui_prefs.json"
    )


@pytest.mark.parametrize("contents", ["{", "[]", '{"theme":[],"x":true,"y":99999999999}'])
def test_bad_preferences_use_defaults(contents):
    preferences_path().write_text(contents)
    assert load_preferences() == Preferences()


def test_clamp_uses_the_available_screen_with_nonzero_origin():
    area = QRect(-1200, 60, 1200, 800)
    assert clamp_position(QPoint(-1500, 0), QSize(280, 64), area) == QPoint(-1200, 60)
    assert clamp_position(QPoint(50, 900), QSize(280, 64), area) == QPoint(-280, 796)
    assert clamp_position(QPoint(-600, 340), QSize(280, 64), area) == QPoint(-600, 340)


def test_hud_starts_with_default_pets_and_restores_clamped_preferences(qt_app):
    area = qt_app.primaryScreen().availableGeometry()
    initial = StatusCapsule()
    try:
        assert tuple(initial._badges) == ("claude", "gemini", "codex", "local")
        assert initial._label("local") == "Local"
        assert "<b>Local</b>" in initial._tooltip("local")
        assert initial._theme == "pets"
        assert initial.pos() == QPoint(area.right() + 1 - initial.width() - 24, area.top() + 24)
    finally:
        initial.close()

    save_preferences("minimal", QPoint(area.right() + 999, area.top() - 999))
    restored = StatusCapsule()
    try:
        assert restored._theme == "minimal"
        assert restored._label("local") == "Local"
        assert "<b>Local</b>" in restored._tooltip("local")
        assert restored.pos() == QPoint(area.right() + 1 - restored.width(), area.top())
        assert area.contains(restored.geometry())
    finally:
        restored.close()


def test_drag_and_theme_menu_persist_live_preferences(qt_app, monkeypatch):
    state.start("claude", "fake running task")
    state.start("custom", "fake custom task")
    state.finish("custom", error=True)
    capsule = StatusCapsule()
    try:
        capsule.show()
        assert "custom" in capsule._badges
        assert "Elapsed:" in capsule._tooltip("claude")
        assert not capsule.grab().isNull()

        initial_position = capsule.pos()
        local = QPoint(15, 15)
        origin = capsule.mapToGlobal(local)
        delta = QPoint(-40, 24)
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        for kind, offset, button, buttons in [
            (QEvent.Type.MouseButtonPress, QPoint(), left, left),
            (QEvent.Type.MouseMove, delta, none, left),
            (QEvent.Type.MouseButtonRelease, delta, left, none),
        ]:
            qt_app.sendEvent(
                capsule,
                QMouseEvent(
                    kind,
                    QPointF(local + offset),
                    QPointF(origin + offset),
                    button,
                    buttons,
                    Qt.KeyboardModifier.NoModifier,
                ),
            )
        assert load_preferences() == Preferences("pets", initial_position + delta)

        menu_label = "Theme: Pixel Pets"

        def toggle_theme(menu, _position):
            assert [action.text() for action in menu.actions()] == [
                menu_label,
                "Reload Sprites",
                "Reset All to Idle",
                "Quit",
            ]
            menu.actions()[0].trigger()

        monkeypatch.setattr(QMenu, "exec", toggle_theme)
        capsule.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, local, origin))
        assert load_preferences() == Preferences("minimal", capsule.pos())
        assert not capsule.grab().isNull()
        menu_label = "Theme: Minimal"
        capsule.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, local, origin))
        assert load_preferences() == Preferences("pets", capsule.pos())
    finally:
        capsule.close()


def test_reload_menu_repaints_updated_png(qt_app, tmp_path, monkeypatch):
    directory = tmp_path / "pets" / "local"
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(
        json.dumps(
            {
                "sheet": "pet.png",
                "frame_width": 2,
                "frame_height": 2,
                "states": {"idle": {}},
            }
        ),
        encoding="utf-8",
    )
    sheet = QImage(2, 2, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("red"))
    assert sheet.save(str(directory / "pet.png"))
    capsule = StatusCapsule()
    try:
        capsule.show()
        x = capsule._badges["local"].center().x()

        def sprite_color():
            pixmap = capsule.grab()
            dpr = pixmap.devicePixelRatio()
            return pixmap.toImage().pixelColor(round(x * dpr), round(25 * dpr))

        assert sprite_color() == QColor("red")
        sheet.fill(QColor("green"))
        assert sheet.save(str(directory / "pet.png"))
        assert sprite_color() == QColor("red")

        def reload_menu(menu, _position):
            next(action for action in menu.actions() if action.text() == "Reload Sprites").trigger()

        monkeypatch.setattr(QMenu, "exec", reload_menu)
        point = QPoint(x, 25)
        capsule.contextMenuEvent(
            QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, capsule.mapToGlobal(point))
        )
        assert sprite_color() == QColor("green")
    finally:
        capsule.close()


def test_running_pet_hops_between_sprite_frames(qt_app, monkeypatch):
    state.start("claude", "fake running task")
    state.start("codex", "fake failed task")
    state.finish("codex", error=True)
    clock = 0.0
    monkeypatch.setattr(hud, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(hud, "frame_index", lambda *args, **kwargs: 0)
    marker = QColor("magenta")

    def solid_sprite(_agent, _status, _index, dpr, **_kwargs):
        pixmap = QPixmap(round(32 * dpr), round(32 * dpr))
        pixmap.fill(marker)
        pixmap.setDevicePixelRatio(dpr)
        return pixmap

    monkeypatch.setattr(hud, "render_frame", solid_sprite)
    capsule = StatusCapsule()
    try:
        capsule.show()
        dpr = capsule.devicePixelRatioF()

        def sprite_tops():
            image = capsule.grab().toImage()
            columns = [
                round(capsule._badges[name].center().x() * dpr)
                for name in ("claude", "gemini", "codex")
            ]
            return tuple(
                next(y for y in range(image.height()) if image.pixelColor(x, y) == marker)
                for x in columns
            )

        start = sprite_tops()
        repaint = Mock(wraps=capsule.update)
        monkeypatch.setattr(capsule, "update", repaint)

        clock = 0.125
        capsule._animate()
        assert repaint.called
        halfway = sprite_tops()
        assert start[0] - halfway[0] == pytest.approx(2 * dpr, abs=1)
        assert halfway[1:] == start[1:]

        clock = 0.25
        capsule._animate()
        peak = sprite_tops()
        assert start[0] - peak[0] == pytest.approx(4 * dpr, abs=1)
        assert peak[0] < halfway[0] and peak[1:] == start[1:]

        clock = 0.5
        capsule._animate()
        assert sprite_tops() == start
    finally:
        capsule.close()


def test_config_sets_slots_labels_and_accents(qt_app, tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text(
        '[[slots]]\nagent = "codex"\nlabel = "Codex"\npet = "hamster"\n'
        '[[slots]]\nagent = "qwen3.8"\nlabel = "Qwen3.8"\npet = "bunny"\ncolor = "#123456"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENT_HUD_CONFIG", str(config))
    capsule = StatusCapsule(load_config())
    try:
        assert tuple(capsule._badges) == ("codex", "qwen3.8")
        assert "<b>Qwen3.8</b>" in capsule._tooltip("qwen3.8")
        assert capsule._accent("qwen3.8") == "#123456"
        assert capsule._accent("codex") == "#34D399"
        assert capsule._pet("unknown") == "fallback"
    finally:
        capsule.close()


def test_rejected_config_is_explained_in_the_tooltip(qt_app, tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text("[[slots]]\nagent = 'x'\ntypo = 1\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_HUD_CONFIG", str(config))
    capsule = StatusCapsule(load_config())
    try:
        assert tuple(capsule._badges) == ("claude", "gemini", "codex", "local")
        assert str(config) in capsule._tooltip("claude")
    finally:
        capsule.close()


def test_idle_hud_slows_its_timers_and_skips_unchanged_repaints(qt_app, monkeypatch):
    capsule = StatusCapsule()
    try:
        # Bundled pets sleep at 4 FPS, so idle ticks come every 250 ms on a coarse timer.
        assert capsule._animation.isActive()
        assert capsule._animation.interval() == 250
        assert capsule._animation.timerType() == Qt.TimerType.CoarseTimer
        assert capsule._poll.interval() == hud.POLL_IDLE_MS

        repaint = Mock(wraps=capsule.update)
        monkeypatch.setattr(capsule, "update", repaint)
        capsule.refresh()
        assert not repaint.called

        state.start("codex", "fake running task")
        capsule.refresh()
        assert repaint.called
        assert capsule._animation.interval() == hud.ACTIVE_FRAME_MS
        assert capsule._animation.timerType() == Qt.TimerType.PreciseTimer
        assert capsule._poll.interval() == hud.POLL_ACTIVE_MS

        state.finish("codex", error=True)
        capsule.refresh()
        assert capsule._animation.interval() == hud.ACTIVE_FRAME_MS
        assert capsule._poll.interval() == hud.POLL_IDLE_MS

        state.reset_all()
        capsule.refresh()
        assert capsule._animation.interval() == 250

        capsule._toggle_theme()
        assert capsule._theme == "minimal"
        assert not capsule._animation.isActive()
        state.start("codex", "fake running task")
        capsule.refresh()
        assert capsule._animation.interval() == hud.ACTIVE_FRAME_MS
    finally:
        capsule.close()


def test_sigint_watcher_quits_the_event_loop(qt_app, monkeypatch):
    import signal

    exits = []
    monkeypatch.setattr(qt_app, "exit", exits.append)
    previous = signal.signal(signal.SIGINT, lambda *_: None)
    watchers = hud._watch_sigint(qt_app)
    try:
        send = next(w for w in reversed(watchers) if hasattr(w, "send"))
        send.send(bytes([int(signal.SIGINT)]))
        for _ in range(50):
            qt_app.processEvents()
            if exits:
                break
        assert exits == [130]
    finally:
        signal.set_wakeup_fd(-1)
        signal.signal(signal.SIGINT, previous)
        for watcher in watchers:
            if hasattr(watcher, "close"):
                watcher.close()
