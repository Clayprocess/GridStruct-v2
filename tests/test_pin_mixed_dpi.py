"""用独立的 Qt 平台实例复现 Windows 混合缩放桌面的 384 DIP 屏缝。"""

from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt, QTimer, QThreadPool
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from ocr import OCRDocument, OCRResult
from pin import PinTextWindow, PinWindow
from pin.desktop import DpiChanged, FakeDesktop, QtDesktop, Win32Desktop, desktop_port
from pin.geometry import Anchor, Desktop, Monitor, Rect, layout, round_px
from tools.check_pin_cells import sheet
from styles import tokens as T
from ui import show_toast


def two_screens(left_dpr, right_dpr):
    def screen(key, x, dpr):
        bounds = Rect(x, 0, 1920, 1080)
        return Monitor(key, bounds, bounds, Fraction(dpr), (x, 0))

    return FakeDesktop(Desktop((screen("left", 0, left_dpr), screen("right", 1920, right_dpr))))


def test_edit_across_dpi_preserves_clamped_height(qapp):
    port = two_screens(1, 1.5)
    with patch("pin.window.desktop_port", return_value=port):
        pin = PinTextWindow("abc")
    pin.zoom(2.5)
    pin.move_content_to(QPoint(1480, 200))
    assert pin._placement.monitor.key == "left"
    pin._edit_text()
    # 不同平台默认字体字宽不同，保证同一段文本都能触发 360 DIP 高度上限。
    font = pin._content.font()
    font.setLetterSpacing(QFont.AbsoluteSpacing, 10)
    pin._content.setFont(font)
    pin._content.selectAll()
    qapp.clipboard().setText("abcd" * 400)
    pin._content.paste()
    qapp.clipboard().clear()
    target = pin._placement
    assert target.monitor.key == "right"
    assert layout(target.layout.spec, target.monitor.dpr).window == (1859, 1407)
    assert target.frame.size == (1859, 1080)
    assert port.frame(pin) == target.frame
    qapp.processEvents()
    assert port.frame(pin) == target.frame == target.frame.clamp(target.monitor.work)
    pin.deleteLater()


def test_move_across_dpi_preserves_layered_padding(qapp):
    port = two_screens(1.25, 1)
    with patch("pin.window.desktop_port", return_value=port):
        pin = PinWindow(QPixmap(488, 300))
    assert pin._placement.monitor.key == "left"
    pin.move_content_to(QPoint(2100, 200))
    target = pin._placement
    assert target.monitor.key == "right" and target.frame.w == 503
    assert target.layout.content.w == 488
    assert port.frame(pin) == target.frame
    # 模拟发完 WM_DPICHANGED 后，平台仍把未补边的旧宽度写回。
    f = target.frame
    port.set_frame(pin, Rect(f.x, f.y, 502, f.h))
    qapp.processEvents()
    assert port.frame(pin) == target.frame
    pin.deleteLater()


def test_same_placement_reconciles_actual_frame(qapp):
    port = two_screens(1.25, 1)
    with patch("pin.window.desktop_port", return_value=port):
        pin = PinWindow(QPixmap(488, 300))
    target = pin._placement
    frame = target.frame
    port.set_frame(pin, Rect(frame.x, frame.y, 502, frame.h))
    with patch.object(port, "set_frame", wraps=port.set_frame) as submit:
        pin._commit(target)
        assert port.frame(pin) == frame
        pin._commit(target)
        submit.assert_called_once_with(pin, frame)
    pin.deleteLater()


def test_mixed_dpi(tmp_path):
    run_desktop(tmp_path)


def test_thumbnail_release_before_screen_change(tmp_path):
    run_desktop(tmp_path, "early-release")


def test_thumbnail_commit_with_stale_window_size(tmp_path):
    run_desktop(tmp_path, "stale-size")


def test_win32_first_move_without_logical_resize(tmp_path):
    run_desktop(tmp_path, "native-move")


