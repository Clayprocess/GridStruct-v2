"""贴图对齐、拖动打断与菜单排列。"""

from ctypes import addressof, wintypes
from itertools import combinations
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtTest import QTest

from pin import PinTextWindow, PinWindow
from pin.layout import grid, snap
from styles import tokens as T


@pytest.mark.parametrize("offset, expected, edges", [
    ((6, -8), (0, 0), Qt.LeftEdge | Qt.TopEdge),
    ((124, 67), (120, 70), Qt.RightEdge | Qt.BottomEdge),
    ((195, 118), (200, 120), Qt.LeftEdge | Qt.TopEdge),
    ((-75, -54), (-80, -50), Qt.RightEdge | Qt.BottomEdge),
    ((9, -9), (9, -9), Qt.Edges()),
])
def test_snap_mixed_origins(offset, expected, edges):
    area = QRect(-1920, -400, 1536, 824)
    peer = QRect(-1300, -80, 200, 120)
    rect = QRect(peer.topLeft() + QPoint(*offset), QSize(80, 50))
    assert snap(rect, area, [peer]) == (peer.topLeft() + QPoint(*expected), edges)


def test_work_area_edges():
    area = QRect(2460, -250, 1280, 700)
    rect = QRect(area.topLeft() + QPoint(-3, 7), QSize(180, 90))
    assert snap(rect, area, []) == (area.topLeft(), Qt.LeftEdge | Qt.TopEdge)
    rect.moveBottomRight(area.bottomRight() + QPoint(6, -2))
    pos, edges = snap(rect, area, [])
    assert QRect(pos, rect.size()).bottomRight() == area.bottomRight()
    assert edges == Qt.RightEdge | Qt.BottomEdge


@pytest.fixture
def pins(qapp):
    with patch("ui.motion.motion_enabled", return_value=False):
        pixmap = QPixmap(300, 180)
        pixmap.fill(T.LIGHT["background"])
        pixmap.setDevicePixelRatio(1.5)
        windows = [PinWindow(pixmap), PinWindow(pixmap), PinTextWindow("排列文字")]
        yield windows
        for window in windows:
            window._allow_close = True
            window.close()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_drag_guides_and_alt(pins, qapp):
    pin, peer, _ = pins
    pin.show()
    peer.show()
    peer._toggle_thumbnail()
    peer.move(80, 100)
    view = pin._content.viewport()
    grab = QPoint(10, 10)
    QTest.mousePress(view, Qt.LeftButton, pos=grab)
    aligned = peer.pos() + QPoint(peer.width(), 0)
    free = aligned + QPoint(5, 4)
    cursor = free + pin._drag_off

    def move(modifiers):
        event = QMouseEvent(QEvent.MouseMove, view.mapFromGlobal(cursor), cursor,
                            Qt.NoButton, Qt.LeftButton, modifiers)
        qapp.sendEvent(view, event)

    move(Qt.NoModifier)
    assert pin.pos() == aligned and pin._guides == Qt.LeftEdge | Qt.TopEdge
    guided = pin.grab().toImage()
    move(Qt.AltModifier)
    assert pin.pos() == free and not pin._guides
    assert guided != pin.grab().toImage()
    move(Qt.NoModifier)
    QTest.mouseRelease(view, Qt.LeftButton, pos=grab)
    assert pin.pos() == aligned and not pin._guides
    QTest.mousePress(view, Qt.LeftButton, pos=grab)
    move(Qt.NoModifier)
    pin.hide()
    assert not pin._guides and pin._drag_off is None


def assert_inside(area, rects):
    assert all(r.isValid() and area.contains(r) for r in rects)
    assert all(not a.intersects(b) for a, b in combinations(rects, 2))


def test_grid_on_secondary_monitor():
    area = QRect(-1536, 38, 1536, 826)
    sizes = [QSize(2100, 1100), QSize(73, 80)] * 7
    slots = grid(area, sizes)
    assert len(slots) == len(sizes)
    assert_inside(area, slots)


def test_menu_arranges_visible_pins(pins, qapp):
    first, second, text = pins
    first.show()
    second.show()
    second.hide()
    label = "整齐排列全部贴图"
    assert label not in [a.text() for a in first._build_menu().actions()]
    assert "全部贴图" not in [a.text() for a in first._build_menu().actions()]
    second.show()
    second._toggle_thumbnail()
    before = second.state()
    first._rotate(90)
    first.zoom(5)
    text.show()
    for pin in pins:
        pin.move(50, 50)
    group = next(a.menu() for a in text._build_menu().actions() if a.text() == "全部贴图")
    next(a for a in group.actions() if a.text() == label).trigger()
    assert_inside(qapp.primaryScreen().availableGeometry(), [p.geometry() for p in pins])
    assert first._rotation == 90
    assert second._expanded_pos is not None and second.state() == before


