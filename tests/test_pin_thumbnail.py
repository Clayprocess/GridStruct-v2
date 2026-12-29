"""用真实视口事件检查图片贴图折叠、平移和展开。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QContextMenuEvent, QImage, QPainter, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ocr import OCRDocument, OCRResult
from pin import PinWindow
from styles import tokens as T


@pytest.fixture
def pin(qapp):
    source = QPixmap(960, 480)
    source.fill(QColor(T.LIGHT["background"]))
    with QPainter(source) as painter:
        painter.fillRect(0, 0, 120, 90, QColor(T.LIGHT["foreground"]))
    source.setDevicePixelRatio(1.5)
    row = OCRResult(QRect(220, 120, 180, 48), "GridStruct", .99)
    with patch("ui.motion.motion_enabled", return_value=False), patch("ocr.controller._get_service"):
        window = PinWindow(source, OCRDocument([row], source))
        window.move_content_to(QPoint(55, 72))
        window.show()
        qapp.processEvents()
        yield window
        qapp.clipboard().clear()
        window._allow_close = True
        window.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def double_click(view, point, modifier=Qt.ShiftModifier):
    viewport = view.viewport()
    QTest.mouseClick(viewport, Qt.LeftButton, modifier, point)
    QTest.mouseDClick(viewport, Qt.LeftButton, modifier, point)
    QTest.mouseRelease(viewport, Qt.LeftButton, modifier, point)


def scroll(view, delta):
    pos = view.viewport().rect().center()
    event = QWheelEvent(pos, view.viewport().mapToGlobal(pos), QPoint(), QPoint(0, delta),
                        Qt.NoButton, Qt.ShiftModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(view.viewport(), event)


@pytest.mark.parametrize("turns", [0, 1, 2, 3])
def test_pan_drag_and_restore(pin, turns):
    view = pin._content
    pin.zoom(1.1)
    for _ in range(turns):
        QTest.keyClick(view, Qt.Key_2)
    before = pin.geometry(), view.viewportTransform(), pin.state()
    double_click(view, QPoint(8, 8))
    assert pin.isVisible() and pin.width() <= 220 and pin.height() <= 160
    assert "Shift+滚轮" in view.toolTip()
    center = view.viewport().rect().center()
    start = pin.pos()
    QCursor.setPos(view.viewport().mapToGlobal(center))
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=center)
    offset = QPoint(-20, 15)
    QCursor.setPos(view.viewport().mapToGlobal(center + offset))
    QTest.mouseMove(view.viewport(), center + offset)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=center)
    assert pin.pos() == start + offset
    point = view.mapToScene(center)
    scroll(view, -120)
    assert view.mapToScene(center) != point
    assert pin.pos() == start + offset and pin.state() == before[2]
    scroll(view, -12000)
    end = view.mapToScene(center)
    scroll(view, -120)
    assert view.mapToScene(center) == end
    double_click(view, center)
    assert (pin.geometry(), view.viewportTransform(), pin.state()) == before


def test_thumbnail_menu_copy_save_and_lock(pin, qapp, tmp_path):
    view = pin._content
    QTest.keyClick(view, Qt.Key_1)
    expected = pin.image().toImage()
    original = pin.geometry()
    actions = {a.text(): a for a in pin._build_menu().actions()}
    assert "缩放" in actions and "标注" in actions
    actions["折叠为缩略图\tShift+双击"].trigger()
    assert pin.geometry() != original
    scroll(view, -120)
    actions = {a.text(): a for a in pin._build_menu().actions()}
    assert "缩放" not in actions and "标注" not in actions
    assert actions["复制图片"].shortcut().toString() == "Ctrl+C"
    assert actions["保存为文件"].shortcut().toString() == "Ctrl+S"
    QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
    assert qapp.clipboard().image() == expected
    path = str(tmp_path / "pin.png")
    with patch("pin.window.QFileDialog.getSaveFileName", return_value=(path, "PNG (*.png)")):
        QTest.keyClick(view, Qt.Key_S, Qt.ControlModifier)
    assert QImage(path).convertToFormat(expected.format()) == expected
    actions["展开原图\tShift+双击"].trigger()
    assert pin.geometry() == original
    pin.set_locked(True)
    double_click(view, QPoint(4, 4))
    assert pin.geometry() == original and pin.isVisible()
    assert not next(a for a in pin._build_menu().actions() if a.text().startswith("折叠")).isEnabled()


def test_double_click_text_and_blank(pin, qapp):
    view = pin._content
    row, = pin._text_layer.childItems()
    center = row.sceneBoundingRect().center()
    qapp.clipboard().setText("unchanged")
    double_click(view, view.mapFromScene(center))
    assert pin.width() <= 220 and qapp.clipboard().text() == "unchanged"
    scroll(view, -120)
    for _ in range(2):
        point = view.mapFromScene(center)
        assert view.itemAt(point) is row
        double_click(view, point, Qt.NoModifier)
        assert qapp.clipboard().text() == "GridStruct" and pin.isVisible()
        qapp.clipboard().clear()
        double_click(view, point)
    double_click(view, QPoint(4, 4), Qt.NoModifier)
    assert not pin.isVisible()


def test_context_menu_on_text(pin, qapp):
    view = pin._content
    row, = pin._text_layer.childItems()
    original = pin.geometry()
    for label in ("折叠为缩略图", "展开原图"):
        point = view.mapFromScene(row.sceneBoundingRect().center())
        texts = []

        def choose():
            menu = qapp.activePopupWidget()
            for action in menu.actions():
                texts.append(action.text())
                if action.text().startswith(label):
                    action.trigger()
            menu.close()

        QTimer.singleShot(0, choose)
        event = QContextMenuEvent(QContextMenuEvent.Mouse, point, view.viewport().mapToGlobal(point))
        qapp.sendEvent(view.viewport(), event)
        assert f"{label}\tShift+双击" in texts
    assert pin.geometry() == original
    double_click(view, QPoint(4, 4), Qt.NoModifier)
    assert not pin.isVisible()


def test_cards_use_free_corner_and_release_drag(pin, qapp):
    view = pin._content
    screen = qapp.primaryScreen()
    bounds = screen.availableGeometry()
    double_click(view, QPoint(5, 5))
    assert pin.geometry().topRight() == bounds.topRight()
    other = PinWindow(pin.image())
    try:
        other.show()
        double_click(other._content, QPoint(5, 5))
        assert bounds.contains(other.geometry()) and not pin.geometry().intersects(other.geometry())
        QTest.mousePress(view.viewport(), Qt.LeftButton, pos=QPoint(4, 4))
        next(a for a in pin._build_menu().actions() if a.text().startswith("展开")).trigger()
        origin = pin.pos()
        QTest.mouseMove(view.viewport(), QPoint(35, 30))
        QTest.mouseRelease(view.viewport(), Qt.LeftButton)
        assert pin.pos() == origin
    finally:
        other._allow_close = True
        other.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    assert screen.availableGeometry() == bounds
