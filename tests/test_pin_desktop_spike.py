"""Windows 实窗探针在独立进程运行，避免继承 pytest 的 offscreen QApplication。"""

import ctypes as C
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows QPA 和真实 HWND")
def test_windows_native_event():
    script = Path(__file__).resolve()
    env = dict(os.environ, QT_QPA_PLATFORM="windows", PYTHONPATH=str(script.parents[1]))
    subprocess.run([sys.executable, str(script)], env=env, timeout=30, check=True)


def check_windows_native_event():
    from ctypes import wintypes as W

    from PySide6.QtCore import Qt, qVersion
    from PySide6.QtWidgets import QApplication, QWidget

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
    received = []

    class Probe(QWidget):
        def nativeEvent(self, kind, message):
            event = port.decode(kind, message)
            if event and event.kind == "dpi_scaled_size":
                received.append((event.dpi, event.size))
                return event.write_size((519, 319))
            return super().nativeEvent(kind, message)

    win = Probe(None, Qt.FramelessWindowHint)
    win.setAttribute(Qt.WA_ShowWithoutActivating)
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
    received.clear()
    send = C.WinDLL("user32", use_last_error=True).SendMessageW
    send.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    send.restype = C.c_ssize_t
    size = W.SIZE(401, 203)
    result = send(int(win.winId()), 0x02E4, 144, C.addressof(size))
    assert received == [(144, (401, 203))]
    assert result == 1 and (size.cx, size.cy) == (519, 319)
    win.close()


KIND = b"windows_generic_MSG"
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
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget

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
    check_windows_native_event()
