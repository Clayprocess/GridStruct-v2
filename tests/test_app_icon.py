"""便携包图标资源与 Windows 任务栏回归。"""

import ctypes
import struct
import sys
from pathlib import Path
from xml.etree import ElementTree
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QImage
import pytest

from styles import tokens as T
from tools import build_app_icon, build_portable
from tray import create_tray
from ui import APP_ICON_SIZES, app_icon, taskbar


def _contrast(first, second):
    def luminance(color):
        def linear(value):
            return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

        r, g, b, _ = color.getRgbF()
        return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)

    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)


BACKGROUNDS = {"dark": QColor(28, 28, 31), "light": QColor(243, 243, 245)}


@pytest.mark.parametrize("size,pitch", [(16, 5), (20, 6), (24, 7), (32, 9.6), (256, 60)])
def test_centered_grid(size, pitch):
    name = "gridstruct.svg" if size == 256 else f"gridstruct-{size}.svg"
    svg = ElementTree.parse(Path(taskbar.APP_DIR) / name)
    dots = svg.findall(".//{*}rect")
    n = 4 if size == 256 else 3
    cells = [(i, j) for i in range(n) for j in range(n) if i + j <= n]
    assert len(dots) == len(cells)
    widths = {}
    for dot, (row, col) in zip(dots, cells):
        x, y, w, h, rx = (float(dot.get(key)) for key in ("x", "y", "width", "height", "rx"))
        assert w == h and rx == pytest.approx(0.3 * w)
        for pos, index in ((x, col), (y, row)):
            assert pos + w / 2 == pytest.approx(size / 2 + (index - (n - 1) / 2) * pitch)
        assert widths.setdefault(row + col, w) == w
    assert all(widths[i] > widths[i + 1] for i in range(n))
    assert widths[n] >= 3.2


def _check_mark(image, color, *, compact=False):
    size = image.width()
    assert image.pixelColor(size // 2, 0).alpha() == 0
    assert image.pixelColor(0, 0).alpha() == 0
    n = 3 if compact or size < 48 else 4
    for i in range(n):
        for j in range(n):
            x, y = (int(size * (0.2 + k * 0.3 if n == 3 else (38 + 60 * k) / 256)) for k in (i, j))
            if i + j <= n:
                assert image.pixelColor(x, y) == color
            else:
                assert image.pixelColor(x, y).alpha() == 0
    gap = int(size * (0.35 if n == 3 else 68 / 256))
    assert image.pixelColor(gap, gap).alpha() == 0


@pytest.mark.parametrize("size", APP_ICON_SIZES)
@pytest.mark.parametrize("mode", BACKGROUNDS)
def test_window_and_tray_mark(qapp, size, mode):
    image = app_icon(mode).pixmap(QSize(size, size), 1.0).toImage()
    color = QColor(T.APP_ICON_MARK[mode])
    _check_mark(image, color)
    assert _contrast(color, BACKGROUNDS[mode]) >= 15


@pytest.mark.parametrize("value,expected", [(0, "dark"), (1, "light"), (2, "light")])
def test_taskbar_registry(monkeypatch, value, expected):
    registry = MagicMock()
    registry.QueryValueEx.return_value = value, registry.REG_DWORD
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(taskbar, "sys", SimpleNamespace(platform="win32"))
    fallback = "dark" if value == 1 else "light"
    assert taskbar.taskbar_mode(fallback) == expected
    registry.QueryValueEx.assert_called_once_with(registry.OpenKey.return_value.__enter__.return_value,
                                                  "SystemUsesLightTheme")
    registry.OpenKey.side_effect = PermissionError
    assert taskbar.taskbar_mode("dark") == "dark"
    monkeypatch.setattr(taskbar, "sys", SimpleNamespace(platform="darwin"))
    assert taskbar.taskbar_mode("light") == "light"
    assert registry.OpenKey.call_count == 2


def test_tray_stays_sparse_at_high_dpi(qapp):
    from ui import install_theme_updates

    mode = install_theme_updates(qapp).icon_mode
    tray = create_tray(qapp, {})
    color = QColor(T.APP_ICON_MARK[mode])
    # Windows 托盘可能按已缩放的尺寸再次请求高 DPR 位图。
    for size, dpr in ((16, 1), (24, 1.5), (32, 2), (40, 2.5)):
        image = tray.icon().pixmap(QSize(size, size), dpr).toImage()
        assert image.width() == size * dpr
        _check_mark(image, color, compact=True)
    tray.deleteLater()


def test_taskbar_broadcast(qapp, monkeypatch):
    from ctypes import wintypes
    from PySide6.QtWidgets import QDialog
    from ui import theme

    updates = theme.install_theme_updates(qapp)
    original = qapp.property("theme_mode")
    qapp.setProperty("theme_mode", "light")
    mode = Mock(return_value="dark")
    with monkeypatch.context() as patch:
        patch.setattr(theme, "taskbar_mode", mode)
        tray = create_tray(qapp, {})
        dialog = QDialog()
        dialog.show()
        events = theme._TaskbarEvents(updates)
        for background in ("dark", "light"):
            mode.return_value = background
            msg = wintypes.MSG(message=0x001A)
            events.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
            qapp.processEvents()
            assert qapp.property("theme_mode") == "light"
            _check_mark(tray.icon().pixmap(QSize(32, 32), 2).toImage(),
                        QColor(T.APP_ICON_MARK[background]), compact=True)
            for icon in (dialog.windowIcon(), qapp.windowIcon()):
                assert icon.cacheKey() == app_icon(background).cacheKey()
        dialog.close()
        tray.setParent(None)
    qapp.setProperty("theme_mode", original)
    updates.refresh_icons()


def test_portable_icon(qapp, monkeypatch, tmp_path):
    data = build_app_icon.ICO.read_bytes()
    target = tmp_path / "generated.ico"
    monkeypatch.setattr(build_app_icon, "ICO", target)
    build_app_icon.main()
    assert APP_ICON_SIZES == (16, 20, 24, 32, 40, 48, 64, 128, 256)
    assert data == target.read_bytes()
    for mode in BACKGROUNDS:
        name = f"gridstruct-{mode}.ico"
        assert (tmp_path / name).read_bytes() == (Path(taskbar.APP_DIR) / name).read_bytes()
    color = QColor(T.APP_EXE_ICON_COLOR)
    assert all(_contrast(color, bg) >= 3 for bg in BACKGROUNDS.values())
    group = data[:6]
    images = {}
    assert struct.unpack_from("<HHH", data) == (0, 1, len(APP_ICON_SIZES))
    for index, size in enumerate(APP_ICON_SIZES):
        entry = 6 + 16 * index
        w, h, _, _, planes, depth, length, start = struct.unpack_from("<BBBBHHII", data, entry)
        assert (w or 256, h or 256, planes, depth) == (size, size, 1, 32)
        png = data[start:start + length]
        image = QImage.fromData(png, "PNG")
        assert image.size() == QSize(size, size) and image.hasAlphaChannel()
        _check_mark(image, color)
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

    updates = install_theme_updates(qapp)
    sync = Mock()
    monkeypatch.setattr("ui.theme.sync_taskbar", sync)
    monkeypatch.setattr(QGuiApplication, "platformName", lambda: "windows")
    dialog = QDialog()
    dialog.show()
    hwnd = int(dialog.winId())
    dialog.hide()
    dialog.show()
    sync.assert_called_once_with(hwnd, mode=updates.icon_mode)
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert sync.call_args_list == [call(hwnd, mode=updates.icon_mode), call(hwnd, clear=True)]
