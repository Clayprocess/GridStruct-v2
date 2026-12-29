"""Windows 实窗探针在独立进程运行，避免继承 pytest 的 offscreen QApplication。"""

import ctypes as C
import os
from pathlib import Path
import subprocess
import sys

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget


KIND = b"windows_generic_MSG"


class DpiProbe(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint)
        self.received = []
        self.trace = []
        self.setAttribute(Qt.WA_ShowWithoutActivating)

    def nativeEvent(self, kind, message):
        from pin.desktop import MSG, Win32Desktop

        # 独立记录回调原值，即使解码器丢掉消息，CI 仍能区分参数与分派错误。
        self.event_type = type(kind).__name__, bytes(kind), type(message).__name__
        if bytes(kind) == KIND:
            raw = MSG.from_address(int(message))
            if raw.message == 0x02E4:
                self.trace.append((raw.hwnd, raw.wParam, raw.wParam & 0xFFFF, raw.wParam >> 16))
        event = Win32Desktop.decode(kind, message)
        if event and event.kind == "dpi_scaled_size":
            self.received.append((event.dpi, event.size))
            return event.write_size((519, 319))
        return super().nativeEvent(kind, message)

    def reset_trace(self):
        self.event_type = None
        self.received.clear()
        self.trace.clear()

    def check_reply(self, hwnd, result, size):
        detail = (
            f"received={self.received!r} result={result!r} size={(size.cx, size.cy)} "
            f"hwnd={hwnd} eventType/bytes/messageType={self.event_type!r} "
            f"hwnd/wParam/low/high={self.trace!r}"
        )
        assert self.received == [(144, (401, 203))], detail
        assert result == 1 and (size.cx, size.cy) == (519, 319), detail
        assert self.trace == [(hwnd, 144, 144, 0)], detail


def test_decode_zero_length_pyside_message_pointer():
    from PySide6.QtCore import QByteArray
    from shiboken6 import VoidPtr

    from pin.desktop import MSG, SIZE, Win32Desktop

    # MSVC 绑定直接调用 QWindow.nativeEvent 会走基类。真实分派由 HWND 探针验证。
    # 跨平台只复现 PySide 回调参数：地址有效，但 VoidPtr 的缓冲区长度为零。
    size = SIZE(401, 203)
    msg = MSG(HWND, 0x02E4, 144, C.addressof(size))
    message = VoidPtr(C.addressof(msg), 0)
    assert len(message) == 0 and int(message) == C.addressof(msg)
    event = Win32Desktop.decode(QByteArray(KIND), message)
    assert event.kind == "dpi_scaled_size" and event.hwnd == HWND
    assert (event.dpi, event.size) == (144, (401, 203))
    assert event.write_size((519, 319)) == (True, 1)
    assert (size.cx, size.cy) == (519, 319)


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows QPA 和真实 HWND")
def test_windows_native_event():
    script = Path(__file__).resolve()
    env = dict(os.environ, QT_QPA_PLATFORM="windows", PYTHONPATH=str(script.parents[1]))
    subprocess.run([sys.executable, str(script)], env=env, timeout=30, check=True)