def test_long_image_fits_without_changing_source(qapp):
    source = QPixmap(100, 6000)
    source.fill(T.LIGHT["background"])
    pin = PinWindow(source)
    slot = QRect(-500, 80, 200, 240)
    pin._fit_slot(slot)
    assert slot.contains(pin.geometry())
    assert pin._display_size.height() <= pin._content.height()
    assert pin.image().size() == source.size()
    pin.deleteLater()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.mark.parametrize("interrupt", ["escape", "deactivate", "blocked"])
def test_interrupted_drag_clears_guides(pins, qapp, interrupt):
    pin = pins[0]
    pin.move(80, 80)
    pin.show()
    qapp.processEvents()
    view = pin._content.viewport()
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(10, 10))
    cursor = qapp.primaryScreen().availableGeometry().topLeft() + pin._drag_off
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, view.mapFromGlobal(cursor), cursor,
                                    Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    assert pin._guides

    if interrupt == "escape":
        def cancel():
            dialog = qapp.activeModalWidget()
            QTest.mouseRelease(dialog, Qt.LeftButton)
            dialog.reject()

        QTimer.singleShot(0, cancel)
        QTest.keyClick(view, Qt.Key_Escape)
    else:
        event = QEvent.WindowDeactivate if interrupt == "deactivate" else QEvent.WindowBlocked
        qapp.sendEvent(pin, QEvent(event))
        assert not pin._guides and pin._drag_off is None
        QTest.mouseRelease(view, Qt.LeftButton)
    assert pin.isVisible() and not pin._guides and pin._drag_off is None


@pytest.mark.parametrize("width, height", [(6000, 40), (40, 6000)])
def test_extreme_aspect_ratio_with_text(pins, width, height):
    source = QPixmap(width, height)
    source.fill(T.LIGHT["background"])
    windows = [PinWindow(source), pins[-1], PinTextWindow("第二张")]
    pins.extend([windows[0], windows[2]])
    for i, window in enumerate(windows):
        window.move(i, i)
        window.show()
    area = QRect(0, 0, 100, 100)
    with patch("pin.window._screen_for") as screen:
        screen.return_value.availableGeometry.return_value = area
        menu = windows[0]._build_menu()
        group = next(a.menu() for a in menu.actions() if a.text() == "全部贴图")
        next(a for a in group.actions() if a.text() == "整齐排列全部贴图").trigger()
    assert_inside(area, [w.geometry() for w in windows])


@pytest.mark.parametrize("finish", ["release", "native", "alt", "interrupted"])
def test_system_move_owns_drag_and_snaps_only_on_finish(pins, qapp, finish):
    pin = pins[0]
    pin.move(90, 120)
    pin.show()
    view = pin._content.viewport()
    start = QPoint(20, 20)
    corner = qapp.primaryScreen().availableGeometry().topLeft()
    near_edge = corner + QPoint(4, 5)
    with patch.object(pin.windowHandle(), "startSystemMove", return_value=True) as move:
        QTest.mousePress(view, Qt.LeftButton, pos=start)
        QTest.mouseMove(view, start + QPoint(1, 0))
        assert pin.pos() == QPoint(90, 120) and not move.called
        QTest.mouseMove(view, start + QPoint(40, 40))
        pin.move(near_edge)
        QTest.mouseMove(view, start + QPoint(60, 60))
        assert pin.pos() == near_edge and move.call_count == 1
        if finish == "native":
            # Windows 的系统移动循环可能吞掉 Qt 客户区的松开事件。
            message = wintypes.MSG(message=0x0232)
            pin.nativeEvent(b"windows_generic_MSG", addressof(message))
            assert pin.pos() == corner and pin._drag_off is None
        elif finish == "interrupted":
            qapp.sendEvent(pin, QEvent(QEvent.WindowDeactivate))
        modifiers = Qt.AltModifier if finish == "alt" else Qt.NoModifier
        QTest.mouseRelease(view, Qt.LeftButton, modifiers, start)
        assert pin.pos() == (near_edge if finish in ("alt", "interrupted") else corner)
        assert not pin._guides and pin._drag_off is None