def run_desktop(tmp_path, *args):
    screens = [
        dict(name="left", x=0, y=0, width=1920, height=1200, logicalDpi=96, logicalBaseDpi=96),
        dict(name="right", x=1920, y=0, width=2560, height=1440, logicalDpi=96, logicalBaseDpi=96),
    ]
    config = {"screens": screens, "synchronousWindowSystemEvents": False}
    if "native-move" in args:
        screens[0].update(x=-1920, y=234)
        screens[1].update(x=0)
        config["synchronousWindowSystemEvents"] = True
    (tmp_path / "screens.json").write_text(json.dumps(config))
    script = Path(__file__).resolve()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen:configfile=screens.json",
               QT_SCALE_FACTOR="1", QT_SCREEN_SCALE_FACTORS="1.25;1",
               PYTHONPATH=str(script.parents[1]))
    subprocess.run([sys.executable, str(script), *args], env=env, cwd=tmp_path, check=True, timeout=45)


class DesktopProbe(FakeDesktop):
    """模拟 PMv2 时序，再送进真实 offscreen 双屏，独立观测 Qt 两层。"""

    def __init__(self):
        self.qt = QtDesktop()
        super().__init__(self.qt.snapshot())
        self.writes = []

    def negotiated(self, win):
        return super().frame(win)

    def frame(self, win):
        # 窗口回读必须能发现 Qt 首显/换屏时的实际偏差，不能用刚刚写入的请求值作答。
        return self.qt.frame(win)

    def set_frame(self, win, rect):
        self.writes.append(rect)
        super().set_frame(win, rect)
        negotiated = self.negotiated(win)
        assert negotiated == rect, (negotiated, rect)
        self.qt.set_frame(win, negotiated)


class DropResize(QObject):
    def eventFilter(self, obj, event):
        return event.type() == QEvent.Resize


class NativeMoveProbe(Win32Desktop):
    """保留 Win32Desktop.set_frame，只用离屏 Qt 代替系统调用。"""

    def __init__(self):
        qt = QtDesktop()
        self.snapshot = qt.snapshot
        self.frame = qt.frame
        self.point = (-1800, 350)
        self.writes = []
        self.drop = DropResize()

    def cursor(self):
        return self.point

    def _set(self, hwnd, after, x, y, w, h, flags):
        window = QWidget.find(hwnd)
        surface = window.windowHandle()
        frame = Rect(x, y, w, h)
        self.writes.append(frame)
        target = window._placement.monitor
        logical = QRect(*(round_px(n) for n in Desktop.to_logical(frame, target)))
        if surface.devicePixelRatio() == target.dpr:
            surface.setGeometry(logical)
            return True
        # Issue 292 的 HWND 已换屏且已交付 Move，但未向 QWidget 转发逻辑 Resize。
        old = window.size()
        dpi = round(target.dpr * 96)
        message = DpiChanged("dpi_changed", hwnd, dpi, dpi, frame)
        assert window.handle_geometry_message(message) == (False, 0)
        surface.installEventFilter(self.drop)
        surface.setGeometry(logical)
        surface.removeEventFilter(self.drop)
        assert surface.geometry() == logical and surface.devicePixelRatio() == target.dpr
        assert window.pos() == logical.topLeft() and window.size() == old != surface.size(), (
            window.geometry(), surface.geometry(), old)
        return True


