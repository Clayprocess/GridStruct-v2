import ctypes as c
import os
from pathlib import Path
from struct import pack
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from PIL import Image
from PySide6.QtCore import QObject, QPoint, QRect, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMenu, QPushButton
import pytest

from capture import DesktopCapture, ScreenFrame, ScreenManager
from main import _bind_hotkeys
from record import RecordFlow
from record.capture import Recorder, _clip_parts, _draw_cursor, aligned_region, capture_regions
from record.preview import Preview, copy_file, save_file
from tray import HOTKEY_DEFAULTS, parse_hotkey


def test_crop_odd_physical_size():
    assert aligned_region(QRect(-131, 11, 301, 203)) == QRect(-131, 11, 300, 202)


@pytest.mark.parametrize("pixels", [None, QRect(-300, 600, 600, 600)])
def test_mixed_dpi_never_captures_bounding_box(qapp, monkeypatch, pixels):
    manager = ScreenManager.instance()
    left, right = Mock(), Mock()
    left.geometry.return_value = QRect(-1200, 0, 800, 960)
    right.geometry.return_value = QRect(0, 0, 1200, 1440)
    monkeypatch.setattr(manager, "screens", (left, right))
    monkeypatch.setattr(manager, "_records", {
        left: (left.geometry(), QRect(-1200, 0, 1200, 1440), 1.5),
        right: (right.geometry(), right.geometry(), 1.0),
    })
    bounds, parts = capture_regions(manager, QRect(-600, 600, 900, 200), pixels)
    assert bounds == QRect(-300, 600, 600, 600)
    assert parts == [QRect(-300, 900, 300, 300), QRect(0, 600, 300, 200)]


def test_record_toolbar_start_pause_stop(qapp, monkeypatch):
    keys = Mock()
    flow = RecordFlow(qapp, keys)
    monkeypatch.setattr("record.flow.exclude", lambda _: None)
    start, stop = Mock(), Mock()
    monkeypatch.setattr(Recorder, "start", start)
    monkeypatch.setattr(Recorder, "stop", stop)
    try:
        flow.start_region(QRect(40, 40, 320, 200))
        bar = flow.bar
        assert bar.start.isVisible() and bar.start.icon_name == "record"
        bar.start.click()
        start.assert_called_once()
        assert not bar.start.isVisible() and bar.stop.isVisible() and bar.pause.isVisible()
        bar.pause.click()
        assert flow.recorder.paused and bar.pause.text() == "继续"
        bar.pause.click()
        assert not flow.recorder.paused and bar.pause.text() == "暂停"
        bar.stop.click()
        stop.assert_called_once()
        assert flow.bar is None and not flow.timer.isActive()
        keys.release.assert_called_once_with(keys.register_escape.return_value)
        flow.recorder.finished.emit()
        assert flow.idle and flow.folder is None
    finally:
        flow.cancel()


def test_record_esc_dismisses_popup_then_modal_then_cancels(qapp, monkeypatch):
    keys = Mock()
    flow = RecordFlow(qapp, keys)
    monkeypatch.setattr("record.flow.exclude", lambda _: None)
    dialog = QDialog()
    menu = QMenu()
    menu.addAction("设置")
    try:
        flow.start_region(QRect(40, 40, 320, 200))
        escape = keys.register_escape.call_args.args[0]
        dialog.open()
        menu.popup(dialog.pos())
        escape()
        assert not menu.isVisible() and dialog.isVisible() and not flow.idle
        escape()
        assert not dialog.isVisible() and not flow.idle
        escape()
        assert flow.idle
        keys.release.assert_called_once_with(keys.register_escape.return_value)
    finally:
        menu.close()
        dialog.close()
        flow.cancel()


@pytest.mark.parametrize("old", ["Alt+4", "Alt+Num+4"])
def test_record_defers_to_existing_shortcut_and_rollback(tmp_path, old):
    settings = QSettings(str(tmp_path / "keys.ini"), QSettings.IniFormat)
    settings.setValue("hotkey/pin", old)
    manager, tray = Mock(), Mock()
    shortcuts = {}
    callbacks = {key: Mock() for key in HOTKEY_DEFAULTS}

    def register(text, callback, **kwargs):
        key = parse_hotkey(text)
        assert key not in shortcuts
        shortcuts[key] = callback
        return key

    manager.register.side_effect = register
    manager.set_callback.side_effect = shortcuts.__setitem__
    manager.release.side_effect = shortcuts.pop
    apply, _ = _bind_hotkeys(manager, callbacks, settings, tray)
    key = parse_hotkey("Alt+4")
    assert shortcuts[key] is callbacks["pin"]
    tray.set_hotkey.assert_any_call("record", "")
    rollback = apply.snapshot()
    assert not apply(HOTKEY_DEFAULTS)
    assert shortcuts[key] is callbacks["record"]
    tray.set_hotkey.assert_any_call("record", "Alt+4")
    assert not rollback()
    assert shortcuts[key] is callbacks["pin"]
    assert settings.value("hotkey/pin") == old


