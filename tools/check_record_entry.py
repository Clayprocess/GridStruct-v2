"""可见桌面验证 Alt+4、托盘、截图工具条和 Shift+R 的选区交接。"""
import ctypes
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import initialize_dpi_awareness

initialize_dpi_awareness()

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from capture import ScreenshotFlow
from record import RecordFlow
from styles import apply_theme
from tray import GlobalHotkey, create_tray


def drag(selector):
    window = selector._windows[0]
    QTest.qWait(180)
    QTest.mousePress(window, Qt.LeftButton, Qt.AltModifier, QPoint(200, 200))
    QTest.mouseMove(window, QPoint(499, 399))
    QTest.mouseRelease(window, Qt.LeftButton, Qt.AltModifier, QPoint(499, 399))
    QTest.qWait(180)


def check(app):
    keys = GlobalHotkey(app)
    shot = ScreenshotFlow(app, hotkeys=keys)
    flow = app.record_flow = RecordFlow(app, keys)
    tray = create_tray(app, {"record": flow.start})
    try:
        hid = keys.register("Alt+4", flow.start, warn=False, no_repeat=True)
        assert hid
        tray.set_hotkey("record", "Alt+4")
        assert ctypes.windll.user32.PostThreadMessageW(
            ctypes.windll.kernel32.GetCurrentThreadId(), 0x312, hid, 0)
        QTest.qWait(200)
        drag(flow.selector)
        assert flow.rect.size().toTuple() == (450, 300)
        flow.bar.cancel.click()
        assert flow.idle
        tray.contextMenu().actions()[0].trigger()
        assert flow.selector
        flow.cancel()
        for key in (True, False):
            shot.start()
            drag(shot._win)
            button = shot._panel._buttons["record"]
            assert button.isVisible() and button.toolTip() == "录制区域 (Shift+R)"
            if key:
                QTest.keyClick(shot._win._windows[0], Qt.Key_R, Qt.ShiftModifier)
            else:
                QTest.mouseClick(button, Qt.LeftButton)
            assert shot.idle and flow.bar and flow.rect.size().toTuple() == (450, 300)
            flow.bar.close()
            assert flow.idle and list(keys._callbacks) == [hid]
        shot.start()
        drag(shot._win)
        row = shot._panel._button_row
        origin = row.mapToGlobal(QPoint())
        shot._panel._buttons["geo"].click()
        current = shot._ann._toolbar._button_row.mapToGlobal(QPoint())
        assert current == origin, (origin, current)
    finally:
        shot.cancel()
        flow.cancel()
        keys.unregister()
        # 进入标注会启动 OCR 线程，此脚本没有运行 app.exec()，需要显式触发应用退出清理。
        app.aboutToQuit.emit()
    print("PASS Alt+4 WM_HOTKEY, tray, Shift+R, toolbar, 150% physical crop, close, handoff", origin, current)


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        check(app)
