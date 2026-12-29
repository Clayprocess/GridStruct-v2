"""用独立的 Qt 平台实例复现 Windows 混合缩放桌面的 384 DIP 屏缝。"""

import json
import os
from math import ceil
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ocr import OCRDocument, OCRResult
from pin import PinWindow
from styles import tokens as T
from ui import show_toast


def test_mixed_dpi(tmp_path):
    screens = [
        dict(name="left", x=0, y=0, width=1920, height=1200, logicalDpi=96, logicalBaseDpi=96),
        dict(name="right", x=1920, y=0, width=2560, height=1440, logicalDpi=96, logicalBaseDpi=96),
    ]
    (tmp_path / "screens.json").write_text(json.dumps({"screens": screens}))
    script = Path(__file__).resolve()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen:configfile=screens.json",
               QT_SCALE_FACTOR="1", QT_SCREEN_SCALE_FACTORS="1.25;1",
               PYTHONPATH=str(script.parents[1]))
    subprocess.run([sys.executable, str(script)], env=env, cwd=tmp_path, check=True, timeout=45)


def content_size(dpr):
    return QSize(ceil(500 / dpr), ceil(300 / dpr))


def outer_size(dpr):
    return content_size(dpr) + QSize(14, 14)


def pointer_offset(pin, cursor, screen):
    area = screen.geometry()
    dpr = screen.devicePixelRatio()
    pixel = QPointF(area.topLeft()) + (QPointF(cursor) - QPointF(area.topLeft())) * dpr
    target = pin.windowHandle().screen()
    target_area = target.geometry()
    target_dpr = target.devicePixelRatio()
    outer = QPointF(target_area.topLeft()) + (QPointF(pin.pos()) - QPointF(target_area.topLeft())) * target_dpr
    content = outer + QPointF(7 * target_dpr, 7 * target_dpr)
    return pixel - content


def check_desktop():
    app = QApplication([])
    left, right = app.screens()
    assert left.geometry() == QRect(0, 0, 1536, 960) and left.devicePixelRatio() == 1.25
    assert right.geometry() == QRect(1920, 0, 2560, 1440) and right.devicePixelRatio() == 1
    source = QPixmap(500, 300)
    source.fill(T.LIGHT["background"])
    with QPainter(source) as painter:
        painter.fillRect(100, 50, 200, 50, QColor(T.LIGHT["foreground"]))
    source.setDevicePixelRatio(1.25)
    row = OCRResult(QRect(80, 40, 160, 40), "GridStruct", .99,
                    polygon=((100, 50), (300, 50), (300, 100), (100, 100)))
    pin = PinWindow(source, OCRDocument([row], source))
    pin.move(100, 200)
    pin.show()
    check_drag(app, pin)
    for modifiers in (Qt.NoModifier, Qt.AltModifier):
        check_seam_drag(app, pin, modifiers, QPoint(100, 200))
    # 窗口已经属于右屏，抓取点仍在左屏，整数全局坐标往返会损失一个像素。
    check_seam_drag(app, pin, Qt.NoModifier, QPoint(1840, 226))
    check_center_crossing(app, pin)
    check_close_and_selection(app, pin, right)
    check_zoom_and_restore(app, pin, source)