def check_native_move(app):
    port = NativeMoveProbe()
    source = QPixmap(241, 143)
    source.fill(T.PAPER_BACKGROUND)
    source.setDevicePixelRatio(1.5)
    with patch("pin.window.desktop_port", return_value=port):
        pin = PinWindow(source)
        text = PinTextWindow("GridStruct 123")
    left, right = QPoint(-1870, 304), QPoint(50, 70)
    pin.move_content_to(left)
    pin.show()
    app.processEvents()
    handle = pin.windowHandle()
    for point, d, size in ((right, 1, (255, 158)), (left, 1.25, (204, 126))):
        port.writes.clear()
        pin.move_content_to(point)
        frame = pin._placement.frame
        assert frame.size == (255, 158)
        if point == right:
            assert frame == Rect(43, 63, 255, 158)
        for i in range(3):
            if i:
                app.processEvents()
            assert port.writes == [frame]
            assert pin.geometry() == pin.frameGeometry() == handle.geometry() == handle.frameGeometry(), (
                pin.geometry(), handle.geometry(), frame, i)
            assert pin.size().toTuple() == size and pin.devicePixelRatioF() == handle.devicePixelRatio() == d
            assert pin._content.geometry() == pin.rect()
            for x, y in ((0, 0), (241, 143)):
                mapped = pin._content.viewportTransform().map(QPointF(x, y) / 1.5) * d
                assert (mapped - QPointF(x + 7, y + 7)).manhattanLength() < 1e-6
    check_native_cards(app, port, pin, text, left)


def check_native_cards(app, port, pin, text, left):
    pin._toggle_thumbnail()
    text.move_content_to(left)
    text.show()
    app.processEvents()
    for window in (pin, text):
        # 逻辑贴图拖动中冻结物理框，松手才切回目标屏的逻辑尺寸。
        start = port.frame(window)
        port.point = start.x + 10, start.y + 10
        window._begin_drag()
        port.writes.clear()
        port.point = 53, 73
        window._drag_to(Qt.AltModifier)
        assert port.writes == [Rect(43, 63, *window._drag.start.frame.size)]
        for stage in ("drag", "release", "settled"):
            if stage == "release":
                window._end_drag()
            elif stage == "settled":
                app.processEvents()
            assert len(port.writes) == (1 if stage == "drag" else 2)
            assert window.geometry() == window.windowHandle().geometry()
            assert window.devicePixelRatioF() == 1
            r = window._placement.layout.content
            assert window._content.geometry() == QRect(r.x, r.y, r.w, r.h)
        window._allow_close = True
        window.close()


def check_desktop():
    app = QApplication([])
    assert app.platformName() == "offscreen" and isinstance(desktop_port(), QtDesktop)
    if "native-move" in sys.argv:
        return check_native_move(app)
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
        if len(sys.argv) > 1:
            if sys.argv[1] == "stale-size":
                check_stale_window_size(app, pin, port)
            else:
                assert sys.argv[1] == "early-release"
                pin._commit(pin._plan(Anchor(0, 0, 307, 257)))
                app.processEvents()
                check_thumbnail_release(app, pin, port, early=True)
            pin._allow_close = True
            pin.close()
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            return
        for modifiers, grab in ((Qt.NoModifier, 25), (Qt.AltModifier, 25), (Qt.NoModifier, 480)):
            check_drag(app, pin, port, modifiers, grab)
        check_interruption(app, pin, port)
        check_external_dpi(app, pin, port)
        check_close_and_selection(app, pin, right)
        check_zoom_and_restore(app, pin, source, port)
        check_text(app, port)
        check_cells(app, port)
        app.clipboard().clear()
        app.sendPostedEvents(None, QEvent.DeferredDelete)


def send_move(app, view, modifiers, *, process=True):
    # 全局 DIP 故意无效，路径完全由 DesktopPort 提供的原生光标决定。
    app.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(2, 2), QPointF(-1, -1),
                                    Qt.NoButton, Qt.LeftButton, modifiers))
    if process:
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
            previous_x = port.negotiated(pin).x
            before = len(port.writes)
            port.set_cursor((x + grab, 275))
            send_move(app, viewport, modifiers)
            assert len(port.writes) == before + (previous_x != x), (
                previous_x, x, port.writes[-3:], port.frame(pin), pin.geometry(), handle.geometry())
            expected = Rect(x, 250, 514, 314)
            assert port.negotiated(pin) == expected, (x, port.negotiated(pin), pin._drag)
            assert pin.state()["px"] == start["px"]
            d = 1.25 if x + 257 <= 1920 else 1
            assert pin.geometry() == handle.geometry(), (x, pin.geometry(), handle.geometry())
            assert pin.devicePixelRatioF() == d, (x, pin.geometry(), d)
            actual = port.frame(pin)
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
    assert len(port.writes) == count
    check_frame(pin, port, Rect(300, 250, 514, 314), "deactivate")
    assert abs(pin._qr_actions.y() - 457 / 1.25 - T.SPACE_1) <= 1
    check_thumbnail_release(app, pin, port)


