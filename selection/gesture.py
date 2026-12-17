"""接收 Windows 复制给后台窗口的原始输入，既不挂钩也不拦截前台消息。"""

import ctypes as C
from ctypes import wintypes as W
import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from . import uia


def spans_lines(points):
    return abs(points[1][1] - points[0][1]) >= 16


class Gesture:
    def __init__(self, double_ms):
        self.double_ms = double_ms
        self.reset()

    def reset(self):
        self.down = self.click = None

    def press(self, hwnd, point, time):
        self.down = hwnd, point, time

    def release(self, hwnd, point, time):
        last = self.click
        down = self.down
        self.reset()
        if not down or not hwnd or hwnd != down[0]:
            return False
        _, origin, start = down
        if uia.is_drag(origin, point):
            return True
        if time - start > self.double_ms:
            return False
        self.click = down
        x, y = origin
        return bool(last and last[0] == hwnd and 0 <= start - last[2] <= self.double_ms
                    and max(abs(x - last[1][0]), abs(y - last[1][1])) <= 4)


class _Device(C.Structure):
    _fields_ = [("page", W.USHORT), ("usage", W.USHORT), ("flags", W.DWORD), ("target", W.HWND)]


class _Header(C.Structure):
    _fields_ = [("kind", W.DWORD), ("size", W.DWORD), ("device", W.HANDLE), ("param", C.c_size_t)]


class _Input(C.Structure):
    # RAWMOUSE 的按钮位从偏移 4 开始，RAWKEYBOARD 的 VKey 在偏移 6。
    _fields_ = [("header", _Header), ("flags", C.c_uint32), ("buttons", W.USHORT),
                ("vkey", W.USHORT), ("tail", C.c_byte * 16)]


if sys.platform == "win32":
    _user = C.WinDLL("user32")
    _user.WindowFromPoint.restype = W.HWND
    _user.GetAncestor.restype = W.HWND


def register(hwnd):
    flags = 0x100 if hwnd else 1  # RIDEV_INPUTSINK / RIDEV_REMOVE
    devices = (_Device * 2)(_Device(1, 2, flags, hwnd), _Device(1, 6, flags, hwnd))
    return _user.RegisterRawInputDevices(devices, 2, C.sizeof(_Device))


def _external(point):
    hwnd = uia.foreground()
    if not hwnd or uia.window_pid(hwnd) == os.getpid():
        return None
    child = _user.WindowFromPoint(W.POINT(*point))
    rect = W.RECT()
    if (child and _user.GetAncestor(W.HWND(child), 2) == hwnd
            and _user.GetWindowRect(W.HWND(hwnd), C.byref(rect))):
        # 拖动自绘标题栏时松开处可能已落在客户区，还要比较按下前后的窗口边界。
        return hwnd, rect.left, rect.top, rect.right, rect.bottom


class Monitor(QWidget):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self._hotkey = None
        self.gesture = Gesture(500)
        self.delay = QTimer(self, singleShot=True)
        self.delay.timeout.connect(self._probe)

    def start(self):
        if sys.platform == "win32":
            self.gesture.double_ms = min(500, _user.GetDoubleClickTime())
        return register(int(self.winId()))

    def stop(self):
        self.reset()
        if not register(None):
            return False
        self.deleteLater()
        return True

    def reset(self):
        self.delay.stop()
        self.gesture.reset()
        self._hotkey = None

    def expect_hotkey(self, vk):
        # WM_HOTKEY 插队到队首，同一次按下的 WM_INPUT 可能随后才到。
        if sys.platform == "win32":
            self._hotkey = vk, _user.GetMessageTime()

    def nativeEvent(self, kind, message):
        msg = W.MSG.from_address(int(message))
        if msg.message == 0xFF:  # WM_INPUT
            data = _Input()
            size = W.UINT(C.sizeof(data))
            if _user.GetRawInputData(W.HANDLE(msg.lParam), 0x10000003, C.byref(data),
                                     C.byref(size), C.sizeof(_Header)) > 0 and size.value <= C.sizeof(data):
                if data.header.kind == 1 and not data.flags & 0x10000:  # 跳过抬键 RI_KEY_BREAK
                    if (self._hotkey and self.controller.timer.isActive()
                            and self._hotkey == (data.vkey, _user.GetMessageTime())):
                        self._hotkey = None
                        return False, 0
                    self.input("key", None, 0)
                elif data.header.kind == 0 and data.buttons:
                    # 同一份 RAWMOUSE 可同时上报滚轮与左键释放。
                    buttons = data.buttons & ~0xC00
                    event = {0: "wheel", 1: "down", 2: "up"}.get(buttons, "other")
                    # Qt 转发的 MSG 不一定保留 pt 和 time，按原消息取有符号的跨屏坐标。
                    pos = _user.GetMessagePos()
                    point = C.c_short(pos).value, C.c_short(pos >> 16).value
                    self.input(event, point, _user.GetMessageTime())
        return False, 0

    def input(self, event, point, time):
        if event == "wheel" and self.gesture.down:
            # 按住左键滚屏扩展选区，仍需等同一窗口内的松手。
            return
        badge = self.controller.badge
        if event in ("down", "up") and badge and badge.isVisible() and self.controller.over_badge(point):
            self.reset()
            return
        if event != "up":
            self.delay.stop()
            self.controller.interrupt()
        if event not in ("down", "up"):
            self.reset()
            return
        window = _external(point)
        if event == "down":
            self.gesture.press(window, point, time)
        else:
            down = self.gesture.down
            if self.gesture.release(window, point, time):
                # 等前台完成选区更新，三击时合并前一次双击。
                points = down[1], point
                self.pending = window[0], points
                self.delay.start(180 if spans_lines(points) else 100)

    def _probe(self):
        self.controller.probe(*self.pending)