def check_drag(app, pin):
    handle = pin.windowHandle()
    changes = []
    handle.screenChanged.connect(lambda screen: changes.append(screen.name()))
    view = pin._content
    item, = pin._text_layer.childItems()
    viewport = view.viewport()
    toast = show_toast("已识别 1 处文字", anchor=pin, duration=0)
    grab = QPoint(20, 20)
    QTest.mousePress(viewport, Qt.LeftButton, pos=grab)
    # 换屏只改变逻辑尺寸，内容物理像素保持 500 × 300，视图变换按 base dpr / 屏幕 dpr 换算。
    for x in (1330, 2200, 100, 1280, 2200, 100, 1214, 2200, 100, *range(1467, 1474), 2200, 1700, 100, 1924):
        cursor = QPoint(x + 27, 227)
        app.sendEvent(viewport, QMouseEvent(QEvent.MouseMove, viewport.mapFromGlobal(cursor), cursor,
                                            Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        app.processEvents()
        dpr = handle.screen().devicePixelRatio()
        expected = outer_size(dpr)
        content = content_size(dpr)
        assert pin.size() == handle.size() == expected, (x, dpr, pin.size(), handle.size())
        assert view.geometry() == QRect(7, 7, content.width(), content.height())
        assert view.viewport().rect() == QRect(0, 0, content.width(), content.height())
        assert view.itemAt(QPoint(round(200 / dpr), round(75 / dpr))) is item
        mapped = view.viewportTransform().mapRect(item.sceneBoundingRect()).toRect()
        assert mapped == QRect(
            ceil(100 / dpr), ceil(50 / dpr), ceil(200 / dpr), ceil(50 / dpr)), (x, dpr, mapped, item.sceneBoundingRect(), view.transform())
        assert toast.size() == toast.sizeHint()
        assert toast.isVisible() and handle.screen().availableGeometry().contains(toast.geometry())
        assert toast.y() == pin.y() + expected.height() - 7 + T.SPACE_2
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=grab)
    assert pin.pos() == QPoint(1920, 195), pin.pos()
    toast.close()
    assert changes.count("left") >= 3 and changes.count("right") >= 3

    # 绕开手动拖动的落屏计算，直接让 Qt 把原生窗口移到右屏。
    pin.move(100, 200)
    app.processEvents()
    pin.move(2300, 200)
    app.processEvents()
    assert handle.screen().name() == "right"
    assert pin.size() == handle.size() == outer_size(1), (pin.size(), handle.size())

    # 平台尺寸已变，QWidget 尚未收到 Resize 时先到达 DPI 通知。
    handle.resize(QSize(518, 318))
    app.sendEvent(pin, QEvent(QEvent.DevicePixelRatioChange))
    assert pin.size() == handle.size() == outer_size(1), (pin.size(), handle.size())
    app.processEvents()
    for size in (QSize(518, 318), QSize(810, 498)):
        handle.resize(size)
        app.processEvents()
        assert pin.size() == handle.size() == outer_size(handle.screen().devicePixelRatio())
    # 反向切屏后，518 × 318 可能恰好等于 Qt 上次记录的尺寸，不再发 QWidget Resize。
    pin.move(2300, 200)
    app.processEvents()
    pin.move(100, 200)
    app.processEvents()
    handle.resize(QSize(518, 318))
    for _ in range(8):
        app.processEvents()
        assert pin.size() == handle.size() == outer_size(handle.screen().devicePixelRatio()), (pin.size(), handle.size())


def check_seam_drag(app, pin, modifiers, start):
    pin.move(start)
    app.processEvents()
    handle = pin.windowHandle()
    viewport = pin._content.viewport()
    grab = QPoint(20, 20)
    positions = []
    with patch.object(handle, "startSystemMove", return_value=False) as move:
        QTest.mousePress(viewport, Qt.LeftButton, modifiers, grab)
        cursor = viewport.mapToGlobal(grab)
        screen = QGuiApplication.screenAt(cursor)
        initial = pointer_offset(pin, cursor, screen)
        for x in (1533, 1534) * 4:
            cursor = QPoint(x, 227)
            screen = QGuiApplication.screenAt(cursor)
            app.sendEvent(viewport, QMouseEvent(QEvent.MouseMove, viewport.mapFromGlobal(cursor), cursor,
                                                Qt.NoButton, Qt.LeftButton, modifiers))
            for _ in range(8):
                app.processEvents()
                dpr = handle.screen().devicePixelRatio()
                assert pin.size() == handle.size() == outer_size(dpr), (x, dpr, pin.size(), handle.size())
                offset = pointer_offset(pin, cursor, screen)
                assert abs(offset.x() - initial.x()) <= 1.5 and abs(offset.y() - initial.y()) <= 1.5, (
                    modifiers, x, pin.pos(), offset, initial)
            positions.append(pin.pos())
        app.sendEvent(viewport, QMouseEvent(QEvent.MouseButtonRelease, viewport.mapFromGlobal(cursor), cursor,
                                            Qt.LeftButton, Qt.NoButton, modifiers))
        for _ in range(8):
            app.processEvents()
            dpr = handle.screen().devicePixelRatio()
            assert pin.size() == handle.size() == outer_size(dpr)
        assert move.called == (modifiers == Qt.NoModifier)
    expected = ([QPoint(1889, 257), QPoint(1891, 257)] * 4 if start == QPoint(1840, 226)
                else [QPoint(1884, 252), QPoint(1886, 252)] * 4)
    assert positions == expected, (modifiers, start, positions)
    assert pin.pos() == handle.position() == positions[-1]


def check_center_crossing(app, pin):
    # 抓取点尚在左屏，窗口中心先过界。来回扫过两种缩放下的中心临界位置。
    pin.move(100, 200)
    app.processEvents()
    handle = pin.windowHandle()
    viewport = pin._content.viewport()
    grab = QPoint(20, 20)
    with patch.object(handle, "startSystemMove", return_value=False):
        QTest.mousePress(viewport, Qt.LeftButton, pos=grab)
        for xs in (range(1354, 1396), range(1395, 1353, -1)):
            offsets = []
            for x in xs:
                cursor = QPoint(x, 227)
                screen = QGuiApplication.screenAt(cursor)
                app.sendEvent(viewport, QMouseEvent(QEvent.MouseMove, viewport.mapFromGlobal(cursor), cursor,
                                                    Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
                app.processEvents()
                dpr = handle.screen().devicePixelRatio()
                assert pin.size() == handle.size() == outer_size(dpr), (x, dpr, pin.size(), handle.size())
                offsets.append(pointer_offset(pin, cursor, screen))
            # 跨中心临界点时抓取点的物理偏移不能跳变或回弹。
            assert all(abs(offset.x() - offsets[0].x()) <= 1.5 and abs(offset.y() - offsets[0].y()) <= 1.5
                       for offset in offsets), (xs[0], [(round(o.x(), 2), round(o.y(), 2)) for o in offsets])
        QTest.mouseRelease(viewport, Qt.LeftButton, pos=grab)


def check_close_and_selection(app, pin, right):
    handle = pin.windowHandle()
    view = pin._content
    viewport = view.viewport()
    pin.move(2200, 200)
    app.processEvents()
    dialogs = []

    def cancel():
        dialog = app.activeModalWidget()
        dialogs.append(dialog.geometry())
        dialog.reject()

    QTimer.singleShot(0, cancel)
    QTest.keyClick(pin, Qt.Key_Escape)
    assert pin.isVisible() and right.availableGeometry().contains(dialogs[0])
    assert dialogs[0].center() == pin.geometry().center(), (dialogs[0], pin.geometry())
    before = viewport.grab().toImage()
    assert before.pixelColor(160, 60) == QColor(T.LIGHT["foreground"])
    with patch.object(handle, "startSystemMove", return_value=True) as move:
        QTest.mousePress(viewport, Qt.LeftButton, pos=QPoint(105, 60))
        QTest.mouseMove(viewport, QPoint(290, 60))
        QTest.mouseRelease(viewport, Qt.LeftButton, pos=QPoint(290, 60))
        assert view.selected_text() and not move.called
        selected = viewport.grab().toImage()
        assert before.pixelColor(160, 60) != selected.pixelColor(160, 60)
        assert before.pixelColor(160, 120) == selected.pixelColor(160, 120)
        QTest.mouseDClick(viewport, Qt.LeftButton, pos=QPoint(160, 60))
        QTest.mouseRelease(viewport, Qt.LeftButton, pos=QPoint(160, 60))
        assert app.clipboard().text() == "GridStruct" and pin.isVisible()


def check_zoom_and_restore(app, pin, source):
    view = pin._content
    item, = pin._text_layer.childItems()
    viewport = view.viewport()
    grab = QPoint(20, 20)
    app.sendEvent(viewport, QWheelEvent(grab, viewport.mapToGlobal(grab), QPoint(), QPoint(0, 60),
                                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    QTest.keyClick(view, Qt.Key_2)
    assert pin.state()["scale"] == 1.1 ** .5 and pin.state()["rotation"] == 90
    assert view.itemAt(view.mapFromScene(item.sceneBoundingRect().center())) is item
    pin.move(100, 200)
    app.processEvents()
    # 半格滚轮缩放后，旋转内容为 251.71 × 419.52 DIP，分别向上取整。
    assert pin.size() == QSize(266, 434)
    assert view.itemAt(view.mapFromScene(item.sceneBoundingRect().center())) is item
    state = pin.state()
    restored = PinWindow(source)
    restored.restore_state(state)
    restored.show()
    assert restored.geometry() == pin.geometry() and restored.state()["dpr"] == 1.25
    restored._allow_close = True
    restored.close()
    QTest.keyClick(view, Qt.Key_1)
    QTest.mouseClick(viewport, Qt.LeftButton, pos=grab)
    QTest.mouseDClick(viewport, Qt.LeftButton, pos=grab)
    assert not pin.isVisible()


if __name__ == "__main__":
    with patch("ui.motion.motion_enabled", return_value=False), patch("ocr.controller._get_service"):
        check_desktop()
