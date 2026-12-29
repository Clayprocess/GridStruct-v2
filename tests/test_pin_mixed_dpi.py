"""用独立的 Qt 平台实例复现 Windows 混合缩放桌面的 384 DIP 屏缝。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt, QTimer, QThreadPool
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ocr import OCRDocument, OCRResult
from pin import PinTextWindow, PinWindow
from pin.desktop import DpiChanged, FakeDesktop, QtDesktop
from pin.geometry import Anchor, Rect
from tools.check_pin_cells import sheet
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


class DesktopProbe(FakeDesktop):
    """模拟 PMv2 时序，再送进真实 offscreen 双屏，独立观测 Qt 两层。"""

    def __init__(self):
        self.qt = QtDesktop()
        super().__init__(self.qt.snapshot())
        self.writes = []

    def set_frame(self, win, rect):
        self.writes.append(rect)
        super().set_frame(win, rect)
        assert self.frame(win) == rect
        self.qt.set_frame(win, rect)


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
    port = DesktopProbe()
    with patch("pin.window.desktop_port", return_value=port):
        pin = PinWindow(source, OCRDocument([row], source))
        pin.move_content_to(QPoint(100, 200))
        pin.show()
        pin._set_qr_text(0, "synthetic", QRect(180, 100, 140, 100))
        for modifiers, grab in ((Qt.NoModifier, 25), (Qt.AltModifier, 25), (Qt.NoModifier, 480)):
            check_drag(app, pin, port, modifiers, grab)
        check_interruption(app, pin, port)
        check_external_dpi(app, pin, port)
        check_close_and_selection(app, pin, right)
        check_zoom_and_restore(app, pin, source)
        check_text(app, port)
        check_cells(app, port)
        app.clipboard().clear()
        app.sendPostedEvents(None, QEvent.DeferredDelete)


def send_move(app, view, modifiers):
    # 全局 DIP 故意无效，路径完全由 DesktopPort 提供的原生光标决定。
    app.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(2, 2), QPointF(-1, -1),
                                    Qt.NoButton, Qt.LeftButton, modifiers))
    app.processEvents()


def check_drag(app, pin, port, modifiers, grab):
    pin.move_content_to(QPoint(100, 200))
    app.processEvents()
    handle = pin.windowHandle()
    changes = []
    handle.screenChanged.connect(lambda screen: changes.append(screen.name()))
    view = pin._content
    item, = pin._text_layer.childItems()
    viewport = view.viewport()
    toast = show_toast("已识别 1 处文字", anchor=pin, duration=0)
    port.set_cursor((118 + grab, 268))
    QTest.mousePress(viewport, Qt.LeftButton, modifiers, QPoint(round(grab / 1.25), 20))
    assert pin._drag is not None
    start = pin.state()
    for path in ([1350, 2200, 100] * 3, range(1625, 1705), range(1705, 1624, -1),
                 [1916 - grab, 1918 - grab] * 4, [2200] * 100):
        for x in path:
            previous_x = port.frame(pin).x
            before = len(port.writes)
            port.set_cursor((x + grab, 275))
            send_move(app, viewport, modifiers)
            assert len(port.writes) == before + (previous_x != x)
            expected = Rect(x, 250, 514, 314)
            assert port.frame(pin) == expected, (x, port.frame(pin), pin._drag)
            assert pin.state()["px"] == start["px"]
            d = 1.25 if x + 257 <= 1920 else 1
            assert pin.geometry() == handle.geometry(), (x, pin.geometry(), handle.geometry())
            assert pin.devicePixelRatioF() == d, (x, pin.geometry(), d)
            actual = port.qt.frame(pin)
            assert actual.size == expected.size and abs(actual.x - x) <= 1.5 and abs(actual.y - 250) <= 1.5
            mapped = view.viewportTransform().mapRect(item.sceneBoundingRect())
            assert (mapped.topLeft() * d - QPointF(107, 57)).manhattanLength() <= 1e-6
            assert abs(mapped.width() * d - 200) < 1e-6 and abs(mapped.height() * d - 50) < 1e-6
            assert view.itemAt(QPoint(207, 82) / d) is item
            assert toast.size() == toast.sizeHint() and toast.isVisible()
            assert handle.screen().availableGeometry().contains(toast.geometry())
            assert toast.y() == round(557 / d) + T.SPACE_2, (x, toast.geometry(), d)
            if x == 2200 or x == 100:
                bar = pin._qr_actions.geometry()
                assert abs(bar.center().x() - (x + 257) / d) <= 2
                assert abs(bar.y() - 457 / d - T.SPACE_1) <= 1
    assert changes.count("left") >= 3 and changes.count("right") >= 3
    before = len(port.writes)
    QTest.mouseRelease(viewport, Qt.LeftButton, modifiers, QPoint(grab, 25))
    assert len(port.writes) == before and pin._drag is None and not pin._guides
    assert pin.state()["px"] == [2207, 257]
    assert pin.pos() == handle.position() == QPoint(2200, 250)
    assert pin._qr_actions.y() == 457 + T.SPACE_1
    toast.close()


def check_interruption(app, pin, port):
    viewport = pin._content.viewport()
    port.set_cursor((2225, 275))
    QTest.mousePress(viewport, Qt.LeftButton, pos=QPoint(25, 25))
    port.set_cursor((325, 275))
    send_move(app, viewport, Qt.NoModifier)
    app.sendEvent(pin, QEvent(QEvent.WindowDeactivate))
    assert pin._drag is None and not pin._guides
    count = len(port.writes)
    port.set_cursor((2500, 325))
    send_move(app, viewport, Qt.NoModifier)
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=QPoint(20, 20))
    assert len(port.writes) == count and port.frame(pin) == Rect(300, 250, 514, 314)
    assert abs(pin._qr_actions.y() - 457 / 1.25 - T.SPACE_1) <= 1
    before = pin.state()
    pin._toggle_thumbnail()
    card = port.frame(pin)
    port.set_cursor((card.x + 10, card.y + 10))
    QTest.mousePress(pin, Qt.LeftButton, pos=QPoint(8, 8))
    port.set_cursor((2630, 330))
    send_move(app, pin, Qt.NoModifier)
    assert port.frame(pin) == Rect(2620, 320, *card.size)
    QTest.mouseRelease(pin, Qt.LeftButton, pos=QPoint(10, 10))
    assert port.frame(pin) == Rect(2622, 322, 206, 142)
    assert pin.state() == before and pin._qr_actions is None
    pin._toggle_thumbnail()
    assert pin.state() == before and port.frame(pin) == Rect(300, 250, 514, 314)
    assert abs(pin._qr_actions.y() - 457 / 1.25 - T.SPACE_1) <= 1


def check_external_dpi(app, pin, port):
    for x, dpi, w, h in ((100, 120, 518, 318), (2200, 96, 648, 398), (100, 120, 810, 498)):
        msg = DpiChanged("dpi_changed", id(pin), dpi, dpi, Rect(x, 250, w, h))
        before = len(port.writes)
        assert pin.handle_geometry_message(msg) == (False, 0)
        app.sendEvent(pin, QEvent(QEvent.DevicePixelRatioChange))
        assert len(port.writes) == before
        for _ in range(8):
            app.processEvents()
            assert port.frame(pin) == Rect(x, 250, 514, 314)
            assert pin.geometry() == pin.windowHandle().geometry()
        assert len(port.writes) == before + 1


def check_close_and_selection(app, pin, right):
    view = pin._content
    viewport = view.viewport()
    pin.move_content_to(QPoint(2200, 200))
    app.processEvents()
    dialogs = []

    def cancel():
        dialog = app.activeModalWidget()
        dialogs.append(dialog.geometry())
        dialog.reject()

    QTimer.singleShot(0, cancel)
    QTest.keyClick(pin, Qt.Key_Escape)
    assert pin.isVisible() and right.availableGeometry().contains(dialogs[0])
    assert dialogs[0].center() == QRect(2200, 200, 500, 300).center()
    before = viewport.grab().toImage()
    assert before.pixelColor(207, 82) == QColor(T.LIGHT["foreground"])
    QTest.mousePress(viewport, Qt.LeftButton, pos=QPoint(109, 82))
    assert pin._drag is None
    QTest.mouseMove(viewport, QPoint(302, 82))
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=QPoint(302, 82))
    assert view.selected_text() and pin.content_position() == QPoint(2200, 200)
    selected = viewport.grab().toImage()
    assert before.pixelColor(207, 82) != selected.pixelColor(207, 82)
    assert before.pixelColor(207, 120) == selected.pixelColor(207, 120)
    QTest.mouseDClick(viewport, Qt.LeftButton, pos=QPoint(207, 82))
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=QPoint(207, 82))
    assert app.clipboard().text() == "GridStruct" and pin.isVisible()


def check_zoom_and_restore(app, pin, source):
    view = pin._content
    item, = pin._text_layer.childItems()
    viewport = view.viewport()
    grab = QPoint(20, 20)
    app.sendEvent(viewport, QWheelEvent(grab, viewport.mapToGlobal(grab), QPoint(), QPoint(0, 60),
                                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    QTest.keyClick(view, Qt.Key_2)
    z = 1.1 ** .5
    assert pin.state()["scale"] == z and pin.state()["rotation"] == 90
    center = QPointF(225 * z + 7, 200 * z + 7)
    assert view.itemAt(center.toPoint()) is item
    pin.move_content_to(QPoint(100, 200))
    app.processEvents()
    assert view.itemAt((center / 1.25).toPoint()) is item
    assert pin._placement.layout.content.size == (315, 524)
    state = pin.state()
    restored = PinWindow(source)
    restored.restore_state(dict(state, x=2100, y=300))
    restored.show()
    assert restored.geometry() == pin.geometry() and restored.state()["dpr"] == 1.25
    assert restored.state()["px"] == [125, 250] and restored.state()["monitor"] == "left"
    legacy = {k: v for k, v in state.items() if k not in ("px", "monitor")}
    restored.restore_state(dict(legacy, x=1800))
    assert restored.state()["px"] == [1920, 200]
    restored._allow_close = True
    restored.close()
    QTest.keyClick(view, Qt.Key_1)
    QTest.mouseClick(viewport, Qt.LeftButton, pos=grab)
    QTest.mouseDClick(viewport, Qt.LeftButton, pos=grab)
    assert not pin.isVisible()


def check_text(app, port):
    for interrupted in (True, False):
        pin = PinTextWindow("跨屏文字" * 16)
        pin.move_content_to(QPoint(100, 200))
        pin.show()
        app.processEvents()
        initial = port.frame(pin)
        logical = pin.size()
        port.set_cursor((initial.x + 10, initial.y + 10))
        QTest.mousePress(pin, Qt.LeftButton, pos=QPoint(8, 8))
        for x in (*range(1500, 2001, 5), 2450, 4478 if interrupted else 2600):
            port.set_cursor((x, 350))
            send_move(app, pin, Qt.AltModifier)
            assert port.frame(pin) == Rect(x - 10, 340, *initial.size)
        count = len(port.writes)
        if interrupted:
            app.sendEvent(pin, QEvent(QEvent.WindowDeactivate))
        else:
            QTest.mouseRelease(pin, Qt.LeftButton, pos=QPoint(10, 10))
        assert len(port.writes) == count + 1 and pin._drag is None
        final = port.frame(pin)
        assert final == final.clamp(Rect(1920, 0, 2560, 1440))
        assert abs(final.w - logical.width()) <= 1 and abs(final.h - logical.height()) <= 1
        assert abs(final.y + 8 - 350) <= 1.5
        if not interrupted:
            assert abs(final.x + 8 - 2600) <= 1.5
        pin._allow_close = True
        pin.close()


def check_cells(app, port):
    image, rows = sheet()
    pin = PinWindow(QPixmap.fromImage(image), OCRDocument(rows, image))
    pin.show()
    assert QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()
    view = pin._content.viewport()
    for x, d in ((100, 1.25), (2250, 1), (100, 1.25)):
        pin._commit(pin._plan(Anchor(0, 0, x, 150)))
        app.processEvents()
        start, end = (QPoint(182, y + 7) / d for y in (100, 150))
        QTest.mousePress(view, Qt.LeftButton, pos=start)
        QTest.mouseMove(view, end)
        QTest.mouseRelease(view, Qt.LeftButton, pos=end)
        QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
        assert app.clipboard().text().splitlines() == ["USD 1 200", "(20)"]
        assert pin._drag is None and port.frame(pin).x == x - 7
        assert pin.anchor_geometry()[1].contains(pin._summary.geometry())
        QTest.keyClick(view, Qt.Key_Escape)
    pin._allow_close = True
    pin.close()


if __name__ == "__main__":
    with patch("ui.motion.motion_enabled", return_value=False), patch("ocr.controller._get_service"):
        check_desktop()
