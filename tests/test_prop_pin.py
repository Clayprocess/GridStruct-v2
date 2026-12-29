"""贴图的方向、外框、跨行选段与取消菜单后的复制目标。"""

from contextlib import contextmanager
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st
import pytest
from PySide6.QtCore import QEvent, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from ocr import OCRDocument, OCRResult
from pin import PinWindow
from styles import tokens as T


@contextmanager
def opened_pin(source, document=None):
    with patch("ui.motion.motion_enabled", return_value=False):
        # 使用现成识别结果，不启动随应用常驻的 OCR 线程。
        with patch("ocr.controller._get_service"):
            pin = PinWindow(source, document)
        try:
            pin.show()
            QApplication.processEvents()
            yield pin
        finally:
            QApplication.clipboard().clear()
            pin._allow_close = True
            pin.close()
            pin.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            QApplication.processEvents()


def check_view(pin, source, angle, scale):
    view = pin._content
    assert pin._rotation == angle
    assert pin._scale == pytest.approx(scale)
    width, height = source.width(), source.height()
    if angle in (90, 270):
        width, height = height, width
    image = pin.image().toImage()
    assert image.size().toTuple() == (width, height)
    # 原图唯一的深色角沿顺时针移动，四次旋转后应逐像素回到原图。
    rect = image.rect()
    corners = [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]
    assert image.pixelColor(corners[angle // 90]) == QColor(T.LIGHT["foreground"])
    if angle == 0:
        assert image == source.toImage()
    transform = view.viewportTransform()
    mapped = transform.mapRect(view.scene().sceneRect())
    d = pin.devicePixelRatioF()
    assert view.viewport().rect().contains(mapped.toAlignedRect())
    assert pin._placement.layout.content.size == (int(width * scale + .5), int(height * scale + .5))
    for extent, pixels, actual in ((mapped.width(), width, view.viewport().width()),
                                   (mapped.height(), height, view.viewport().height())):
        assert extent * d == pytest.approx(pixels * scale)
        assert abs((actual * d - 14) - pixels * scale) <= d / 2 + .5
    assert abs(mapped.left() * d - 7) <= .5 + 1e-6
    assert abs(mapped.top() * d - 7) <= .5 + 1e-6
    inverse, ok = transform.inverted()
    assert ok
    for x, y in ((0, 0), (source.width(), 0), (0, source.height()), (source.width(), source.height())):
        point = QPointF(x, y) / source.devicePixelRatio()
        local = transform.map(point)
        assert (inverse.map(local) - point).manhattanLength() < 1e-6
        if scale == 1:
            pixel = local * d
            assert (pixel - pixel.toPoint()).manhattanLength() < 1e-6
            assert pixel.x() == pytest.approx(7) or pixel.x() == pytest.approx(width + 7)
            assert pixel.y() == pytest.approx(7) or pixel.y() == pytest.approx(height + 7)


@settings(max_examples=22)
@given(w=st.integers(55, 185), h=st.integers(33, 137),
       dpr=st.sampled_from([1, 1.25, 1.5, 1.75, 2]), percent=st.integers(25, 400),
       turns=st.lists(st.sampled_from([-90, 90]), min_size=1, max_size=8))
@example(w=216, h=126, dpr=1.25, percent=110, turns=[-90, 90, 90])
@example(w=263, h=121, dpr=1.5, percent=125, turns=[90, 90, 90, 90])
def test_rotation_and_fractional_viewport(qapp, w, h, dpr, percent, turns):
    source = QPixmap(w, h)
    source.fill(QColor(T.LIGHT["background"]))
    with QPainter(source) as painter:
        painter.fillRect(0, 0, 5, 3, QColor(T.LIGHT["foreground"]))
    source.setDevicePixelRatio(dpr)
    with opened_pin(source) as pin:
        view = pin._content
        scale = percent / 100
        pin.zoom(scale)
        angle = 0
        check_view(pin, source, angle, scale)
        for turn in [turns[0]] * 4 + turns:
            QTest.keyClick(view, Qt.Key_1 if turn < 0 else Qt.Key_2)
            angle = (angle + turn) % 360
            check_view(pin, source, angle, scale)

        pin.set_locked(True)
        before = pin.geometry()
        for key, modifier in ((Qt.Key_1, Qt.NoModifier), (Qt.Key_2, Qt.NoModifier),
                              (Qt.Key_Plus, Qt.ControlModifier), (Qt.Key_0, Qt.ControlModifier)):
            QTest.keyClick(view, key, modifier)
            check_view(pin, source, angle, scale)
        QTest.mouseDClick(view.viewport(), Qt.LeftButton)
        assert pin.isVisible() and not pin._closing and pin.geometry() == before
        pin.set_locked(False)
        QTest.keyClick(view, Qt.Key_0, Qt.ControlModifier)
        check_view(pin, source, 0, 1)


def cancel_menu(viewport, point):
    opened = []

    def escape():
        menu = QApplication.activePopupWidget()
        if isinstance(menu, QMenu):
            opened.append(menu.isVisible())
            QTest.keyClick(menu, Qt.Key_Escape)

    QTest.mouseClick(viewport, Qt.RightButton, pos=point)
    QTimer.singleShot(0, escape)
    event = QContextMenuEvent(QContextMenuEvent.Mouse, point, viewport.mapToGlobal(point))
    QApplication.sendEvent(viewport, event)
    assert opened == [True] and QApplication.activePopupWidget() is None


@settings(max_examples=20)
@given(quarter=st.integers(0, 3), dpr=st.sampled_from([1, 1.25, 1.5, 2]),
       zoom=st.sampled_from([1, 1.25, 1.5, 2]), start=st.integers(1, 3), end=st.integers(4, 6),
       width=st.integers(76, 121), single=st.booleans())
@example(quarter=0, dpr=1, zoom=1, start=1, end=5, width=96, single=True)  # #100
@example(quarter=1, dpr=1.5, zoom=1.5, start=2, end=5, width=96, single=False)  # #106
def test_drag_and_cancel_menu(qapp, quarter, dpr, zoom, start, end, width, single):
    source = QPixmap(round(176 * dpr), round(108 * dpr))
    source.fill(QColor(T.PAPER_BACKGROUND))
    source.setDevicePixelRatio(dpr)
    rows = [OCRResult(QRect(10, 8, width, 16), "1234567", .99),
            OCRResult(QRect(10, 32, 40, 16), "甲", .99),
            OCRResult(QRect(58, 32, 45, 16), "乙", .99),
            OCRResult(QRect(10, 72, 98, 16), "7654321", .99)]
    with opened_pin(source, OCRDocument(rows[::-1], source)) as pin:
        pin.zoom(zoom)
        view = pin._content
        for _ in range(quarter):
            QTest.keyClick(view, Qt.Key_2)
        viewport = view.viewport()
        a = view.mapFromScene(10 + width * start / 7, 16)
        b = view.mapFromScene(10 + width * end / 7, 16) if single else view.mapFromScene(10 + 14 * end, 80)
        blank = view.mapFromScene(155, 95)
        expected = rows[0].text[start:end] if single else (
            rows[0].text[start:] + "\n甲 乙\n" + rows[-1].text[:end])
        for first, last in ((a, b), (b, a)):
            QTest.mousePress(viewport, Qt.LeftButton, pos=first)
            if not single:
                QTest.mouseMove(viewport, view.mapFromScene(140, 51))
                partial = rows[0].text[start:] + "\n甲 乙" if first == a else rows[-1].text[:end]
                assert view.selected_text() == partial
            QTest.mouseMove(viewport, last)
            QTest.mouseRelease(viewport, Qt.LeftButton, pos=last)
            assert view.selected_text() == expected

        clipboard = qapp.clipboard()
        for point in (blank, view.mapFromScene(30, 40)):
            clipboard.setText("未复制")
            cancel_menu(viewport, point)
            assert view.selected_text() == expected and clipboard.text() == "未复制"
            QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
            assert clipboard.text() == expected and not clipboard.mimeData().hasImage()
        QTest.mouseClick(viewport, Qt.LeftButton, pos=blank)
        assert not view.selected_text()
        QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
        assert clipboard.mimeData().hasImage() and not clipboard.mimeData().hasText()
        assert clipboard.image() == pin.image().toImage()
