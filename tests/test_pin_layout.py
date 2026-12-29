"""贴图对齐、拖动打断与菜单排列。"""

from dataclasses import replace
from pathlib import Path
from itertools import combinations
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QCursor, QMouseEvent, QPixmap
from PySide6.QtTest import QTest

from pin import PinTextWindow, PinWindow
from pin.layout import grid
from pin.geometry import Desktop, Edge, Rect, snap_px
from styles import tokens as T


@pytest.mark.parametrize("offset, expected, edges", [
    ((6, -8), (0, 0), Edge.LEFT | Edge.TOP),
    ((124, 67), (120, 70), Edge.RIGHT | Edge.BOTTOM),
    ((195, 118), (200, 120), Edge.LEFT | Edge.TOP),
    ((-75, -54), (-80, -50), Edge.RIGHT | Edge.BOTTOM),
    ((9, -9), (9, -9), Edge(0)),
])
def test_snap_mixed_origins(offset, expected, edges):
    area = Rect(-1920, -400, 1536, 824)
    peer = Rect(-1300, -80, 200, 120)
    rect = Rect(peer.x + offset[0], peer.y + offset[1], 80, 50)
    assert snap_px(rect, area, [peer], 8) == (Rect(peer.x + expected[0], peer.y + expected[1], 80, 50), edges)


def test_work_area_edges():
    area = Rect(2460, -250, 1280, 700)
    rect = Rect(2457, -243, 180, 90)
    assert snap_px(rect, area, [], 8) == (Rect(2460, -250, 180, 90), Edge.LEFT | Edge.TOP)
    rect = Rect(3566, 358, 180, 90)
    assert snap_px(rect, area, [], 8) == (Rect(3560, 360, 180, 90), Edge.RIGHT | Edge.BOTTOM)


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
    peer.move_content_to(QPoint(95, 115))
    view = pin._content.viewport()
    grab = QPoint(10, 10)
    QCursor.setPos(view.mapToGlobal(grab))
    QTest.mousePress(view, Qt.LeftButton, pos=grab)
    aligned = peer.pos() + QPoint(peer.width(), 0)
    free = aligned + QPoint(5, 4)
    cursor = free + grab

    def move(modifiers):
        QCursor.setPos(cursor)
        event = QMouseEvent(QEvent.MouseMove, view.mapFromGlobal(cursor), cursor,
                            Qt.NoButton, Qt.LeftButton, modifiers)
        qapp.sendEvent(view, event)

    move(Qt.NoModifier)
    assert pin.pos() == aligned and pin._guides == Edge.LEFT | Edge.TOP
    guided = pin.grab().toImage()
    move(Qt.AltModifier)
    assert pin.pos() == free and not pin._guides
    assert guided != pin.grab().toImage()
    move(Qt.NoModifier)
    QTest.mouseRelease(view, Qt.LeftButton, pos=grab)
    assert pin.pos() == aligned and not pin._guides
    QCursor.setPos(view.mapToGlobal(grab))
    QTest.mousePress(view, Qt.LeftButton, pos=grab)
    cursor += QPoint(0, 20)
    move(Qt.NoModifier)
    assert pin._guides
    pin.hide()
    assert not pin._guides and pin._drag is None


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
        pin.move_content_to(QPoint(50, 50))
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
    assert pin._placement.layout.content.h + 14 <= slot.height()
    assert pin._scale == .2 and pin._placement.layout.spec.zoom < .2
    assert pin.image().size() == source.size()
    pin.deleteLater()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.mark.parametrize("interrupt", ["escape", "deactivate", "blocked"])
def test_interrupted_drag_clears_guides(pins, qapp, interrupt):
    pin = pins[0]
    pin.move_content_to(QPoint(87, 87))
    pin.show()
    qapp.processEvents()
    view = pin._content.viewport()
    QCursor.setPos(view.mapToGlobal(QPoint(10, 10)))
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(10, 10))
    cursor = qapp.primaryScreen().availableGeometry().topLeft() + QPoint(10, 10)
    QCursor.setPos(cursor)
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
        assert not pin._guides and pin._drag is None
        QTest.mouseRelease(view, Qt.LeftButton)
    assert pin.isVisible() and not pin._guides and pin._drag is None


