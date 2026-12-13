"""框选和标注时把焦点留在画布，验证第一次悬停就能显示工具提示。"""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtGui import QCursor, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolTip

from capture import DesktopCapture, ScreenFrame, ScreenshotFlow
from styles import apply_theme
from styles import tokens as T


def first_hover(editor, panel, group):
    QCursor.setPos(editor.screen().availableGeometry().bottomRight() - QPoint(2, 2))
    QTest.qWait(T.MOTION_BASE + 50)
    editor.activateWindow()
    assert QTest.qWaitForWindowActive(editor, 3000), "截图窗口未激活"
    assert QApplication.activeWindow() is editor
    assert not QToolTip.isVisible()
    button = panel._buttons[group]
    location = button.mapToGlobal(button.rect().center())
    hit = QApplication.widgetAt(location)
    assert hit is button, f"按钮在 {location} 被遮挡：{hit}"
    # Windows runner 可能不投递 SetCursorPos 产生的消息；向窗口投递移动，再由 Qt 命中按钮并计时。
    QCursor.setPos(location)
    # 离屏高 DPI 下 setPos 另投递一次物理坐标移动。先派发它，再由 QTest 发送目标窗口的逻辑坐标。
    QApplication.processEvents()
    QTest.mouseMove(panel.windowHandle(), panel.mapFromGlobal(location))
    deadline = monotonic() + 4
    while not QToolTip.isVisible() and monotonic() < deadline:
        QTest.qWait(40)
    assert QToolTip.isVisible() and QToolTip.text() == button.toolTip(), (
        button.toolTip(), QToolTip.text(), button.underMouse(), QCursor.pos(), location)
    assert QApplication.activeWindow() is editor, "工具提示抢走了画布焦点"


def check_fast_handoff(app, screen):
    area = screen.availableGeometry()
    pixels = QPixmap(area.size())
    pixels.fill()
    capture = DesktopCapture([ScreenFrame(screen, area, pixels, area.topLeft())])
    region = QRect(area.center().x() - 160, area.bottom() - 160, 320, 150)
    for animate in (True, False):
        with patch("capture.flow.capture_virtual_desktop", return_value=capture), \
                patch("ui.motion.motion_enabled", return_value=animate):
            flow = ScreenshotFlow(app)
            try:
                flow.start()
                flow._win._set_selection(region)
                panel = flow._panel
                if not animate:
                    panel.set_manual_position(area.topLeft() + QPoint(20, 90))
                    panel.set_position_near(panel._near)
                origin = panel._button_row.mapToGlobal(QPoint())
                panel._buttons["geo"].click()
                toolbar = flow._ann._toolbar
                assert toolbar.windowOpacity() == 1 and toolbar._button_row.mapToGlobal(QPoint()) == origin
                flow._ann._position_toolbar()
                if animate:
                    mask = toolbar._options.mask()
                    assert not mask.isEmpty() and not mask.intersects(toolbar._options.rect())
                    toolbar._slide.setCurrentTime(toolbar._slide.duration() // 2)
                    assert toolbar._options.mask().intersects(toolbar._options.rect())
                    toolbar._slide.setCurrentTime(toolbar._slide.duration())
                assert toolbar._options.mask().isEmpty()
                assert toolbar._button_row.mapToGlobal(QPoint()) == origin
            finally:
                flow.cancel()
                app.processEvents()


def main():
    app = QApplication([])
    apply_theme(app, "light")
    screen = app.primaryScreen()
    frame = QRect(screen.availableGeometry().topLeft() + QPoint(20, 20), QSize(520, 210))
    pixels = QPixmap(frame.size())
    pixels.fill()
    capture = DesktopCapture([ScreenFrame(screen, frame, pixels, frame.topLeft())])
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)):
        (Path(folder) / "settings.ini").touch()
        with patch("capture.flow.capture_virtual_desktop", return_value=capture):
            flow = ScreenshotFlow(app)
            try:
                check_fast_handoff(app, screen)
                flow.start()
                overlay = flow._win
                overlay._set_selection(QRect(frame.topLeft() + QPoint(90, 55), QSize(320, 150)))
                assert flow._panel._buttons["longshot"].toolTip() == "长截图 (Shift+L)"
                hints = overlay._windows[0].loupe._hints
                assert "C 复制颜色" in hints and "Ctrl+C 复制截图" in hints
                first_hover(overlay._windows[0], flow._panel, "geo")
                print(f"PASS first hover during selection ({app.platformName()})", flush=True)
                QToolTip.hideText()
                origin = flow._panel._button_row.mapToGlobal(QPoint())
                flow._panel._buttons["geo"].click()
                toolbar = flow._ann._toolbar
                for delay in (0, 20, 60, T.MOTION_BASE):
                    if delay:
                        QTest.qWait(delay)
                    assert toolbar.isVisible() and toolbar.windowOpacity() == 1
                    assert toolbar._button_row.mapToGlobal(QPoint()) == origin
                    assert toolbar._options.isVisible()
                assert toolbar._options.mask().isEmpty()
                first_hover(flow._ann, flow._ann._toolbar, "lines")
                assert "Ctrl+Alt+L" not in flow._ann._toolbar._buttons["longshot"].toolTip()
                print(f"PASS first hover during annotation ({app.platformName()})", flush=True)
            finally:
                flow.cancel()
                app.aboutToQuit.emit()


if __name__ == "__main__":
    main()