@pytest.mark.parametrize("ext", [".gif", ".mp4"])
def test_record_copy_and_save(recording, qapp, tmp_path, monkeypatch, ext):
    toast = Mock()
    monkeypatch.setattr("record.preview.show_toast", toast)
    monkeypatch.setattr("record.preview.frames", lambda _: (x for x in ()))
    monkeypatch.setattr("record.gif_writer.frames", lambda _: (
        (i * 1000000, 1000000, (2, 2), bytes([i * 255]) * 16) for i in range(2)))
    flow = recording
    region = QRect(40, 40, 320, 200)
    flow.start_region(region)
    flow.begin()
    flow.path.write_bytes(b"video")
    flow.recorder.duration = 1
    flow.stop()
    flow.recorder.finished.emit()
    preview = flow.preview
    preview.timer.stop()
    if ext == ".gif":
        preview.gif.click()
    preview.copy.click()
    if ext == ".gif":
        assert preview.job.wait(5000)
        qapp.processEvents()
    source = flow.path.with_suffix(ext)
    clipboard = qapp.clipboard()
    try:
        mime = clipboard.mimeData()
        assert mime.urls() == [QUrl.fromLocalFile(str(source))]
        effect = 'application/x-qt-windows-mime;value="Preferred DropEffect"'
        assert mime.formats() == ["text/uri-list", effect]
        assert mime.data(effect).data() == pack("<I", 1)
        if ext == ".gif":
            with Image.open(mime.urls()[0].toLocalFile()) as image:
                assert image.n_frames == 2 and image.info["loop"] == 0
        toast.assert_called_once()
        target = tmp_path / ("保存 录制" + ext)
        monkeypatch.setattr("record.preview.QFileDialog.getSaveFileName", lambda *_: (str(target), ""))
        preview.save.click()
        preview.dismiss.click()
        qapp.processEvents()
        assert flow.idle and clipboard.mimeData().urls() == [QUrl.fromLocalFile(str(source))]
        assert source.read_bytes() == target.read_bytes() != b""
        flow.start_region(region)
        flow.begin()
        assert not source.parent.exists()
    finally:
        clipboard.clear()


@pytest.mark.parametrize("retry", ["begin", "quit"])
def test_record_copy_cleanup_retries_after_unlock(qapp, monkeypatch, retry):
    class App(QObject):
        aboutToQuit = Signal()

    app = App()
    flow = RecordFlow(app, Mock())
    monkeypatch.setattr("record.flow.exclude", Mock())
    monkeypatch.setattr(Recorder, "start", Mock())
    region = QRect(40, 40, 320, 200)
    folder = TemporaryDirectory()
    source = Path(folder.name) / "录制.mp4"
    source.write_bytes(b"video")
    flow.copied_folders.append(folder)
    try:
        with monkeypatch.context() as locked:
            locked.setattr(folder, "cleanup", Mock(side_effect=PermissionError("文件被占用")))
            flow.start_region(region)
            flow.begin()
            assert flow.recorder and source.exists()
        flow.cancel()
        assert source.exists()
        if retry == "begin":
            flow.start_region(region)
            flow.begin()
        else:
            app.aboutToQuit.emit()
        assert not source.parent.exists()
        assert not flow.copied_folders
    finally:
        flow.cancel()
        folder.cleanup()


def test_record_copy_rejected(qapp, tmp_path, monkeypatch):
    source = tmp_path / "录制.mp4"
    source.write_bytes(b"video")
    clipboard, message, toast = Mock(), Mock(), Mock()
    clipboard.mimeData.return_value = None
    monkeypatch.setattr("record.preview.QApplication", Mock(clipboard=lambda: clipboard))
    monkeypatch.setattr("record.preview.show_message", message)
    monkeypatch.setattr("record.preview.show_toast", toast)
    preview = Preview(source, QRect(0, 0, 320, 200).size(), 1)
    preview.copy.click()
    assert not preview.copied
    toast.assert_not_called()
    message.assert_called_once()
    assert "剪贴板" in message.call_args.args[-1]
    preview.close()


