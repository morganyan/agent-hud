"""Draggable desktop capsule with one status badge per agent."""

import math
import signal
import socket
import sys
import time
from contextlib import suppress
from html import escape

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSocketNotifier, Qt, QTimer
from PyQt6.QtGui import QColor, QContextMenuEvent, QMouseEvent, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QMenu, QToolTip, QWidget

from .config import Config, Slot, load_config
from .local_probe import LocalLlmProbe
from .notifier import format_elapsed
from .sprites import (
    DISPLAY_SIZE,
    FALLBACK,
    accent,
    animation_fps,
    frame_index,
    reload_sprites,
    render_frame,
)
from .state import elapsed, list_agents, reset_all
from .ui_prefs import THEME_LABELS, clamp_position, load_preferences, save_preferences

LABEL_COLORS = {"idle": "#8B92A0", "running": "#F3F4F6", "error": "#FCA5A5"}
DOT_COLORS = {"idle": "#6B7280", "error": "#EF4444"}
MINIMAL_HEIGHT = 44
PETS_HEIGHT = 70
PET_ICON_TOP = 6
PET_HOP_HEIGHT = 4
PET_HOP_PERIOD = 0.5
PADDING = 12
MARGIN = 24
# Smooth animation while anything runs or fails; idle pets step at their own frame rate.
ACTIVE_FRAME_MS = 33
POLL_ACTIVE_MS = 250
POLL_IDLE_MS = 500


