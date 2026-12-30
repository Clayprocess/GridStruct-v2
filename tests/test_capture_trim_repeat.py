"""按 Qt 的按下、松开、双击、松开顺序验证冻结画面和选区交接。"""

from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest

from capture import DesktopCapture, ScreenFrame, ScreenManager, ScreenShotWindow, ScreenshotFlow
from styles import tokens as T
from tools.check_capture_overlay import Detector, event


WHITE = QColor(T.LIGHT["card"])
DARK = QColor(T.LIGHT["foreground"])
LINE = QColor(T.LIGHT["secondary"])
AREA = QRect(0, 0, 320, 220)
BOX = QRect(20, 40, 260, 160)


def frame(app, area=AREA, dpr=1, background=WHITE, content=None):
    image = QImage(round(area.width() * dpr), round(area.height() * dpr), QImage.Format_RGB32)
    image.fill(background)
    if content:
        ink = LINE if background == WHITE else WHITE
        with QPainter(image) as p:
            p.fillRect(content, ink)
            p.fillRect(content.adjusted(1, 1, -1, -1), background)
            p.fillRect(content.center().x(), content.top(), 1, content.height(), ink)
            p.fillRect(content.left(), content.center().y(), content.width(), 1, ink)
    image.setDevicePixelRatio(dpr)
    return ScreenFrame(app.primaryScreen(), area, QPixmap.fromImage(image), area.topLeft())


@pytest.fixture
def overlay(qapp, monkeypatch):
    monkeypatch.setattr("capture.overlay.RegionDetector", Detector)
    windows = []

    def create(*frames, last=None):
        records = {
            (f.screen if i == 0 else i): (f.geometry, QRect(f.physical_origin, f.pixmap.size()),
                                          f.pixmap.devicePixelRatio())
            for i, f in enumerate(frames)
        }
        monkeypatch.setattr(ScreenManager.instance(), "_records", records)
        window = ScreenShotWindow(DesktopCapture(frames), keep_open=True, last_region=last)
        windows.append(window)
        return window

    yield create
    for window in windows:
        window.close()


def double_click(c, pos):
    click = event(pos)
    c.mouse_press(click)
    c.mouse_release(click)
    c.mouse_double_click(click)
    c.mouse_release(click)


@pytest.mark.parametrize("background,dpr", [(WHITE, 1), (DARK, 1.25), (WHITE, 1.5)])
@pytest.mark.parametrize("point", [
    QPoint(17, 86), QPoint(282, 86), QPoint(91, 37), QPoint(91, 202),
    QPoint(22, 86), QPoint(20, 40), QPoint(150, 209),
])
def test_trim_edges_and_handles(qapp, overlay, background, dpr, point):
    ink = QRect(103, 94, 95, 53)
    source = frame(qapp, dpr=dpr, background=background, content=ink)
    c = overlay(source)
    c._set_selection(BOX)
    actions = []
    c.actionRequested.connect(actions.append)
    double_click(c, point)
    expected = ink.adjusted(-6, -6, 6, 6)
    assert c.selection_pixels == expected
    assert c.capture.crop(c._sel, c.selection_pixels).toImage() == source.pixmap.copy(expected).toImage()
    assert c._sel == c._manager.physical_rect_to_logical(expected)
    assert not actions
    corner = c._sel.bottomRight()
    c.mouse_press(event(corner))
    c.mouse_release(event(corner + QPoint(5, 5)))
    assert c.selection_pixels.topLeft() == expected.topLeft()
    assert c.selection_pixels.right() > expected.right()
    QTest.keyClick(c._windows[0], Qt.Key_Z, Qt.ControlModifier)
    assert c._sel == BOX and c.selection_pixels is None


def test_solid_and_inside_confirmation(qapp, overlay):
    c = overlay(frame(qapp, background=DARK))
    c._set_selection(BOX)
    actions = []
    c.actionRequested.connect(actions.append)
    double_click(c, QPoint(20, 90))
    assert c._sel == BOX and c.selection_pixels is None and not actions
    double_click(c, QPoint(23, 90))
    assert actions == ["confirm"]


def test_thin_strokes_and_detached_point(qapp, overlay):
    source = frame(qapp)
    with QPainter(source.pixmap) as p:
        p.fillRect(73, 87, 1, 25, DARK)
        p.fillRect(87, 87, 1, 25, DARK)
        p.fillRect(74, 99, 13, 1, DARK)
        p.fillRect(98, 111, 1, 1, LINE)
    c = overlay(source)
    c._set_selection(BOX)
    double_click(c, BOX.bottomRight())
    assert c.selection_pixels == QRect(67, 81, 38, 37)


def test_exact_crop_touches_screen_and_undo(qapp, overlay):
    c = overlay(frame(qapp, dpr=1.5, content=QRect(2, 53, 87, 77)))
    pixels = QRect(0, 31, 251, 151)
    c._select_pixels(pixels)
    double_click(c, QPoint(0, 52))
    assert c.selection_pixels == QRect(0, 47, 95, 89)
    QTest.keyClick(c._windows[0], Qt.Key_Z, Qt.ControlModifier)
    assert c.selection_pixels == pixels