@pytest.mark.parametrize("ext,owned,result", [
    (".gif", True, 0), (".GIF", True, -1), (".gif", False, 0), (".mp4", True, 0),
])
def test_record_windows_flush(qapp, tmp_path, monkeypatch, ext, owned, result):
    path = tmp_path / ("录制 #100%" + ext)
    path.touch()
    clipboard = Mock(wraps=qapp.clipboard())
    clipboard.ownsClipboard.return_value = owned
    app = Mock(clipboard=lambda: clipboard, platformName=lambda: "windows")
    monkeypatch.setattr("record.preview.QApplication", app)
    dll = Mock()
    monkeypatch.setattr(c, "windll", dll, raising=False)
    flush = dll.ole32.OleFlushClipboard
    flush.return_value = result
    try:
        if result or not owned:
            with pytest.raises(OSError, match="剪贴板"):
                copy_file(path)
        else:
            copy_file(path)
        assert flush.call_count == int(owned and ext.lower() == ".gif")
    finally:
        clipboard.clear()


@pytest.mark.skipif(sys.platform != "win32" or not os.getenv("GITHUB_ACTIONS"),
                    reason="仅在 Windows CI 中覆盖系统剪贴板")
def test_native_record_clipboard(tmp_path):
    # 主测试进程使用 offscreen，子进程加载 Windows 平台插件验证原生格式。
    script = r"""
import ctypes as c
from pathlib import Path
from struct import pack, unpack_from
import sys
from PySide6.QtWidgets import QApplication
from record.preview import copy_file

app = QApplication([])
user = c.windll.user32
kernel = c.windll.kernel32
user.GetClipboardData.restype = kernel.GlobalLock.restype = c.c_void_p
kernel.GlobalSize.restype = c.c_size_t

def read(fmt):
    handle = c.c_void_p(user.GetClipboardData(fmt))
    assert handle
    pointer = kernel.GlobalLock(handle)
    assert pointer
    try:
        return c.string_at(pointer, kernel.GlobalSize(handle))
    finally:
        kernel.GlobalUnlock(handle)

for ext in (".gif", ".mp4"):
    path = Path(sys.argv[1]) / ("录制 文件 #100%" + ext)
    path.write_bytes(b"video")
    copy_file(path)
    sequence = user.GetClipboardSequenceNumber()
    assert user.OpenClipboard(None)
    try:
        drop = read(15)  # CF_HDROP
        offset, _, _, _, wide = unpack_from("<IiiII", drop)
        assert offset == 20 and wide == 1
        assert drop[offset:].startswith((str(path) + "\0\0").encode("utf-16-le"))
        assert read(user.RegisterClipboardFormatW("Preferred DropEffect"))[:4] == pack("<I", 1)
        for fmt in (2, 8, 17, "PNG", "HTML Format", "image/gif", "GIF"):
            if isinstance(fmt, str):
                fmt = user.RegisterClipboardFormatW(fmt)
            assert not user.IsClipboardFormatAvailable(fmt)
    finally:
        user.CloseClipboard()
    if ext == ".gif":
        # Blink 在首次读取文件期间检测到序列号变化就会丢弃文件。
        assert user.GetClipboardSequenceNumber() == sequence
    app.clipboard().clear()
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, timeout=30,
                   env={**os.environ, "QT_QPA_PLATFORM": "windows"})


def test_save_failure_preserves_existing_file(tmp_path):
    target = tmp_path / "existing.mp4"
    target.write_bytes(b"keep")
    with pytest.raises(OSError):
        save_file(tmp_path / "missing.mp4", target)
    assert target.read_bytes() == b"keep"


@pytest.mark.parametrize("x, y, flags, expected", [
    (-300, 720, 1, (-6, 111)),   # 左屏起点，热点扣除后由 DIB 裁去左缘
    (299, 849, 1, (593, 240)),   # 右屏最后一个像素
    (-10, 719, 1, None),         # 外接矩形内、采集块之间的空隙
    (300, 700, 1, None),
    (10, 700, 0, None),
    (10, 700, 2, None),
])
def test_cursor_in_physical_parts(qapp, monkeypatch, x, y, flags, expected):
    manager = ScreenManager.instance()
    left, right = Mock(), Mock()
    left.geometry.return_value = QRect(-1200, 0, 800, 960)
    right.geometry.return_value = QRect(0, 0, 1200, 1440)
    monkeypatch.setattr(manager, "screens", (left, right))
    monkeypatch.setattr(manager, "_records", {
        left: (left.geometry(), QRect(-1200, 0, 1200, 1440), 1.5),
        right: (right.geometry(), QRect(0, 0, 1500, 1800), 1.25),
    })
    rect, parts = capture_regions(manager, QRect(-600, 480, 840, 200), None)
    assert parts == [QRect(-300, 720, 300, 300), QRect(0, 600, 300, 250)]
    user, gdi, dc = Mock(), Mock(), Mock()

    def cursor_info(pointer):
        cursor = pointer._obj
        cursor.x, cursor.y, cursor.flags, cursor.handle = x, y, flags, 123
        return True

    def icon_info(handle, pointer):
        icon = pointer._obj
        icon.hot_x, icon.hot_y, icon.mask, icon.color = 6, 9, 456, 789
        return True

    user.GetCursorInfo.side_effect = cursor_info
    user.GetIconInfo.side_effect = icon_info
    _draw_cursor(user, gdi, dc, rect, parts)
    if expected is None:
        user.GetIconInfo.assert_not_called()
        user.DrawIconEx.assert_not_called()
    else:
        user.DrawIconEx.assert_called_once()
        args = user.DrawIconEx.call_args.args
        assert args[:3] == (dc, *expected) and args[3].value == 123
        assert [call.args[0].value for call in gdi.DeleteObject.call_args_list] == [456, 789]


def test_cursor_clip_excludes_gaps():
    gdi, dc = Mock(), Mock()
    gdi.CreateRectRgn.side_effect = [10, 11, 12]
    _clip_parts(gdi, dc, QRect(-300, 600, 600, 420),
                [QRect(-300, 720, 300, 300), QRect(0, 600, 300, 250)])
    assert [call.args for call in gdi.CreateRectRgn.call_args_list] == [
        (0, 0, 0, 0), (0, 120, 300, 420), (300, 0, 600, 250)]
    assert gdi.CombineRgn.call_count == 2 and gdi.SelectClipRgn.call_args.args[1].value == 10
    assert [call.args[0].value for call in gdi.DeleteObject.call_args_list] == [12, 11, 10]


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows 内存设备上下文")
def test_gdi_cursor_on_memory_bitmap():
    # 使用系统箭头和合成位置，离屏 CI 无需移动真实鼠标或读取桌面。
    user, gdi = c.WinDLL("user32"), c.WinDLL("gdi32")
    for fn in (user.LoadCursorW, gdi.CreateCompatibleDC, gdi.CreateDIBSection, gdi.SelectObject):
        fn.restype = c.c_void_p
    arrow = user.LoadCursorW(None, 32512)
    assert arrow

    def cursor_info(pointer):
        cursor = pointer._obj
        cursor.flags, cursor.handle, cursor.x, cursor.y = 1, arrow, 16, 16
        return True

    api = Mock(wraps=user)
    api.GetCursorInfo = cursor_info
    dc = c.c_void_p(gdi.CreateCompatibleDC(None))
    bits = c.c_void_p()
    info = pack("<IiiHH6I", 40, 96, -96, 1, 32, 0, 0, 0, 0, 0, 0)
    bitmap = c.c_void_p(gdi.CreateDIBSection(dc, info, 0, c.byref(bits), None, 0))
    assert dc and bitmap and bits
    old = c.c_void_p(gdi.SelectObject(dc, bitmap))
    try:
        rect, parts = QRect(0, 0, 96, 96), [QRect(0, 0, 24, 96)]
        _clip_parts(gdi, dc, rect, parts)
        c.memset(bits, 128, 96 * 96 * 4)
        _draw_cursor(api, gdi, dc, rect, parts)
        gdi.GdiFlush()
        data = c.string_at(bits, 96 * 96 * 4)
        assert any(value != 128 for value in data)
        assert all(data[(y * 96 + 24) * 4:(y + 1) * 96 * 4] == bytes([128]) * 72 * 4
                   for y in range(96))
    finally:
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


@pytest.fixture
def recording(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("settings.storage.data_directory", lambda: tmp_path)
    monkeypatch.setattr("record.flow.exclude", Mock())
    monkeypatch.setattr(Recorder, "start", Mock())
    flow = RecordFlow(qapp, Mock())
    yield flow
    flow.cancel()
    flow.deleteLater()


def test_cursor_preference_and_single_screen(recording, tmp_path, qapp):
    flow = recording
    flow.start_region(QRect(40, 40, 320, 200))
    bar = flow.bar
    assert bar.cursor_button.isChecked() and bar.cursor_button.toolTip() == "录制鼠标光标：开"
    bar.cursor_button.click()
    assert bar.cursor_button.toolTip() == "录制鼠标光标：关"
    saved = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    assert saved.value("record/capture_cursor", True, type=bool) is False
    flow.cancel()
    flow.start_region(QRect(40, 40, 320, 200))
    bar = flow.bar
    assert not bar.cursor_button.isChecked()
    flow._tick()
    QTest.mousePress(bar.fullscreen, Qt.LeftButton)
    assert not flow.timer.isActive()
    QTest.mouseRelease(bar.fullscreen, Qt.LeftButton)
    assert flow.timer.isActive() and flow.remaining == 3 and bar.clock.text() == "3"
    assert flow.region == ScreenManager.instance().screens[0].geometry() == flow.border.geometry()
    qapp.processEvents()
    QTest.keyClick(bar, Qt.Key_Return)
    assert not flow.recorder.capture_cursor
    assert not bar.fullscreen.isVisible() and not bar.cursor_button.isVisible()


def test_dual_screen_menu_resets_after_choice_and_escape(recording, monkeypatch, qapp):
    manager = ScreenManager.instance()
    primary, second = Mock(), Mock()
    records = {}
    for screen, native, scale in [(primary, QRect(0, 0, 1920, 1080), 1.25),
                                  (second, QRect(-2560, -80, 2560, 1440), 1.5)]:
        logical = QRect(native.topLeft(), native.size() / scale)
        screen.geometry.return_value = screen.availableGeometry.return_value = logical
        records[screen] = logical, native, scale
    monkeypatch.setattr(manager, "screens", (primary, second))
    monkeypatch.setattr(manager, "_records", records)
    shot = DesktopCapture([ScreenFrame(qapp.primaryScreen(), r, QPixmap(r.size()), p.topLeft())
                           for r, p, _ in records.values()])
    monkeypatch.setattr("record.flow.capture_virtual_desktop", lambda: shot)
    flow = recording
    flow.start()
    buttons = flow.picker.findChildren(QPushButton)
    assert [b.text() for b in buttons] == ["屏幕 1（主屏）", "屏幕 2"]
    assert [b.toolTip() for b in buttons] == ["1920 × 1080", "2560 × 1440"]
    buttons[1].click()
    assert flow.selector is None and flow.rect == records[second][1] and flow.remaining == 3
    flow.cancel()
    flow.start_region(QRect(40, 40, 320, 200))
    bar = flow.bar
    flow._tick()
    bar.fullscreen.click()
    menu = bar.screen_menu
    assert menu.isVisible() and not flow.timer.isActive()
    assert [a.text() for a in menu.actions()] == ["屏幕 1（主屏）", "屏幕 2"]
    flow._escape()
    assert flow.timer.isActive() and flow.remaining == 3 and flow.region.width() == 320
    bar.fullscreen.click()
    QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(menu.actions()[1]).center())
    assert flow.region == second.geometry() == flow.border.geometry()
    assert flow.rect == records[second][1] and flow.parts == [flow.rect]
    assert flow.screen.contains(bar.geometry())
    assert flow.timer.isActive() and flow.remaining == 3 and bar.clock.text() == "3"
    bar.fullscreen.click()
    flow.cancel()
    assert not flow.timer.isActive() and not menu.isVisible()


def test_selector_fullscreen_or_drag(recording, monkeypatch):
    screen = ScreenManager.instance().screens[0]
    rect = screen.geometry()
    shot = DesktopCapture([ScreenFrame(screen, rect, QPixmap(rect.size()), QPoint())])
    monkeypatch.setattr("record.flow.capture_virtual_desktop", lambda: shot)
    flow = recording
    flow.start()
    picker = flow.picker
    button = picker.findChild(QPushButton)
    assert picker.isVisible() and button.text() == "录制全屏"
    button.click()
    assert flow.selector is None and not picker.isVisible()
    assert flow.region == rect and flow.remaining == 3 and flow.timer.isActive()
    flow.cancel()
    flow.start()
    picker = flow.picker
    window = flow.selector._windows[0]
    QTest.mousePress(window, Qt.LeftButton, pos=QPoint(10, 100))
    QTest.mouseMove(window, QPoint(220, 230))
    assert not picker.isVisible()
    QTest.mouseRelease(window, Qt.LeftButton, pos=QPoint(220, 230))
    assert flow.region == QRect(10, 100, 211, 131)
    flow.cancel()
    flow.start()
    picker = flow.picker
    flow.cancel()
    assert flow.idle and not picker.isVisible()
