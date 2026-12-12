"""验证源图更新后的 QSS 缓存和两套界面的实际图标像素。"""

from pathlib import Path
import shutil

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QImage

from qml.bridge import _Icons
from styles import icon_source, theme, tint_svg, tokens as T
from tools.icon_checks import MANIFEST, check_icon_files, check_icon_references
from ui import tinted_icon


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


def test_icon_pixels(qapp):
    provider = _Icons()
    for name in MANIFEST:
        for mode, colors in T.GEMINI.items():
            for side in (12, 16, 18, 24):
                icon = tinted_icon(name, colors["text"], side)
                for scale in (1, 1.25, 1.5, 1.75, 2):
                    logical = QSize(side, side)
                    edge = int(side * scale + 0.5)
                    pixels = QSize(edge, edge)
                    reported = QSize()
                    quick = provider.requestImage(f"{mode}/text/{name}", reported, pixels)
                    widgets = icon.pixmap(logical, scale).toImage()
                    widgets.setDevicePixelRatio(1)
                    case = name, mode, side, scale
                    assert reported == quick.size() == widgets.size() == pixels, case
                    assert any(quick.constBits()), case
                    assert quick == widgets.convertToFormat(QImage.Format_ARGB32_Premultiplied), case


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


def test_quick_scale():
    # Qt 在 QApplication 创建时读取缩放倍率，独立进程才能发现 sourceSize 二次乘 DPR。
    import os
    import subprocess
    import sys

    subprocess.run(
        [sys.executable, "-c", "from tests.test_icons import _check_quick_scale; _check_quick_scale()"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": "1.5"},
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
            requests[identifier] = requested.width()
            return super().requestImage(identifier, size, requested)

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
        assert requests[f"light/text/{key}"] == int(width * view.devicePixelRatioF() + 0.5)