def test_mixed_scales_do_not_capture_outside_original(qapp, overlay):
    left = frame(qapp, QRect(-480, 0, 320, 220), 1.5, content=QRect(430, 145, 40, 87))
    right = frame(qapp, content=QRect(5, 59, 63, 65))
    c = overlay(left, right)
    original = QRect(-290, 50, 430, 145)
    c._set_selection(original)
    c.mouse_double_click(event(original.bottomRight()))
    assert c._sel == QRect(-197, 53, 271, 106)
    assert c.selection_pixels is None
    assert original.contains(c._sel)


def test_repeat_confirmation_only(qapp, monkeypatch):
    source = frame(qapp, dpr=1.5, content=QRect(103, 71, 193, 77))
    manager = ScreenManager.instance()
    monkeypatch.setattr(manager, "_records", {source.screen: (AREA, source.pixmap.rect(), 1.5)})
    monkeypatch.setattr("capture.overlay.RegionDetector", Detector)
    monkeypatch.setattr("capture.flow.capture_virtual_desktop", lambda: DesktopCapture([source]))
    monkeypatch.setattr("capture.flow.AnnotationWindow", Mock())
    flow = ScreenshotFlow(qapp)
    try:
        flow.start()
        c = flow._win
        loupe_size = c._windows[0].loupe.size()
        QTest.keyClick(c._windows[0], Qt.Key_R)
        assert c._sel.isEmpty()
        c._set_selection(BOX)
        double_click(c, BOX.bottomLeft())
        undo = flow._panel._buttons["undo"]
        assert undo.isEnabled()
        undo.click()
        assert c._sel == BOX and not undo.isEnabled() and not c._ended
        double_click(c, BOX.bottomLeft())
        pixels = QRect(97, 65, 205, 89)
        assert c.selection_pixels == pixels
        original = QRect(c._sel)
        assert c.confirm()
        flow.cancel()
        flow.start()
        flow._win._set_selection(BOX)
        flow.cancel()
        flow.start()
        c = flow._win
        assert c._windows[0].loupe.size() == loupe_size
        c._show_snap(BOX)
        c.mouse_press(event(BOX.center()))
        QTest.keyClick(c._windows[0], Qt.Key_R)
        assert c._sel.isEmpty()
        c.mouse_release(event(BOX.center()))
        QTest.keyClick(c._windows[0], Qt.Key_R)
        assert c._sel == BOX
        c._set_selection(QRect())
        c._show_snap(BOX)
        QTest.keyClick(c._windows[0], Qt.Key_R)
        assert c._sel == original and c.selection_pixels == pixels
        assert c._snap_rect.isEmpty() and not c._ended
    finally:
        flow.cancel()
        flow.deleteLater()


@pytest.mark.parametrize("last,expected", [
    (QRect(-100, 20, 200, 100), QRect(0, 20, 100, 100)),
    (QRect(400, 20, 150, 150), QRect(170, 20, 150, 150)),
    (QRect(-600, 10, 580, 350), AREA),
])
def test_repeat_after_unplug(qapp, overlay, last, expected):
    c = overlay(frame(qapp), last=(last, last))
    QTest.keyClick(c._windows[0], Qt.Key_R)
    assert c._sel == expected
    assert c.selection_pixels is None or c.selection_pixels == expected


def test_repeat_in_gap_and_changed_scale(qapp, overlay):
    left = frame(qapp, QRect(-480, 0, 320, 220), 1.5)
    gap = QRect(-145, 30, 60, 120)
    c = overlay(left, frame(qapp), last=(gap, gap))
    QTest.keyClick(c._windows[0], Qt.Key_R)
    assert c._sel == QRect(-220, 30, 60, 120) and c.selection_pixels is None
    c = overlay(frame(qapp, dpr=1.5), last=(BOX, BOX))
    QTest.keyClick(c._windows[0], Qt.Key_R)
    assert c._sel == BOX and c.selection_pixels is None


@pytest.mark.parametrize("dpr", [1.25, 1.5, 2])
def test_nudge_one_native_pixel(qapp, overlay, dpr):
    c = overlay(frame(qapp, dpr=dpr))
    c._set_selection(BOX)
    original = c.capture.pixel_bounds(BOX)
    QTest.keyClick(c._windows[0], Qt.Key_W)
    assert c.selection_pixels == original.translated(0, -1)
    QTest.keyClick(c._windows[0], Qt.Key_Left, Qt.ControlModifier)
    assert c.selection_pixels == original.translated(0, -1).adjusted(-1, 0, 0, 0)
    QTest.keyClick(c._windows[0], Qt.Key_A, Qt.ShiftModifier)
    QTest.keyClick(c._windows[0], Qt.Key_Down)
    assert c.selection_pixels == original


def test_nudge_mixed_screens_does_not_include_extra_rows(qapp, overlay):
    left = frame(qapp, QRect(-480, 0, 320, 220), 1.5)
    right = frame(qapp)
    c = overlay(left, right)
    rect = QRect(-280, 60, 400, 100)
    c._set_selection(rect)
    QTest.keyClick(c._windows[0], Qt.Key_D)
    assert c._sel == rect.translated(1, 0) and c.selection_pixels is None