class StatusCapsule(QWidget):
    def __init__(self, config: Config | None = None) -> None:
        super().__init__()
        self._config = config or load_config()
        self._slots: dict[str, Slot] = {slot.agent: slot for slot in self._config.slots}
        self.setWindowTitle("Agent HUD")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose)
        self._states: dict[str, dict] = {}
        self._badges: dict[str, QRect] = {}
        self._drag: QPoint | None = None
        self._drag_moved = False
        self._storage_error = False
        self._preferences_error = False
        preferences = load_preferences()
        self._theme = preferences.theme
        self._preferred_position = preferences.position
        self._pet_frames: dict[str, int] = {}
        self._pet_hop = 0.0
        self._animation_origin = time.monotonic()

        self._snapshot: tuple | None = None

        self._poll = QTimer(self)
        self._poll.setTimerType(Qt.TimerType.CoarseTimer)
        self._poll.timeout.connect(self.refresh)
        self._poll.start(POLL_IDLE_MS)
        self._animation = QTimer(self)
        self._animation.timeout.connect(self._animate)
        self.refresh()

    def refresh(self) -> None:
        try:
            self._states = {item["agent"]: item for item in list_agents()}
            self._storage_error = False
        except OSError:
            self._storage_error = True

        agents = tuple(dict.fromkeys((*self._slots, *self._states)))
        if tuple(self._badges) != agents:
            self._layout_badges(agents)
        statuses = tuple(self._status(name) for name in agents)
        snapshot = (agents, statuses, self._storage_error, self._theme)
        if snapshot == self._snapshot:
            return
        self._snapshot = snapshot
        busy = "running" in statuses
        self._poll.setInterval(POLL_ACTIVE_MS if busy else POLL_IDLE_MS)
        self._sync_animation()
        self.update()

    def _animation_interval(self) -> int | None:
        """Milliseconds between animation ticks, or None when nothing moves."""
        statuses = {self._status(name) for name in self._badges}
        if "running" in statuses:
            return ACTIVE_FRAME_MS
        if self._theme == "minimal":
            return None
        if "error" in statuses:
            return ACTIVE_FRAME_MS
        rates = [animation_fps(name, self._pet(name), "idle") for name in self._badges]
        return max(ACTIVE_FRAME_MS, math.ceil(1000 / max(rates))) if rates else None

    def _sync_animation(self) -> None:
        interval = self._animation_interval()
        if interval is None:
            self._animation.stop()
        else:
            precise = interval == ACTIVE_FRAME_MS
            self._animation.setTimerType(
                Qt.TimerType.PreciseTimer if precise else Qt.TimerType.CoarseTimer
            )
            if not self._animation.isActive() or self._animation.interval() != interval:
                self._animation.start(interval)
        if self._theme == "pets":
            self._animate()

    def _animate(self) -> None:
        if self._theme == "minimal":
            self.update()
            return
        seconds = time.monotonic() - self._animation_origin
        statuses = {name: self._status(name) for name in self._badges}
        frames = {
            name: frame_index(status, seconds, agent=name, pet=self._pet(name))
            for name, status in statuses.items()
        }
        hop = 0.0
        if "running" in statuses.values():
            phase = math.tau * seconds / PET_HOP_PERIOD
            lift = PET_HOP_HEIGHT * (1 - math.cos(phase)) / 2
            # Move by whole device pixels to keep the sprite sharp while hopping.
            dpr = self.devicePixelRatioF()
            hop = round(lift * dpr) / dpr
        if frames != self._pet_frames or hop != self._pet_hop:
            self._pet_frames = frames
            self._pet_hop = hop
            self.update()

    def _status(self, name: str) -> str:
        return self._states.get(name, {}).get("status", "idle")

    def _label(self, name: str) -> str:
        slot = self._slots.get(name)
        return slot.label if slot else name

    def _pet(self, name: str) -> str:
        slot = self._slots.get(name)
        return slot.pet if slot else FALLBACK

    def _accent(self, name: str) -> str:
        slot = self._slots.get(name)
        return accent(slot.pet, slot.color) if slot else accent(FALLBACK)

    def _layout_badges(self, agents: tuple[str, ...]) -> None:
        x = PADDING
        metrics = self.fontMetrics()
        self._badges.clear()
        pets = self._theme == "pets"
        height = PETS_HEIGHT if pets else MINIMAL_HEIGHT
        for name in agents:
            text_width = metrics.horizontalAdvance(self._label(name))
            width = (
                max(64, min(108, 16 + text_width)) if pets else max(80, min(144, 40 + text_width))
            )
            self._badges[name] = QRect(x, 0, width, height)
            x += width
        self.setFixedSize(x + PADDING, height)

        position = self._preferred_position
        screen = QApplication.screenAt(position) if position is not None else None
        screen = screen or QApplication.primaryScreen()
        if screen is not None and self._drag is None:
            area = screen.availableGeometry()
            if position is None:
                position = QPoint(area.right() + 1 - MARGIN - self.width(), area.top() + MARGIN)
            self.move(clamp_position(position, self.size(), area))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(255, 255, 255, 32)))
        painter.setBrush(QColor(20, 22, 28, 242))
        pill = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = self.height() / 2
        painter.drawRoundedRect(pill, radius, radius)

        if self._theme == "pets":
            for name, rect in self._badges.items():
                self._paint_pet(painter, name, rect)
        else:
            rotation = -int((time.monotonic() % 1) * 360 * 16)
            for name, rect in self._badges.items():
                self._paint_minimal(painter, name, rect, rotation)
        painter.end()

    def _paint_pet(self, painter: QPainter, name: str, rect: QRect) -> None:
        status = self._status(name)
        if status != "idle":
            color = DOT_COLORS["error"] if status == "error" else self._accent(name)
            tint = QColor(color)
            tint.setAlpha(30)
            painter.setBrush(tint)
            tint.setAlpha(49)
            painter.setPen(QPen(tint))
            painter.drawRoundedRect(QRectF(rect.adjusted(3, 5, -3, -5)), 16, 16)

        pixmap = render_frame(
            name, status, self._pet_frames.get(name, 0), self.devicePixelRatioF(), pet=self._pet(name)
        )
        size = pixmap.deviceIndependentSize()
        x = rect.x() + round((rect.width() - size.width()) / 2)
        y = PET_ICON_TOP + round((DISPLAY_SIZE - size.height()) / 2)
        if status == "running":
            y -= self._pet_hop
        painter.drawPixmap(QPointF(x, y), pixmap)
        font = painter.font()
        font.setPixelSize(11)
        painter.save()
        painter.setFont(font)
        painter.setPen(QColor(LABEL_COLORS[status]))
        label_area = rect.adjusted(5, PET_ICON_TOP + DISPLAY_SIZE + 2, -5, -5)
        label = painter.fontMetrics().elidedText(
            self._label(name), Qt.TextElideMode.ElideRight, label_area.width()
        )
        painter.drawText(label_area, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def _paint_minimal(self, painter: QPainter, name: str, rect: QRect, rotation: int) -> None:
        status = self._status(name)
        if status == "running":
            pen = QPen(QColor(self._accent(name)), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(QRectF(rect.x() + 8, 15, 14, 14), rotation, -250 * 16)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(DOT_COLORS[status]))
            painter.drawEllipse(QRectF(rect.x() + 11, 18, 8, 8))

        painter.setPen(QColor(LABEL_COLORS[status]))
        label_area = rect.adjusted(30, 0, -8, 0)
        label = painter.fontMetrics().elidedText(
            self._label(name), Qt.TextElideMode.ElideRight, label_area.width()
        )
        painter.drawText(label_area, Qt.AlignmentFlag.AlignVCenter, label)

    def event(self, event: QEvent) -> bool:
        if event.type() != QEvent.Type.ToolTip:
            return super().event(event)
        for name, rect in self._badges.items():
            if rect.contains(event.pos()):
                QToolTip.showText(event.globalPos(), self._tooltip(name), self, rect)
                return True
        QToolTip.hideText()
        event.ignore()
        return True

    def _tooltip(self, name: str) -> str:
        label = self._label(name)
        item = self._states.get(name)
        status = item["status"] if item else "idle"
        text = f"<b>{escape(label)}</b> · {status.capitalize()}"
        if item:
            if item["task"]:
                text += f"<br>Task: {escape(item['task'])}"
            text += f"<br>Elapsed: {format_elapsed(elapsed(item))}"
        if self._storage_error:
            text += "<br>State storage unavailable"
        if self._preferences_error:
            text += "<br>Could not save HUD preferences"
        if self._config.error:
            text += f"<br>{escape(self._config.error)}"
        return text

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = QMenu(self)
        menu.addAction(f"Theme: {THEME_LABELS[self._theme]}", self._toggle_theme)
        menu.addAction("Reload Sprites", self._reload_sprites)
        action = menu.addAction("Reset All to Idle")
        action.triggered.connect(self._reset)
        menu.addAction("Quit", self.close)
        menu.exec(event.globalPos())

    def _reload_sprites(self) -> None:
        reload_sprites()
        self._animation_origin = time.monotonic()
        self._snapshot = None
        self.refresh()

    def _toggle_theme(self) -> None:
        self._preferred_position = self.pos()
        self._theme = "minimal" if self._theme == "pets" else "pets"
        self._layout_badges(tuple(self._badges))
        self._save_preferences()
        self.refresh()

    def _save_preferences(self) -> None:
        self._preferred_position = self.pos()
        try:
            save_preferences(self._theme, self._preferred_position)
        except OSError:
            self._preferences_error = True
        else:
            self._preferences_error = False

    def _reset(self) -> None:
        try:
            reset_all()
        except OSError:
            self._storage_error = True
        else:
            self.refresh()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.pos()
            self._drag_moved = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            position = event.globalPosition().toPoint() - self._drag
            if position != self.pos():
                self._drag_moved = True
                self.move(position)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = None
            if self._drag_moved:
                self._drag_moved = False
                self._save_preferences()


def _watch_sigint(app: QApplication) -> tuple[object, ...]:
    """Quit on Ctrl+C without a polling timer; returns objects to keep alive and close."""
    # A socket pair works on POSIX and Windows; set_wakeup_fd rejects pipes on Windows.
    receive, send = socket.socketpair()
    receive.setblocking(False)
    send.setblocking(False)
    try:
        signal.set_wakeup_fd(send.fileno())
    except (ValueError, OSError):
        receive.close()
        send.close()
        timer = QTimer()
        timer.timeout.connect(lambda: None)  # Lets Python run its signal handler.
        timer.start(1000)
        return (timer,)
    notifier = QSocketNotifier(receive.fileno(), QSocketNotifier.Type.Read)

    def drain() -> None:
        with suppress(OSError):
            data = receive.recv(64)
            if int(signal.SIGINT) in data:
                app.exit(130)

    notifier.activated.connect(drain)
    return (notifier, receive, send)


def run() -> int:
    app = QApplication(sys.argv[:1])
    config = load_config()
    if config.error:
        print(f"agent-hud: {config.error}", file=sys.stderr)
    capsule = StatusCapsule(config)
    probe = LocalLlmProbe(config.probe)

    def interrupt(_signum, _frame):
        app.exit(130)

    previous = signal.signal(signal.SIGINT, interrupt)
    watchers = _watch_sigint(app)
    try:
        probe.start()
        capsule.show()
        return app.exec()
    finally:
        signal.set_wakeup_fd(-1)
        for watcher in watchers:
            if isinstance(watcher, socket.socket):
                watcher.close()
            elif isinstance(watcher, QTimer):
                watcher.stop()
            else:
                watcher.setEnabled(False)
        probe.stop()
        signal.signal(signal.SIGINT, previous)