@pytest.mark.parametrize("width, height", [(6000, 40), (40, 6000)])
def test_extreme_aspect_ratio_with_text(pins, width, height):
    source = QPixmap(width, height)
    source.fill(T.LIGHT["background"])
    windows = [PinWindow(source), pins[-1], PinTextWindow("第二张")]
    pins.extend([windows[0], windows[2]])
    area = QRect(0, 0, 100, 100)
    for i, window in enumerate(windows):
        monitor = replace(window._placement.monitor, work=Rect(*area.getRect()))
        window._desktop = Desktop((monitor,))
        window.move_content_to(QPoint(10 + i, 10 + i))
        window.show()
    menu = windows[0]._build_menu()
    group = next(a.menu() for a in menu.actions() if a.text() == "全部贴图")
    next(a for a in group.actions() if a.text() == "整齐排列全部贴图").trigger()
    assert_inside(area, [w.geometry() for w in windows])


@pytest.mark.parametrize("finish", ["release", "alt", "interrupted"])
def test_owned_drag_snaps_live_alt_disables(pins, qapp, finish):
    pin = pins[0]
    pin.move_content_to(QPoint(97, 127))
    pin.show()
    view = pin._content.viewport()
    start = QPoint(2, 2)  # 阴影也能起拖。
    corner = qapp.primaryScreen().availableGeometry().topLeft()
    near = corner + QPoint(4, 5)
    modifiers = Qt.AltModifier if finish == "alt" else Qt.NoModifier
    QCursor.setPos(pin.pos() + start)
    QTest.mousePress(view, Qt.LeftButton, modifiers, start)

    def move(pos):
        cursor = pos + start
        QCursor.setPos(cursor)
        qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, view.mapFromGlobal(cursor), cursor,
                                        Qt.NoButton, Qt.LeftButton, modifiers))

    move(QPoint(91, 120))
    assert pin.pos() == QPoint(90, 120)
    move(near)
    expected = near if finish == "alt" else corner
    assert pin.pos() == expected and bool(pin._guides) == (finish != "alt")
    if finish == "interrupted":
        qapp.sendEvent(pin, QEvent(QEvent.WindowDeactivate))
        move(QPoint(150, 120))
    QTest.mouseRelease(view, Qt.LeftButton, modifiers, start)
    assert pin.pos() == expected and not pin._guides and pin._drag is None


def test_window_geometry_single_writer():
    import pin.window

    source = Path(pin.window.__file__).read_text(encoding="utf-8")
    for old in ("setFixedSize(", "startSystemMove(", "_sync_frame", "_drag_rect",
                "_PinImageItem", "_screen_for", "self.move(", "self.setGeometry(", "handle.resize("):
        assert old not in source
    assert source.count("self._port.set_frame(") == 1


@pytest.mark.parametrize("negotiated", [False, True])
def test_dpi_transaction_corrects_only_unnegotiated_hint(pins, qapp, negotiated):
    import ctypes as C

    from pin.desktop import FakeDesktop, MSG, RECT, SIZE, WINDOWPOS

    pin = pins[0]
    pin.show()
    hwnd = int(pin.winId())

    def send(code, wparam, data):
        message = MSG(hwnd, code, wparam, C.addressof(data))
        event = FakeDesktop.decode(b"windows_generic_MSG", C.addressof(message))
        return pin.handle_geometry_message(event)

    dpi = 96
    size = SIZE(500, 300)
    if negotiated:
        assert send(0x02E4, dpi, size) == (True, 1)
        assert (size.cx, size.cy) == (314, 194)
    hint = RECT(100, 120, 600, 420)
    assert send(0x02E0, dpi | dpi << 16, hint) == (False, 0)
    assert hint.copy_rect() == Rect(100, 120, 500, 300)
    pos = WINDOWPOS(hwnd, 0, 100, 120, 500, 300, 0)
    assert send(0x0046, 0, pos) == (False, 0)
    assert (pos.cx, pos.cy) == ((500, 300) if negotiated else (314, 194))
    qapp.processEvents()
    assert pin.geometry() == QRect(100, 120, 314, 194)
    pos = WINDOWPOS(hwnd, 0, 100, 120, 500, 300, 0)
    assert send(0x0046, 0, pos) == (False, 0)
    assert (pos.cx, pos.cy) == (500, 300)


def test_position_payload_and_missing_monitor(pins):
    from pin import _validate_state

    pin = pins[0]
    state = pin.state()
    _validate_state(state)
    for bad in ([True, 1], [42], [1, 2**31], "1,2"):
        with pytest.raises(ValueError):
            _validate_state(dict(state, px=bad))
    with pytest.raises(ValueError):
        _validate_state(dict(state, monitor=42))
    pin.restore_state(dict(state, px=[-4000, -2000], monitor="unplugged"))
    assert pin.state()["px"] == [0, 0]
