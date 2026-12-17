"""便携包图标资源与 Windows 任务栏回归。"""

import ctypes
import struct
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage
import pytest

from tools import build_app_icon, build_portable
from ui import APP_ICON_SIZES, taskbar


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
