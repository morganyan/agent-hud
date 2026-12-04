"""Persist the HUD theme and position separately from agent records."""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QPoint, QRect, QSize

from . import paths

THEME_LABELS = {"pets": "Pixel Pets", "minimal": "Minimal"}


@dataclass(frozen=True, slots=True)
class Preferences:
    theme: str = "pets"
    position: QPoint | None = None


def preferences_path() -> Path:
    return paths.ui_prefs_path()


def load_preferences() -> Preferences:
    try:
        value = json.loads(preferences_path().read_text())
    except (OSError, UnicodeError, json.JSONDecodeError):
        return Preferences()
    if not isinstance(value, dict):
        return Preferences()

    theme = value.get("theme")
    if not isinstance(theme, str) or theme not in THEME_LABELS:
        theme = "pets"
    x, y = value.get("x"), value.get("y")
    # QPoint takes signed C++ int coordinates.
    has_position = all(type(n) is int and -(2**31) <= n < 2**31 for n in (x, y))
    return Preferences(theme, QPoint(x, y) if has_position else None)


def save_preferences(theme: str, position: QPoint) -> None:
    path = preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            json.dump({"theme": theme, "x": position.x(), "y": position.y()}, out)
            out.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def clamp_position(position: QPoint, size: QSize, area: QRect) -> QPoint:
    max_x = max(area.left(), area.right() + 1 - size.width())
    max_y = max(area.top(), area.bottom() + 1 - size.height())
    return QPoint(
        min(max(position.x(), area.left()), max_x),
        min(max(position.y(), area.top()), max_y),
    )
