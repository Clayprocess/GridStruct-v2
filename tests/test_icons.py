"""验证源图更新后的 QSS 缓存和两套界面的实际图标像素。"""

from pathlib import Path
import shutil

import pytest
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QIcon, QImage, QPainter
from PySide6.QtWidgets import QStyleOption

from qml.bridge import _Icons
from styles import icon_source, theme, tint_svg, tokens as T
from tools.icon_checks import MANIFEST, check_icon_files, check_icon_references
from ui import tinted_icon, workbench_icon


def test_qss_source_and_color(tmp_path, monkeypatch):
    monkeypatch.setattr(theme, "_TINTED_DIR", tmp_path)
    color = T.LIGHT["foreground"]
    source = icon_source("check")
    original = Path(theme._icon_url("check", color))
    assert original.read_bytes() == tint_svg(source, color)
    assert Path(theme._icon_url("check", T.DARK["foreground"])) != original
    monkeypatch.setattr(theme, "icon_source", lambda name: source + b"\n")
    updated = Path(theme._icon_url("check", color))
    assert updated != original and updated.read_bytes() == original.read_bytes() + b"\n"


def _pixels(icon, logical, scale, mode=QIcon.Normal, state=QIcon.Off):
    image = icon.pixmap(logical, scale, mode, state).toImage()
    assert image.devicePixelRatio() == pytest.approx(scale)
    image.setDevicePixelRatio(1)
    return image.convertToFormat(QImage.Format_ARGB32_Premultiplied)


@pytest.mark.parametrize("role", ["text", "note"])
def test_icon_pixels(qapp, role):
    provider = _Icons()
    scales = [step / 4 for step in range(4, 17)] + [1.37, 2.63]
    for name in MANIFEST:
        for mode, colors in T.GEMINI.items():
            for side in (12, 16, 18, 24):
                icon = tinted_icon(name, colors[role], side)
                logical = QSize(side, side)
                for scale in scales:
                    edge = int(side * scale + 0.5)
                    pixels = QSize(edge, edge)
                    reported = QSize()
                    quick = provider.requestImage(f"{mode}/{role}/{name}", reported, pixels)
                    widgets = _pixels(icon, logical, scale)
                    case = name, mode, side, scale
                    assert reported == quick.size() == widgets.size() == pixels, case
                    assert any(quick.constBits()), case
                    assert quick == widgets, case


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_icon_states_and_paint(qapp, theme_name):
    icon = workbench_icon("pin", theme_name)
    colors = T.THEMES[theme_name]
    logical = QSize(18, 18)
    for mode, state, role in (
        (QIcon.Normal, QIcon.Off, "table_foreground"),
        (QIcon.Active, QIcon.On, "table_selected_foreground"),
        (QIcon.Disabled, QIcon.Off, "table_muted"),
        (QIcon.Disabled, QIcon.On, "table_selected_foreground"),
    ):
        for scale in (1.37, 2.25, 4):
            base = tinted_icon("pin", colors[role]).pixmap(logical, scale)
            if state == QIcon.On:
                base = qapp.style().generatedIconPixmap(mode, base, QStyleOption())
            expected = base.toImage().convertToFormat(QImage.Format_ARGB32_Premultiplied)
            expected.setDevicePixelRatio(1)
            assert _pixels(icon, logical, scale, mode, state) == expected
            canvas = QImage(logical * scale, QImage.Format_ARGB32_Premultiplied)
            canvas.fill(Qt.transparent)
            canvas.setDevicePixelRatio(scale)
            with QPainter(canvas) as painter:
                icon.paint(painter, QRect(0, 0, 18, 18), Qt.AlignCenter, mode, state)
            canvas.setDevicePixelRatio(1)
            assert canvas == expected


def test_lazy_icon_cache(qapp, monkeypatch):
    from unittest.mock import Mock
    from ui import icons

    draw = Mock(wraps=icons.paint_svg)
    monkeypatch.setattr(icons, "paint_svg", draw)
    color = T.LIGHT["foreground"]
    icon = tinted_icon("check", color, icon=QIcon())
    draw.assert_not_called()
    first = _pixels(icon, QSize(17, 17), 3.5)
    assert first == icons.icon_image("check", color, first.size())
    assert draw.call_count == 1
    _pixels(icon, QSize(17, 17), 4)
    assert draw.call_count == 2


