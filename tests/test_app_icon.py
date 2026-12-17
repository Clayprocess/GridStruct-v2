"""便携包图标资源与 Windows 任务栏回归。"""

import ctypes
import struct
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QImage, QPainter
import pytest

from styles import tokens as T
from tools import build_app_icon, build_portable
from ui import APP_ICON_SIZES, app_icon, taskbar


def _contrast(first, second):
    def luminance(color):
        def linear(value):
            return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

        r, g, b, _ = color.getRgbF()
        return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)

    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)


def _check_badge(image):
    size = image.width()
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(size // 2, 0) == QColor(T.APP_ICON_BORDER)
    for gray in (28, 243):
        taskbar = QColor(gray, gray, gray)
        composite = QImage(image.size(), QImage.Format_RGB32)
        composite.fill(taskbar)
        with QPainter(composite) as painter:
            painter.drawImage(0, 0, image)
        # 右下角留空，取这里的底板和其余八个点的中心像素。
        positions = [int(size * fraction) for fraction in (0.27, 0.48, 0.71)]
        pixels = [composite.pixelColor(x, y) for x in positions for y in positions]
        background = pixels.pop()
        assert background == QColor(T.APP_ICON_BACKGROUND)
        for dot in pixels:
            assert _contrast(dot, background) >= 12
            assert max(_contrast(dot, taskbar), _contrast(background, taskbar)) >= 12


@pytest.mark.parametrize("size", APP_ICON_SIZES)
def test_window_and_tray_badge(qapp, size):
    light = app_icon("light").pixmap(QSize(size, size), 1.0).toImage()
    assert light == app_icon("dark").pixmap(QSize(size, size), 1.0).toImage()
    _check_badge(light)


def test_portable_icon(qapp, monkeypatch, tmp_path):
    source = build_app_icon.ICO.read_bytes()
    target = tmp_path / "generated.ico"
    monkeypatch.setattr(build_app_icon, "ICO", target)
    build_app_icon.main()
    assert {16, 24, 32, 48, 64, 256} <= set(APP_ICON_SIZES)
    group = source[:6]
    images = {}
    for data in (source, target.read_bytes()):
        assert struct.unpack_from("<HHH", data) == (0, 1, len(APP_ICON_SIZES))
        for index, size in enumerate(APP_ICON_SIZES):
            entry = 6 + 16 * index
            w, h, _, _, planes, depth, length, start = struct.unpack_from("<BBBBHHII", data, entry)
            assert (w or 256, h or 256, planes, depth) == (size, size, 1, 32)
            png = data[start:start + length]
            image = QImage.fromData(png, "PNG")
            assert image.size() == QSize(size, size) and image.hasAlphaChannel()
            _check_badge(image)
            if data is source:
                group += data[entry:entry + 12] + struct.pack("<H", index + 1)
                images[index + 1] = {0: png}

    resources = {14: {1: {0: group}}, 3: images}
    build_portable.verify_exe_icon(target, resources)
    del images[1]
    with pytest.raises(RuntimeError, match="图标资源"):
        build_portable.verify_exe_icon(target, resources)


def test_restore_missing_native_icons(monkeypatch):
    user = Mock()
    kernel = Mock()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user, kernel32=kernel), raising=False)
    kernel.GetModuleHandleW.return_value = 20
    user.GetDpiForWindow.return_value = 144
    user.GetSystemMetricsForDpi.side_effect = [24, 48]
    user.SendMessageW.return_value = 0
    user.LoadImageW.side_effect = [2**35, 2**36]
    taskbar._ensure_icons(10)
    assert [(call.args[2], call.args[3].value) for call in user.SendMessageW.call_args_list
            if call.args[1] == 0x0080] == [(0, 2**35), (1, 2**36)]
    assert [call.args[3:5] for call in user.LoadImageW.call_args_list] == [(24, 24), (48, 48)]
    user.SendMessageW.return_value = 1
    taskbar._ensure_icons(10)
    assert user.LoadImageW.call_count == 2


def test_taskbar_properties_live_with_native_handle(qapp, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QDialog
    from unittest.mock import call
    from ui import install_theme_updates

    install_theme_updates(qapp)
    sync = Mock()
    monkeypatch.setattr("ui.theme.sync_taskbar", sync)
    monkeypatch.setattr(QGuiApplication, "platformName", lambda: "windows")
    dialog = QDialog()
    dialog.show()
    hwnd = int(dialog.winId())
    dialog.hide()
    dialog.show()
    sync.assert_called_once_with(hwnd)
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert sync.call_args_list == [call(hwnd), call(hwnd, clear=True)]
