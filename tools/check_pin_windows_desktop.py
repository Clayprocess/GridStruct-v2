"""真实 PMv2 桌面上的贴图 HWND 冒烟。单屏不代表已验收异 DPI 拖动。"""

import ctypes as C
from ctypes import wintypes as W
from fractions import Fraction
import os
from pathlib import Path
import sys
from unittest.mock import patch

if sys.platform == "win32":
    os.environ["QT_QPA_PLATFORM"] = "windows"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, Qt, qInstallMessageHandler, qVersion
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from dpi import initialize_dpi_awareness
from pin import PinTextWindow, PinWindow
from pin.desktop import Win32Desktop
from pin.geometry import Rect, layout, round_px
from styles import tokens as T
from ui import set_topmost


def bind(user, name, result, *args):
    function = getattr(user, name)
    function.restype = result
    function.argtypes = list(args)
    return function


class Native:
    def __init__(self):
        user = C.WinDLL("user32", use_last_error=True)
        self.desktop = bind(user, "OpenInputDesktop", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
        self.close = bind(user, "CloseDesktop", W.BOOL, W.HANDLE)
        self.context = bind(user, "GetWindowDpiAwarenessContext", C.c_void_p, W.HWND)
        self.thread = bind(user, "GetThreadDpiAwarenessContext", C.c_void_p)
        self.equal = bind(user, "AreDpiAwarenessContextsEqual", W.BOOL, C.c_void_p, C.c_void_p)
        self.dpi = bind(user, "GetDpiForWindow", W.UINT, W.HWND)
        self.visible = bind(user, "IsWindowVisible", W.BOOL, W.HWND)
        self.client = bind(user, "GetClientRect", W.BOOL, W.HWND, C.POINTER(W.RECT))
        self.origin = bind(user, "ClientToScreen", W.BOOL, W.HWND, C.POINTER(W.POINT))
        self.outer = bind(user, "GetWindowRect", W.BOOL, W.HWND, C.POINTER(W.RECT))
        self.foreground = bind(user, "GetForegroundWindow", W.HWND)
        self.at = bind(user, "WindowFromPoint", W.HWND, W.POINT)
        self.previous = bind(user, "GetWindow", W.HWND, W.HWND, W.UINT)
        self.send = bind(user, "SendMessageW", C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    def check(self, pin):
        hwnd = int(pin.winId())
        assert self.visible(hwnd) and self.equal(self.context(hwnd), -4)
        client, frame, origin = W.RECT(), W.RECT(), W.POINT()
        assert self.client(hwnd, C.byref(client)) and self.origin(hwnd, C.byref(origin))
        assert self.outer(hwnd, C.byref(frame))
        actual = Rect(frame.left, frame.top, frame.right - frame.left, frame.bottom - frame.top)
        assert actual == Rect(origin.x, origin.y, client.right, client.bottom)
        placement = pin._placement
        monitor = placement.monitor
        handle = pin.windowHandle()
        d = handle.devicePixelRatio()
        assert d == pin.devicePixelRatioF() == monitor.dpr == Fraction(self.dpi(hwnd), 96)
        assert pin.geometry() == pin.frameGeometry() == handle.geometry() == handle.frameGeometry()
        # 整数 DIP 不一定能表示每个物理原点，layered window 只能按本屏往返量化。
        assert actual in (placement.frame, monitor.backing_frame(placement.frame)), (actual, placement)
        projected = monitor.from_logical(*pin.pos().toTuple())
        assert actual == Rect(*projected, *(pin.size() * d).toTuple()), (actual, pin.geometry(), d)
        if pin.kind == "image":
            view = pin._content
            for x, y in ((0, 0), (241, 0), (0, 143), (241, 143)):
                point = view.viewportTransform().map(QPointF(x, y) / 1.5) * d
                assert (point - QPointF(7 + x, 7 + y)).manhattanLength() < 1e-6, point

    def negotiate(self, pin):
        hwnd = int(pin.winId())
        spec = pin._placement.layout.spec
        for dpi in (120, 144, 192):
            size = W.SIZE(401, 203)
            result = self.send(hwnd, 0x02E4, dpi, C.addressof(size))
            expected = layout(spec, Fraction(dpi, 96)).window
            assert result == 1 and (size.cx, size.cy) == expected, (result, size.cx, size.cy, expected)
            print(f"PASS {pin.kind} HWND={hwnd} WM_GETDPISCALEDSIZE {dpi} -> {expected}")


def pump():
    QApplication.processEvents()
    QTest.qWait(35)
    QApplication.processEvents()


def exercise(native, pin, monitors):
    pin.setAttribute(Qt.WA_ShowWithoutActivating)
    pin.show()
    pump()
    assert isinstance(pin._port, Win32Desktop)
    native.negotiate(pin)
    # 屏内点、重复点、跨屏和回程都走业务入口。每次检查两轮，排除迟到回写。
    with patch.object(pin._port, "set_frame", wraps=pin._port.set_frame) as commit:
        for monitor in (*monitors, monitors[0]):
            x, y, _, _ = pin._desktop.to_logical(monitor.work, monitor)
            for dx in (50, 80, 80, 50):
                pos = QPoint(round_px(x) + dx, round_px(y) + 70)
                before = pin._placement
                hwnd = int(pin.winId())
                z = native.previous(hwnd, 3)  # GW_HWNDPREV
                foreground = native.foreground()
                opacity = pin.windowOpacity()
                commit.reset_mock()
                pin.move_content_to(pos)
                assert pin._placement.monitor == monitor
                # 纯移动未必触发重绘。先查原生落点，再让 Qt 提交 layered window 的整数 DIP 投影。
                frame = pin._placement.frame
                assert pin._port.frame(pin) in (frame, monitor.backing_frame(frame))
                pin.repaint()
                for _ in range(2):
                    pump()
                    native.check(pin)
                    assert int(pin.winId()) == hwnd and native.previous(hwnd, 3) == z
                    assert native.foreground() == foreground and pin.windowOpacity() == opacity == 1
                    assert commit.call_count == int(pin._placement.frame != before.frame)
    # 工作台借用再归还层级后，系统仍须把内容区的点击交给同一张贴图。
    rect = W.RECT()
    assert native.outer(hwnd, C.byref(rect))
    center = W.POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    assert native.at(center) == hwnd
    set_topmost(pin, False)
    pump()
    set_topmost(pin, True)
    pump()
    assert native.at(center) == hwnd
    pin._allow_close = True
    pin.close()
    pump()


def main():
    require_mixed = "--require-mixed-dpi" in sys.argv
    if sys.platform != "win32":
        if require_mixed:
            raise SystemExit("需要真实 Windows 异 DPI 双屏")
        print("UNSUPPORTED Windows HWND / mixed-DPI desktop (non-Windows)")
        return
    initialize_dpi_awareness()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    native = Native()
    assert app.platformName() == "windows" and native.equal(native.thread(), -4)
    desktop = native.desktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not desktop:
        raise C.WinError(C.get_last_error())
    assert native.close(desktop)
    monitors = Win32Desktop().snapshot().monitors
    assert monitors and all(m.work.w > 0 and m.work.h > 0 for m in monitors)
    print(f"Qt {qVersion()} PMv2 screens={len(monitors)}", flush=True)
    for m in monitors:
        print(f"{m.key} DPI={m.dpr * 96} scale={float(m.dpr):.0%} work={m.work}")
    errors = []

    def record(kind, context, message):
        print(message, file=sys.stderr)
        if "UpdateLayeredWindowIndirect" in message or "Unable to set geometry" in message:
            errors.append(message)

    previous = qInstallMessageHandler(record)
    sentinel = QWidget()
    try:
        sentinel.show()
        pump()
        assert native.visible(int(sentinel.winId())), "缺少可见 Windows 桌面"
        source = QPixmap(241, 143)
        source.fill(T.PAPER_BACKGROUND)
        source.setDevicePixelRatio(1.5)
        with patch("ui.motion.motion_enabled", return_value=False):
            exercise(native, PinWindow(source), monitors)
            exercise(native, PinTextWindow("GridStruct 123"), monitors)
    finally:
        sentinel.close()
        qInstallMessageHandler(previous)
    assert not errors, errors
    print("PASS HWND / client / QWidget / QWindow / non-activating move / layered window")
    if len({m.dpr for m in monitors}) < 2:
        if require_mixed:
            raise SystemExit("需要两台实际缩放不同的显示器")
        print("UNSUPPORTED mixed-DPI crossing (requires two different display scales)")
    else:
        print("PASS mixed-DPI programmatic moves")
    print("UNTESTED physical mouse dragging and desktop compositor frame-by-frame capture")


if __name__ == "__main__":
    main()