def check_windows_native_event():
    from ctypes import wintypes as W

    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication

    from dpi import initialize_dpi_awareness
    from pin.desktop import Win32Desktop, desktop_port
    from pin.geometry import Rect

    initialize_dpi_awareness()
    app = QApplication([])
    assert app.platformName() == "windows"
    print("Qt", qVersion())
    port = desktop_port()
    assert isinstance(port, Win32Desktop)
    desktop = port.snapshot()
    assert desktop.monitors and all(m.dpr > 0 and m.work.w > 0 for m in desktop.monitors)
    assert len(port.cursor()) == 2
    win = DpiProbe()
    win.show()
    app.processEvents()
    # 使用独立的 wintypes.MSG 验证真实 ABI，再通过 HWND 实测 Qt 原生分派。
    hwnd = int(win.winId())
    data = W.SIZE(501, 303)
    message = W.MSG(hwnd, 0x02E4, 120, C.addressof(data))
    query = port.decode(KIND, C.addressof(message))
    assert query.hwnd == hwnd and query.size == (501, 303)
    assert query.write_size((403, 207)) == (True, 1)
    assert (data.cx, data.cy) == (403, 207)
    m = desktop.owner(port.frame(win))
    frame = m.backing_frame(Rect(m.work.x + 36, m.work.y + 36, 240, 120))
    port.set_frame(win, frame)
    app.processEvents()
    assert port.frame(win) == frame
    win.reset_trace()
    send = C.WinDLL("user32", use_last_error=True).SendMessageW
    send.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    send.restype = C.c_ssize_t
    size = W.SIZE(401, 203)
    assert int(win.winId()) == hwnd
    result = send(hwnd, 0x02E4, 144, C.addressof(size))
    win.check_reply(hwnd, result, size)
    win.close()


HWND = (1 << (8 * C.sizeof(C.c_void_p) - 2)) + 7


def decode(code, data=None, wparam=0, hwnd=HWND):
    from pin.desktop import MSG, Win32Desktop

    msg = MSG(hwnd, code, wparam, C.addressof(data) if data is not None else 0)
    return Win32Desktop.decode(KIND, C.addressof(msg))


def test_native_abi_and_scaled_size():
    from pin.desktop import MSG, POINT, RECT, SIZE, WINDOWPOS, Win32Desktop

    wide = C.sizeof(C.c_void_p) == 8
    assert C.sizeof(POINT) == C.sizeof(SIZE) == 8
    assert C.sizeof(RECT) == 16
    assert C.sizeof(MSG) == (48 if wide else 28)
    assert C.sizeof(WINDOWPOS) == (40 if wide else 28)
    size = SIZE(501, 303)
    msg = decode(0x02E4, size, 120)
    assert (msg.hwnd, msg.dpi, msg.size) == (HWND, 120, (501, 303))
    assert msg.write_size((519, 321)) == (True, 1)
    assert (size.cx, size.cy) == (519, 321)
    assert Win32Desktop.decode(b"windows_dispatcher_MSG", 1) is None
    assert Win32Desktop.decode(KIND, 0) is None
    assert Win32Desktop.decode(KIND, None) is None
    assert decode(0x02E4) is None
    assert decode(0x02E4, size, 144, hwnd=0) is None
    assert decode(0x0047) is None
    assert decode(0x007E).kind == "display_change"
    assert decode(0x001A).kind == "setting_change"


def test_changed_copies_the_signed_suggestion_without_a_write_path():
    from pin.desktop import RECT
    from pin.geometry import Rect

    rect = RECT(-1920, -20, -1419, 283)
    before = bytes(rect)
    msg = decode(0x02E0, rect, 120 | (144 << 16))
    assert (msg.kind, msg.dpi, msg.dpi_y) == ("dpi_changed", 120, 144)
    assert not hasattr(msg, "write_rect") and bytes(rect) == before
    rect.left = 0
    assert msg.suggested == Rect(-1920, -20, 501, 303)


def two_screens():
    from fractions import Fraction

    from pin.geometry import Desktop, Monitor, Rect

    left = Rect(-1920, 0, 1920, 1200)
    right = Rect(0, 0, 2560, 1440)
    return Desktop(
        (
            Monitor("L", left, left, Fraction(5, 4), (-1920, 0)),
            Monitor("R", right, right, Fraction(1), (0, 0)),
        )
    )


