import json

import pytest
from PyQt6.QtGui import QColor, QImage, QPainter

from agent_hud import sprites
from agent_hud.sprites import FALLBACK, PETS, render_frame

PET_IDS = ("cat", "fox", "hamster", "bunny", FALLBACK)
COUNTS = {"idle": 2, "running": 4, "error": 2}
BUNDLED_ASSETS = sprites.BUNDLED_ASSETS_DIR


@pytest.fixture(autouse=True)
def asset_roots(tmp_path, monkeypatch):
    user, bundled = tmp_path / "user", tmp_path / "bundled"
    monkeypatch.setenv("AGENT_HUD_ASSETS_DIR", str(user))
    monkeypatch.setattr(sprites, "BUNDLED_ASSETS_DIR", bundled)
    sprites.reload_sprites()
    yield user, bundled
    sprites.reload_sprites()


def _write_sheet(path, rows):
    image = QImage(len(rows[0]) * 4, len(rows) * 2, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    for row, colors in enumerate(rows):
        for col, color in enumerate(colors):
            painter.fillRect(col * 4, row * 2, 4, 2, QColor(color))
    painter.end()
    assert image.save(str(path), "PNG")


def _write_pack(root, agent, states, *, frame_size=(4, 2)):
    directory = root / agent
    directory.mkdir(parents=True, exist_ok=True)
    width, height = frame_size
    manifest = {"sheet": "pet.png", "frame_width": width, "frame_height": height, "states": states}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def _center(agent, status, index, pet=FALLBACK):
    return render_frame(agent, status, index, pet=pet).toImage().pixelColor(20, 20)


def test_all_pets_have_each_status():
    assert set(PETS) == set(PET_IDS)
    for pet in PETS.values():
        assert pet.frames.keys() == COUNTS.keys()
        assert {status: len(frames) for status, frames in pet.frames.items()} == COUNTS


@pytest.mark.parametrize("name", PET_IDS)
def test_ascii_frames_are_valid_and_unique(name):
    pet = PETS[name]
    allowed = {".", *pet.palette}
    for frames in pet.frames.values():
        assert len(set(frames)) == len(frames)
        for frame in frames:
            assert len(frame) == 16
            assert all(len(row) == 16 and set(row) <= allowed for row in frame)
            assert any(row != "." * 16 for row in frame)


@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
def test_offscreen_rendering_preserves_pixel_colors_and_logical_size(qt_app, dpr):
    for name in PET_IDS:
        for status, count in COUNTS.items():
            for index in range(count):
                pixmap = render_frame("agent", status, index, dpr, pet=name)
                assert not pixmap.isNull()
                assert pixmap.width() == pixmap.height() == 32 * dpr
                assert pixmap.devicePixelRatio() == dpr
                assert pixmap.hasAlphaChannel()

    frame = PETS["cat"].frames["running"][0]
    image = render_frame("claude", "running", 0, dpr, pet="cat").toImage()
    block_size = int(2 * dpr)
    for y, row in enumerate(frame):
        for x, symbol in enumerate(row):
            color = QColor(PETS["cat"].palette.get(symbol, "transparent"))
            assert all(
                image.pixelColor(x * block_size + dx, y * block_size + dy) == color
                for dy in range(block_size)
                for dx in range(block_size)
            )


def test_unknown_pet_uses_the_fallback_pet(qt_app):
    fallback = render_frame("x", "idle", 0, pet=FALLBACK).toImage()
    assert render_frame("custom", "idle", 0).toImage() == fallback
    assert render_frame("custom", "idle", 0, pet="dragon").toImage() == fallback
    assert render_frame("custom", "idle", 0, pet="../cat").toImage() == fallback


@pytest.mark.parametrize(
    ("pet", "running_frames"), [("cat", 6), ("fox", 6), ("hamster", 8), ("bunny", 8)]
)
def test_bundled_png_pet_loads_every_state(qt_app, monkeypatch, pet, running_frames, capsys):
    monkeypatch.setattr(sprites, "BUNDLED_ASSETS_DIR", BUNDLED_ASSETS)
    agent = "some-agent"
    sheet = QImage(str(next((BUNDLED_ASSETS / pet).glob("*.png"))))
    pixel_format = QImage.Format.Format_ARGB32_Premultiplied
    for status, count in {"idle": 12, "running": running_frames, "error": 12}.items():
        for index in range(count):
            pixmap = render_frame(agent, status, index, pet=pet)
            assert pixmap.width() == pixmap.height() == 40  # Built-in ASCII frames are 32×32.
            assert pixmap.hasAlphaChannel()
            image = pixmap.toImage()
            assert any(image.pixelColor(x, y).alpha() for x in range(4, 36) for y in range(4, 36))
            if status == "running":
                # The archive metadata identifies row 0 as the viewer-facing Happy loop.
                original = sheet.copy(32 * index, 0, 32, 32).convertToFormat(pixel_format)
                assert image.copy(4, 4, 32, 32).convertToFormat(pixel_format) == original

    assert (
        sprites.frame_index("running", (running_frames - 0.5) / 9, agent=agent, pet=pet)
        == running_frames - 1
    )
    assert sprites.frame_index("running", (running_frames + 0.5) / 9, agent=agent, pet=pet) == 0
    assert (
        render_frame(agent, "running", 0, pet=pet).toImage()
        != render_frame(agent, "running", 2, pet=pet).toImage()
    )
    assert sprites.animation_fps(agent, pet, "idle") == 4
    error = render_frame(agent, "error", 1, pet=pet).toImage()
    assert error.pixelColor(35, 2) == QColor("#EF4444")
    assert not capsys.readouterr().err


@pytest.mark.parametrize(("dpr", "scale"), [(1.0, 1), (1.5, 1), (2.0, 2)])
def test_png_centers_a_source_grid_at_an_integer_scale(qt_app, asset_roots, dpr, scale):
    user, _ = asset_roots
    directory = _write_pack(user, "custom", {"idle": {}}, frame_size=(32, 32))
    source = QImage(32, 32, QImage.Format.Format_ARGB32)
    colors = [QColor("blue"), QColor("red")]
    for y in range(32):
        for x in range(32):
            source.setPixelColor(x, y, colors[(x + y) % 2])
    assert source.save(str(directory / "pet.png"))

    pixmap = render_frame("custom", "idle", 0, dpr)
    assert pixmap.width() == pixmap.height() == 40 * dpr
    assert pixmap.devicePixelRatio() == dpr
    rendered = pixmap.toImage()
    padding = (rendered.width() - 32 * scale) // 2
    assert rendered.pixelColor(padding - 1, padding).alpha() == 0
    assert rendered.pixelColor(rendered.width() - padding, padding).alpha() == 0
    for y in range(32 * scale):
        for x in range(32 * scale):
            assert (
                rendered.pixelColor(padding + x, padding + y)
                == colors[(x // scale + y // scale) % 2]
            )


def test_oversize_png_downscales_and_preserves_aspect_ratio(qt_app, asset_roots):
    user, _ = asset_roots
    directory = _write_pack(user, "custom", {"idle": {}}, frame_size=(64, 32))
    source = QImage(64, 32, QImage.Format.Format_ARGB32)
    source.fill(QColor("green"))
    assert source.save(str(directory / "pet.png"))

    rendered = render_frame("custom", "idle", 0).toImage()
    assert rendered.pixelColor(0, 9).alpha() == rendered.pixelColor(39, 30).alpha() == 0
    assert rendered.pixelColor(0, 10) == rendered.pixelColor(39, 29) == QColor("green")


def test_slices_multiple_rows_and_separate_strips(qt_app, asset_roots):
    user, _ = asset_roots
    directory = _write_pack(
        user,
        "llama3.3",
        {
            "idle": {"row": 1, "start_col": 1, "frames": 1},
            "running": {"file": "run@2x.png", "start_col": 1, "fps": 10},
            "error": {"frames": 1},
        },
    )
    _write_sheet(directory / "pet.png", [["blue", "green"], ["yellow", "red"]])
    _write_sheet(directory / "run@2x.png", [["white", "magenta", "cyan"]])
    assert _center("llama3.3", "idle", 0) == QColor("red")
    assert _center("llama3.3", "error", 0) == QColor("blue")
    assert _center("llama3.3", "running", 0) == QColor("magenta")
    assert _center("llama3.3", "running", 1) == QColor("cyan")
    assert sprites.frame_index("running", 0.12, agent="llama3.3") == 1
    assert sprites.frame_index("running", 0.20, agent="llama3.3") == 0

    pixmap = render_frame("llama3.3", "idle", 0, 1.5)
    assert pixmap.width() == pixmap.height() == 60
    assert pixmap.devicePixelRatio() == 1.5
    image = pixmap.toImage()
    assert image.pixelColor(30, 14).alpha() == image.pixelColor(30, 45).alpha() == 0
    assert image.pixelColor(0, 15) == image.pixelColor(59, 44) == QColor("red")


def test_infers_remaining_complete_frames(qt_app, asset_roots):
    user, _ = asset_roots
    directory = _write_pack(user, "claude", {"running": {"start_col": 1}})
    _write_sheet(directory / "pet.png", [["white", "red", "green", "blue"]])
    assert sprites.frame_index("running", 0.26, agent="claude") == 2
    assert _center("claude", "running", 2) == QColor("blue")
    assert sprites.frame_index("running", 0.38, agent="claude") == 0
    assert _center("claude", "running", 0) == QColor("red")


def test_synthesizes_error_and_animates_overlays_on_a_static_png(qt_app, asset_roots):
    user, _ = asset_roots
    directory = _write_pack(user, "gemini", {"idle": {"overlay": "zzz", "fps": 4}})
    _write_sheet(directory / "pet.png", [["blue"]])

    normal = render_frame("gemini", "idle", 0).toImage()
    large_z = render_frame("gemini", "idle", 1).toImage()
    assert normal.pixelColor(30, 2).alpha() == 0
    assert large_z.pixelColor(30, 2) == QColor("#CBD5E1")
    assert sprites.frame_index("idle", 0.26, agent="gemini") == 1

    quiet = render_frame("gemini", "error", 0).toImage()
    alert = render_frame("gemini", "error", 1).toImage()
    assert quiet.pixelColor(35, 2).alpha() == 0
    assert alert.pixelColor(35, 2) == QColor("#EF4444")
    assert quiet.pixelColor(20, 20) == alert.pixelColor(20, 20) == QColor("blue")
    assert sprites.frame_index("error", 0.34, agent="gemini") == 1


def test_user_pack_overrides_bundled_pack_and_reload_refreshes_images(qt_app, asset_roots):
    user, bundled = asset_roots
    directory = _write_pack(bundled, "cat", {"idle": {}})
    _write_sheet(directory / "pet.png", [["blue"]])
    assert _center("claude", "idle", 0, "cat") == QColor("blue")

    directory = _write_pack(user, "cat", {"idle": {}})
    _write_sheet(directory / "pet.png", [["green"]])
    sprites.reload_sprites()
    assert _center("claude", "idle", 0, "cat") == QColor("green")

    directory = _write_pack(user, "claude", {"idle": {"fps": 4}})
    _write_sheet(directory / "pet.png", [["yellow", "green"]])
    sprites.reload_sprites()
    assert _center("claude", "idle", 0, "cat") == QColor("yellow")
    assert sprites.frame_index("idle", 0.27, agent="claude", pet="cat") == 1
    assert sprites.animation_fps("claude", "cat", "idle") == 4
    assert _center("codex", "idle", 0, "cat") == QColor("green")

    _write_pack(user, "claude", {"idle": {"fps": 2}})
    _write_sheet(directory / "pet.png", [["red", "white"]])
    sprites.reload_sprites()
    assert _center("claude", "idle", 0, "cat") == QColor("red")
    assert sprites.frame_index("idle", 0.27, agent="claude", pet="cat") == 0


@pytest.mark.parametrize(
    "problem", ["missing manifest", "bad JSON", "wrong JSON type", "missing PNG", "bad bounds"]
)
def test_invalid_pack_warns_once_and_falls_back(qt_app, asset_roots, capsys, problem):
    user, _ = asset_roots
    expected = render_frame("codex", "idle", 0).toImage()
    directory = _write_pack(user, "codex", {"idle": {"frames": 2}})
    manifest = directory / "manifest.json"
    if problem == "missing manifest":
        manifest.unlink()
    elif problem == "bad JSON":
        manifest.write_text("{", encoding="utf-8")
    elif problem == "wrong JSON type":
        manifest.write_text("[]", encoding="utf-8")
    elif problem == "bad bounds":
        _write_sheet(directory / "pet.png", [["red"]])
    sprites.reload_sprites()

    assert render_frame("codex", "idle", 0).toImage() == expected
    assert render_frame("codex", "idle", 0).toImage() == expected
    assert capsys.readouterr().err.count("using built-in sprites") == 1