def check_frame(pin, port, expected, stage):
    handle = pin.windowHandle()
    screen = handle.screen()
    actual = port.frame(pin)
    detail = (
        f"{stage}: {actual=} {expected=} plan={pin._placement.frame} negotiated={port.negotiated(pin)} "
        f"QWindow={handle.geometry()} DPR={handle.devicePixelRatio()} "
        f"QWidget={pin.geometry()} DPR={pin.devicePixelRatioF()} "
        f"screen={screen.name()} DPR={screen.devicePixelRatio()} writes={port.writes[-3:]}"
    )
    assert actual == expected == pin._placement.frame == port.negotiated(pin), detail
    return detail


def check_stale_window_size(app, pin, port):
    pin.move_content_to(QPoint(2500, 320))
    app.processEvents()
    pin._toggle_thumbnail()
    pin.move_content_to(QPoint(2635, 335))
    app.processEvents()
    handle = pin.windowHandle()
    assert handle.screen().name() == "right" and handle.devicePixelRatio() == pin.devicePixelRatioF() == 1
    target = pin._plan(Anchor(0, 0, 2637, 337))
    expected = Rect(2622, 322, 206, 142)
    assert target.frame == expected
    # 先只改变真实 QWindow，留下尚未交付给 QWidget 的 Resize，复现 Windows 离屏时序。
    # 两次分别覆盖释放时移动抓点、原地重提相同计划。
    for x, y in ((2620, 320), (2622, 322)):
        assert pin.geometry() == handle.geometry() == QRect(x, y, 206, 142)
        handle.setGeometry(x, y, 258, 178)
        assert pin.geometry() == QRect(x, y, 206, 142)
        assert handle.geometry() == QRect(x, y, 258, 178)
        count = len(port.writes)
        pin._commit(target)
        for i in range(3):
            if i:
                app.processEvents()
            detail = check_frame(pin, port, expected, f"stale size {x=} {i=}")
            assert pin.geometry() == handle.geometry() == QRect(2622, 322, 206, 142), detail
            assert port.writes[count:] == [expected], detail


def check_thumbnail_release(app, pin, port, *, early=False):
    before = pin.state()
    pin._toggle_thumbnail()
    card = port.frame(pin)
    assert card.size == (258, 178), card
    port.set_cursor((card.x + 10, card.y + 10))
    QTest.mousePress(pin, Qt.LeftButton, pos=QPoint(8, 8))
    port.set_cursor((2630, 330))
    # 同一轮派发移动和释放，确保覆盖 Qt 尚未交付 screenChanged 的窗口期。
    send_move(app, pin, Qt.NoModifier, process=not early)
    detail = check_frame(pin, port, Rect(2620, 320, *card.size), "drag")
    handle = pin.windowHandle()
    if early:
        assert handle.screen().name() == "left" and handle.devicePixelRatio() == 1.25, detail
        assert pin.geometry() == QRect(2620, 320, 258, 178) != handle.geometry(), detail
        # 若 QWidget 的位置与实窗不符，不能拿它覆盖 QWindow。
        with patch.object(pin, "frameGeometry", return_value=pin.geometry().translated(10, 0)):
            assert port.frame(pin) == Rect(2620, 320, 258, 178), detail
    count = len(port.writes)
    QTest.mouseRelease(pin, Qt.LeftButton, pos=QPoint(10, 10))
    expected = Rect(2622, 322, 206, 142)
    detail = check_frame(pin, port, expected, "release")
    assert pin._drag is None and port.writes[count:] == [expected], detail
    for i in range(2):
        app.processEvents()
        detail = check_frame(pin, port, expected, f"settled {i}")
        assert port.writes[count:] == [expected], detail
        assert pin.geometry() == handle.geometry() == QRect(2622, 322, 206, 142), detail
        assert handle.screen().name() == "right" and handle.screen().devicePixelRatio() == 1, detail
        assert pin.devicePixelRatioF() == handle.devicePixelRatio() == 1, detail
    assert pin.state() == before and pin._qr_actions is None
    pin._toggle_thumbnail()
    app.processEvents()
    assert pin.state() == before
    check_frame(pin, port, Rect(300, 250, 514, 314), "expand")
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