def test_bundle_icons(tmp_path):
    folder = tmp_path / "assets/icons"
    shutil.copytree(Path(__file__).resolve().parents[1] / "assets/icons", folder)
    check_icon_files(tmp_path)
    preview = folder / "index.html"
    preview.touch()
    with pytest.raises(RuntimeError, match="index.html"):
        check_icon_files(tmp_path)
    preview.unlink()
    (folder / "check.svg").unlink()
    with pytest.raises(RuntimeError, match="check.svg"):
        check_icon_files(tmp_path)


@pytest.mark.parametrize("source", [
    'tinted_icon("missing", color)',
    'workbench_icon("table-2", mode)',
    'svg = "<svg/>"',
    f'color = "{T.LIGHT["foreground"]}"',
    'source = "image://lucide/light/text/copy"',
])
def test_invalid_icon_sources(tmp_path, source):
    (tmp_path / "main.py").write_text(source, encoding="utf-8")
    with pytest.raises(RuntimeError):
        check_icon_references(tmp_path)


@pytest.mark.parametrize("scale", [1.37, 1.5, 2.25, 2.63, 2.75, 3.5, 4])
def test_quick_scale(scale):
    # Qt 在 QApplication 创建时读取缩放倍率，独立进程才能发现 sourceSize 二次乘 DPR。
    import os
    import subprocess
    import sys

    subprocess.run(
        [sys.executable, "-c", "from tests.test_icons import _check_quick_scale; _check_quick_scale()"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": str(scale)},
        check=True,
    )


def _check_quick_scale():
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent
    from PySide6.QtQuickWidgets import QQuickWidget
    from PySide6.QtWidgets import QApplication

    requests = {}

    class Probe(_Icons):
        def requestImage(self, identifier, size, requested):
            image = super().requestImage(identifier, size, requested)
            requests[identifier] = image
            return image

    app = QApplication([])
    view = QQuickWidget()
    view.engine().addImageProvider("icons", Probe())
    view.rootContext().setContextProperty("g", {**T.GEMINI_METRICS, "mode": "light"})
    path = Path(__file__).resolve().parents[1] / "qml/components/GeminiIcon.qml"
    component = QQmlComponent(view.engine(), QUrl.fromLocalFile(str(path)))
    for key, width in (("chevron-down", 12), ("settings", 16), ("save-as", 18)):
        item = component.createWithInitialProperties({"name": key, "width": width})
        assert item, component.errors()
        view.setContent(component.url(), component, item)
        view.show()
        app.processEvents()
        scale = view.devicePixelRatioF()
        quick = requests[f"light/text/{key}"]
        logical = QSize(width, width)
        assert quick.size() == logical * scale
        assert quick == _pixels(tinted_icon(key, T.GEMINI["light"]["text"]), logical, scale)


@pytest.mark.parametrize("size", [12, 16, 18, 24, 27])
def test_record_and_collapse_shapes(qapp, size):
    from ui import icon_image

    def symbol(key):
        return icon_image(key, T.GEMINI["light"]["text"], QSize(size, size))

    center = size // 2
    record = symbol("record")
    assert record.pixelColor(center, center).alpha() == 255
    assert symbol("circle").pixelColor(center, center).alpha() == 0
    # 外圈和中心点之间仍有可见的间隙。
    profile = [record.pixelColor(x, center).alpha() for x in range(center)]
    peak = profile.index(max(profile[:size // 5]))
    assert profile[peak] > 128 and min(profile[peak:center]) < 64
    line = symbol("collapse")
    assert all(line.pixelColor(x, center).alpha() >= 120 for x in range(size // 3, 2 * size // 3))
    assert all(line.pixelColor(x, y).alpha() == 0 for x in range(size)
               for y in range(size) if abs(y - center) > 2)


def test_maximize_square(qapp):
    assert MANIFEST["square"]["symbol"] == "square"
    image = _pixels(tinted_icon("square", T.LIGHT["foreground"], 24), QSize(24, 24), 1)
    bounds = image.createAlphaMask()
    assert all(bounds.pixel(x, y) == bounds.pixel(y, x) for x in range(24) for y in range(24))