@pytest.mark.parametrize("flags", [0, 1, 2, 3])
def test_position_correction_is_local_to_unnegotiated_change(flags):
    from pin.desktop import RECT, WINDOWPOS
    from pin.geometry import Rect

    hint = RECT(-500, 20, -100, 320)
    change = decode(0x02E0, hint, 120 | (120 << 16))
    pos = WINDOWPOS(HWND, 48, -500, 20, 400, 300, 0x0014 | flags)
    msg = decode(0x0046, pos)
    assert msg.kind == "window_pos_changing"
    desktop = two_screens()
    target = Rect(-501, 21, 399, 299)
    before = bytes(pos)
    msg.correct(change, target, desktop, current=change.suggested, negotiated=True)
    msg.correct(
        change, Rect(100, 20, 399, 299), desktop, current=change.suggested, negotiated=False
    )
    msg.correct(
        decode(0x02E0, hint, hwnd=1), target, desktop, current=change.suggested, negotiated=False
    )
    assert bytes(pos) == before
    msg.correct(change, target, desktop, current=change.suggested, negotiated=False)
    assert (pos.x, pos.y) == ((-500, 20) if flags & 2 else (-501, 21))
    assert (pos.cx, pos.cy) == ((400, 300) if flags & 1 else (399, 299))
    assert pos.flags == 0x0014 | flags and pos.hwndInsertAfter == 48
    assert decode(0x0046, pos, hwnd=1) is None


def test_qt_fallback_roundtrips_frameless_window(qapp):
    from pin.desktop import QtDesktop, desktop_port
    from pin.geometry import Rect

    port = QtDesktop()
    if qapp.platformName() == "offscreen":
        assert isinstance(desktop_port(), QtDesktop)
    assert port.decode(KIND, 1) is None
    assert len(port.cursor()) == 2
    m = port.snapshot().monitors[0]
    win = QWidget(None, Qt.FramelessWindowHint)
    frame = m.backing_frame(Rect(m.work.x + 40, m.work.y + 40, 180, 100))
    port.set_frame(win, frame)
    win.show()
    qapp.processEvents()
    assert port.frame(win) == frame
    win.close()


def test_qt_fallback_125_percent_work_edges():
    script = Path(__file__).resolve()
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="offscreen",
        QT_SCALE_FACTOR="1.25",
        QT_SCREEN_SCALE_FACTORS="1",
        PYTHONPATH=str(script.parents[1]),
    )
    subprocess.run([sys.executable, str(script), "--work-edges"], env=env, timeout=30, check=True)


def check_work_edges():
    from PySide6.QtWidgets import QApplication

    from pin.desktop import QtDesktop
    from pin.geometry import Anchor, PinSpec, Rect, SizeMode, place

    app = QApplication([])
    port = QtDesktop()
    desktop = port.snapshot()
    work = desktop.monitors[0].work
    assert work == Rect(0, 0, 800, 800)
    spec = PinSpec(SizeMode.LOGICAL, content_dip=(176, 112))
    win = QWidget(None, Qt.FramelessWindowHint)
    win.show()
    for x, y in ((799, 799), (0, 799), (799, 0), (0, 0)):
        plan = place(spec, desktop, Anchor(0, 0, x, y), current=None)
        assert plan.frame == Rect(562 if x else 0, 642 if y else 0, 238, 158)
        port.set_frame(win, plan.frame)
        app.processEvents()
        actual = port.frame(win)
        assert actual == Rect(561 if x else 0, 641 if y else 0, 238, 158), actual
        assert actual.clamp(work) == actual
    # 超大轴保留左上原点，另一轴仍须独立纠正取整越界。
    for requested, expected in (
        (Rect(0, 0, 805, 805), Rect(0, 0, 805, 805)),
        (Rect(0, 642, 805, 158), Rect(0, 641, 805, 158)),
        (Rect(562, 0, 238, 805), Rect(561, 0, 238, 805)),
    ):
        port.set_frame(win, requested)
        app.processEvents()
        actual = port.frame(win)
        assert actual == expected, (requested, actual)
    # 拖动时允许跨屏，不能把有意超出工作区的框吸回屏内。
    crossing = Rect(700, 700, 200, 200)
    port.set_frame(win, crossing)
    app.processEvents()
    assert port.frame(win) == crossing
    win.close()