def check_zoom_and_restore(app, pin, source, port):
    view = pin._content
    item, = pin._text_layer.childItems()
    viewport = view.viewport()
    grab = QPoint(20, 20)
    app.sendEvent(viewport, QWheelEvent(grab, viewport.mapToGlobal(grab), QPoint(), QPoint(0, 60),
                                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    QTest.keyClick(view, Qt.Key_2)
    app.processEvents()
    z = 1.1 ** .5
    assert pin.state()["scale"] == z and pin.state()["rotation"] == 90
    assert pin.devicePixelRatioF() == 1 and pin.geometry() == pin.windowHandle().geometry()
    assert port.frame(pin) == pin._placement.frame and port.frame(pin).size == (329, 538)
    center = QPointF(225 * z + 7, 200 * z + 7)
    assert view.itemAt(center.toPoint()) is item
    pin.move_content_to(QPoint(100, 200))
    app.processEvents()
    assert view.itemAt((center / 1.25).toPoint()) is item
    assert pin._placement.layout.content.size == (315, 524)
    state = pin.state()
    restored = PinWindow(source)
    restored.restore_state(dict(state, x=2100, y=300))
    assert restored._port is pin._port is port
    assert restored._placement == pin._placement, (restored._placement, pin._placement)
    restored.show()
    submitted = len(port.writes)
    # 原窗已经处理过跨屏事件。新窗也要在 Qt 交付首显几何后比较，再核对下一轮无回写。
    for _ in range(2):
        app.processEvents()
        assert len(port.writes) == submitted, port.writes[-3:]
        actual = restored.state()
        assert actual["dpr"] == 1.25, (actual["dpr"], state["dpr"], source.devicePixelRatio())
        assert actual["px"] == [125, 250] and actual["monitor"] == "left", actual
        assert restored.geometry() == pin.geometry(), (
            restored.geometry(), pin.geometry(), restored.windowHandle().geometry(),
            pin.windowHandle().geometry(), port.frame(restored), port.frame(pin), pin._placement)
        for window in (pin, restored):
            handle = window.windowHandle()
            assert window.geometry() == handle.geometry() == QRect(94, 194, 263, 430), (
                window.geometry(), handle.geometry(), handle.devicePixelRatio())
            assert port.frame(window) == window._placement.frame == Rect(118, 243, 329, 538), (
                port.frame(window), window._placement)
            assert window.devicePixelRatioF() == handle.devicePixelRatio() == 1.25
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
        frozen = port.negotiated(pin).size
        logical = pin.size()
        port.set_cursor((initial.x + 10, initial.y + 10))
        QTest.mousePress(pin, Qt.LeftButton, pos=QPoint(8, 8))
        for x in (*range(1500, 2001, 5), 2450, 4478 if interrupted else 2600):
            port.set_cursor((x, 350))
            send_move(app, pin, Qt.AltModifier)
            assert port.negotiated(pin) == Rect(x - 10, 340, *frozen)
            assert max(abs(a - b) for a, b in zip(port.frame(pin).size, frozen)) <= 1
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