def test_fake_crossing_sends_negotiation_then_copied_change_only_on_dpi_transition():
    from pin.desktop import FakeDesktop
    from pin.geometry import Rect

    port = FakeDesktop(two_screens())
    events = []

    class Probe:
        def handle_geometry_message(self, msg):
            if msg.kind == "dpi_scaled_size":
                events.append((msg.kind, msg.dpi, msg.size))
                return msg.write_size((501, 303))
            events.append((msg.kind, msg.dpi, msg.suggested))
            return False, 0

    first, second = Probe(), Probe()
    start = Rect(-700, 40, 501, 303)
    port.set_frame(first, start)
    port.set_frame(second, start)
    port.set_cursor((100, 130))
    assert port.cursor() == (100, 130)
    port.set_frame(first, Rect(-240, 30, 500, 310))
    port.set_frame(first, Rect(0, 30, 501, 303))
    assert port.frame(first) == Rect(0, 30, 501, 303)
    assert port.frame(second) == start
    port.set_frame(first, start)
    assert events == [
        ("dpi_scaled_size", 96, (500, 310)),
        ("dpi_changed", 96, Rect(-240, 30, 501, 303)),
        ("dpi_scaled_size", 120, (501, 303)),
        ("dpi_changed", 120, start),
    ]


def test_fake_unhandled_query_uses_linear_scaling_and_never_writes_the_hint():
    from pin.desktop import FakeDesktop
    from pin.geometry import Rect

    port = FakeDesktop(two_screens())
    events = []

    class Probe:
        def handle_geometry_message(self, msg):
            events.append(msg.kind)
            return False, 0

    win = Probe()
    port.set_frame(win, Rect(0, 60, 402, 202))
    port.set_frame(win, Rect(-600, 60, 402, 202))
    assert events == ["dpi_scaled_size", "dpi_changed"]
    assert port.frame(win) == Rect(-600, 60, 503, 253)


@pytest.mark.parametrize("angle", (0, 90, 180, 270))
def test_qt_scene_transform_renders_odd_image_pixel_for_pixel(angle):
    from fractions import Fraction

    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QImage, QPainter, QTransform

    from pin.geometry import PinSpec, SizeMode, layout

    w, h = 31, 19
    # 每行图案不同，首末行列的错位、裁切与重采样都能逐像素检出。
    pixels = bytes((i * 71 + i // w) % 256 for i in range(w * h))
    source = QImage(pixels, w, h, w, QImage.Format_Grayscale8).copy()
    expected = source.transformed(QTransform().rotate(angle))
    source.setDevicePixelRatio(1.75)
    spec = PinSpec(SizeMode.PHYSICAL, (w, h), 1.75, rotation=angle)
    for dpr in (1, 1.25, 1.5, 1.75, 2, 2.25):
        plan = layout(spec, Fraction(dpr))
        target = QImage(*plan.window, QImage.Format_Grayscale8)
        target.fill(0)
        target.setDevicePixelRatio(dpr)
        with QPainter(target) as painter:
            painter.setTransform(QTransform(*plan.scene_transform()))
            painter.drawImage(QPointF(0, 0), source)
        r = plan.content
        actual = target.copy(r.x, r.y, r.w, r.h)
        actual.setDevicePixelRatio(1)
        assert actual == expected


def test_position_correction_does_not_change_owner_with_partial_flags():
    from pin.desktop import RECT, WINDOWPOS
    from pin.geometry import Rect

    hint = RECT(-400, 20, -100, 320)
    change = decode(0x02E0, hint, 120 | (120 << 16))
    # 两个整框同属左屏，但只改横坐标会导致多数面积跳到右屏。
    pos = WINDOWPOS(HWND, 0, -400, 20, 300, 300, 1)
    msg = decode(0x0046, pos)
    msg.correct(
        change, Rect(-100, 20, 150, 300), two_screens(), current=change.suggested, negotiated=False
    )
    assert pos.x == -400


if __name__ == "__main__":
    if "--work-edges" in sys.argv:
        check_work_edges()
    else:
        check_windows_native_event()
