"""贴图桌面端口。仅在 Windows QPA 实例化 Win32 绑定，消息 ABI 可离屏验证。"""

import ctypes as C
from dataclasses import dataclass
from fractions import Fraction
import sys
from typing import Protocol

from PySide6.QtCore import QPointF, QRect, QSizeF
from PySide6.QtGui import QCursor, QGuiApplication

from .geometry import Desktop, Monitor, Point, Rect, round_px


class DesktopPort(Protocol):
    def snapshot(self) -> Desktop: ...
    def cursor(self) -> Point: ...
    def frame(self, win) -> Rect: ...
    def set_frame(self, win, rect: Rect) -> None: ...
    def decode(self, kind: bytes, message: int) -> "GeometryMessage | None": ...


# Win32 是 LLP64。macOS/Linux 上的 c_long 可能为 64 位，不能用来读 Windows 坐标。
LONG, UINT = C.c_int32, C.c_uint32
HWND, HMONITOR = C.c_void_p, C.c_void_p
WPARAM, LPARAM = C.c_size_t, C.c_ssize_t


class POINT(C.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class SIZE(C.Structure):
    _fields_ = [("cx", LONG), ("cy", LONG)]


class RECT(C.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]

    def copy_rect(self) -> Rect:
        return Rect(self.left, self.top, self.right - self.left, self.bottom - self.top)


class MSG(C.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", UINT),
        ("pt", POINT),
    ]


class WINDOWPOS(C.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("hwndInsertAfter", HWND),
        ("x", LONG),
        ("y", LONG),
        ("cx", LONG),
        ("cy", LONG),
        ("flags", UINT),
    ]


@dataclass(frozen=True)
class GeometryMessage:
    kind: str
    hwnd: int


@dataclass(frozen=True)
class ScaledSize(GeometryMessage):
    dpi: int
    size: Point
    _output: SIZE

    def write_size(self, size: Point) -> tuple[bool, int]:
        self._output.cx, self._output.cy = size
        return True, 1


@dataclass(frozen=True)
class DpiChanged(GeometryMessage):
    dpi: int
    dpi_y: int
    suggested: Rect


@dataclass(frozen=True)
class WindowPosChanging(GeometryMessage):
    _pos: WINDOWPOS

    def correct(
        self, change: DpiChanged, target: Rect, desktop: Desktop, *, current: Rect, negotiated: bool
    ):
        """仅由本次 DPI 事务在 Qt 应用建议框时调用，保留 Z 序、flags 和默认处理。"""
        pos, hint = self._pos, change.suggested
        if negotiated or self.hwnd != change.hwnd or desktop.owner(hint) != desktop.owner(target):
            return
        move = not pos.flags & 0x0002  # SWP_NOMOVE
        size = not pos.flags & 0x0001  # SWP_NOSIZE
        if move and (pos.x, pos.y) != (hint.x, hint.y):
            return
        if size and (pos.cx, pos.cy) != hint.size:
            return
        # NOMOVE/NOSIZE 对应字段无效，应以当前 HWND 的实际值判断最终归属。
        origin = (target.x, target.y) if move else (current.x, current.y)
        effective = Rect(*origin, *(target.size if size else current.size))
        if desktop.owner(effective) != desktop.owner(hint):
            return
        if move:
            pos.x, pos.y = target.x, target.y
        if size:
            pos.cx, pos.cy = target.size


def _decode(kind, message):
    """仅在当前 nativeEvent 栈内访问可写缓冲区。除预协商外，全部放行给 Qt。"""
    if bytes(kind) != b"windows_generic_MSG" or message is None:
        return None
    # PySide 给 nativeEvent 的 VoidPtr 长度为 0，布尔值不能表示地址是否有效。
    address = int(message)
    if not address:
        return None
    msg = MSG.from_address(address)
    hwnd, code, addr = msg.hwnd, msg.message, msg.lParam
    if not hwnd:
        return None
    if code == 0x007E:
        return GeometryMessage("display_change", hwnd)
    if code == 0x001A:
        return GeometryMessage("setting_change", hwnd)
    if not addr:
        return None
    if code == 0x02E4:  # WM_GETDPISCALEDSIZE
        size = SIZE.from_address(addr)
        return ScaledSize("dpi_scaled_size", hwnd, msg.wParam, (size.cx, size.cy), size)
    if code == 0x02E0:  # WM_DPICHANGED 只复制建议框，不保留原生指针。
        return DpiChanged(
            "dpi_changed",
            hwnd,
            msg.wParam & 0xFFFF,
            msg.wParam >> 16 & 0xFFFF,
            RECT.from_address(addr).copy_rect(),
        )
    if code == 0x0046:  # WM_WINDOWPOSCHANGING
        pos = WINDOWPOS.from_address(addr)
        if pos.hwnd == hwnd:
            return WindowPosChanging("window_pos_changing", hwnd, pos)
    return None


class Win32Desktop:
    decode = staticmethod(_decode)

    def __init__(self):
        user = C.WinDLL("user32", use_last_error=True)
        shcore = C.WinDLL("shcore", use_last_error=True)
        self._callback = C.WINFUNCTYPE(LONG, HMONITOR, C.c_void_p, C.POINTER(RECT), LPARAM)
        self._enum = user.EnumDisplayMonitors
        self._enum.argtypes = [C.c_void_p, C.POINTER(RECT), self._callback, LPARAM]
        self._enum.restype = LONG
        self._info = user.GetMonitorInfoW
        self._info.argtypes = [HMONITOR, C.POINTER(_MonitorInfo)]
        self._info.restype = LONG
        self._dpi = shcore.GetDpiForMonitor
        self._dpi.argtypes = [HMONITOR, C.c_int, C.POINTER(UINT), C.POINTER(UINT)]
        self._dpi.restype = LONG
        self._cursor = user.GetCursorPos
        self._cursor.argtypes = [C.POINTER(POINT)]
        self._cursor.restype = LONG
        self._rect = user.GetWindowRect
        self._rect.argtypes = [HWND, C.POINTER(RECT)]
        self._rect.restype = LONG
        self._set = user.SetWindowPos
        self._set.argtypes = [HWND, HWND, LONG, LONG, LONG, LONG, UINT]
        self._set.restype = LONG

    def snapshot(self) -> Desktop:
        # ctypes 回调中的异常不会传回 Python 调用者，查询和报错都放在枚举之后。
        handles = []

        @self._callback
        def collect(handle, hdc, rect, data):
            handles.append(handle)
            return 1

        if not self._enum(None, None, collect, 0):
            raise C.WinError(C.get_last_error())
        monitors = []
        for handle in handles:
            info = _MonitorInfo(C.sizeof(_MonitorInfo))
            if not self._info(handle, C.byref(info)):
                raise C.WinError(C.get_last_error())
            x, y = UINT(), UINT()
            result = self._dpi(handle, 0, C.byref(x), C.byref(y))  # MDT_EFFECTIVE_DPI
            if result < 0:
                raise OSError(result, "GetDpiForMonitor 失败")
            b = info.bounds.copy_rect()
            key = f"{info.device}@{b.x},{b.y},{b.w},{b.h}"
            monitors.append(
                Monitor(key, b, info.work.copy_rect(), Fraction(x.value, 96), (b.x, b.y))
            )
        return Desktop(tuple(monitors))

    def cursor(self) -> Point:
        point = POINT()
        if not self._cursor(C.byref(point)):
            raise C.WinError(C.get_last_error())
        return point.x, point.y

    def frame(self, win) -> Rect:
        r = RECT()
        if not self._rect(int(win.winId()), C.byref(r)):
            raise C.WinError(C.get_last_error())
        return r.copy_rect()

    def set_frame(self, win, rect: Rect) -> None:
        # 首显前只准备 Qt 初始几何，不能为取 winId 提前创建默认大小的 HWND。
        handle = win.windowHandle()
        if handle is None:
            _set_qt_frame(win, rect, self.snapshot())
            return
        flags = 0x0004 | 0x0010 | 0x0200  # SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER
        if not self._set(int(win.winId()), None, rect.x, rect.y, rect.w, rect.h, flags):
            raise C.WinError(C.get_last_error())
        # Windows 换屏时不补发逻辑 Resize。物理宽高未变时 QWidget 可能仍缓存旧 DIP。
        # 只采纳 QWindow 已有的整框，Qt 对相同几何直接返回，不再移动 HWND。
        actual = handle.geometry()
        if win.geometry() != actual:
            win.setGeometry(actual)


class _MonitorInfo(C.Structure):
    _fields_ = [
        ("cbSize", UINT),
        ("bounds", RECT),
        ("work", RECT),
        ("flags", UINT),
        ("device", C.c_wchar * 32),
    ]


def _qt_monitor(screen):
    r, work = screen.geometry(), screen.availableGeometry()
    d = screen.devicePixelRatio()
    origin = r.topLeft()
    # offscreen 保留各屏原生原点。Cocoa 的原点在连续逻辑桌面上。
    native = (
        origin * d
        if sys.platform == "darwin" and QGuiApplication.platformName() == "cocoa"
        else origin
    )
    bounds = Rect(*native.toTuple(), *(r.size() * d).toTuple())
    available = Rect(
        *(native + (work.topLeft() - origin) * d).toTuple(), *(work.size() * d).toTuple()
    )
    return Monitor(screen.name(), bounds, available, Fraction(d), origin.toTuple())


def _qt_frame(monitor, point, size):
    origin = monitor.from_logical(*point.toTuple())
    return Rect(*origin, *(size * float(monitor.dpr)).toTuple())


def _set_qt_frame(win, rect, desktop):
    monitor = desktop.owner(rect)
    x, y, w, h = desktop.to_logical(rect, monitor)
    point = QPointF(float(x), float(y)).toPoint()
    size = QSizeF(float(w), float(h)).toSize()
    work = monitor.work
    # 超大框贴住左上角时 clamp 也可能原样返回。逐轴只纠正 Qt 舍入造成的越界。
    clamped = rect.clamp(work)
    actual = _qt_frame(monitor, point, size)
    if rect.w <= work.w and rect.x == clamped.x and actual.x + actual.w > work.x + work.w:
        point.setX(point.x() - 1)
    if rect.h <= work.h and rect.y == clamped.y and actual.y + actual.h > work.y + work.h:
        point.setY(point.y() - 1)
    target = QRect(point, size)
    handle = win.windowHandle()
    # QWidget 按缓存尺寸判定是否只移动。换屏后若它已是目标大小，setPosition
    # 会沿用 QWindow 的冻结尺寸。先提交完整框，随后 QWidget 同步位置时实窗已命中。
    if (handle is not None and win.isVisible() and handle.devicePixelRatio() == monitor.dpr
            and win.size() == size and handle.size() != size):
        handle.setGeometry(target)
    win.setGeometry(target)


class QtDesktop:
    """非 Windows 与离屏兜底，在提交无边框窗口时同步 Qt 两层几何。"""

    def snapshot(self) -> Desktop:
        return Desktop(tuple(_qt_monitor(s) for s in QGuiApplication.screens()))

    def cursor(self) -> Point:
        pos = QCursor.pos()
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        return _qt_monitor(screen).from_logical(*pos.toTuple())

    def frame(self, win) -> Rect:
        # 换屏时 QWidget 可先收到目标 DIP，QWindow 仍在旧 DPR。矩形与倍率必须同源。
        handle = win.windowHandle()
        surface = handle if handle is not None else win
        r = surface.frameGeometry()
        dpr = surface.devicePixelRatio()
        # QWidget.screen() 会把 PySide 包装归给贴图，销毁时连带清掉截图缓存。
        def rank(m):
            frame = _qt_frame(m, r.topLeft(), r.size())
            return m.dpr == dpr, m.bounds.overlap(frame), -m.bounds.distance2(frame)

        desktop = self.snapshot()
        monitor = max(desktop.monitors, key=rank)
        frame = _qt_frame(monitor, r.topLeft(), r.size())
        widget = win.frameGeometry()
        if r == widget:
            return frame
        # screenChanged 排队期间，QWindow 仍用旧屏整数 DIP 表示新物理框。
        # 仅当新屏上的 QWidget 框经旧屏往返能精确复现读数，才可消除这次量化。
        target = desktop.owner(frame)
        if target.dpr != monitor.dpr:
            candidate = _qt_frame(target, widget.topLeft(), widget.size())
            if monitor.backing_frame(candidate) == frame:
                return candidate
        return frame

    def set_frame(self, win, rect: Rect) -> None:
        _set_qt_frame(win, rect, self.snapshot())

    def decode(self, kind, message):
        return None


def desktop_port() -> DesktopPort:
    if sys.platform == "win32" and QGuiApplication.platformName() == "windows":
        return Win32Desktop()
    return QtDesktop()


class FakeDesktop:
    """模拟物理窗口和同步 PMv2 消息。测试窗口与 nativeEvent 共用消息处理入口。"""

    decode = staticmethod(_decode)

    def __init__(self, desktop: Desktop):
        self._desktop = desktop
        self._cursor = (0, 0)
        self._frames = {}

    def snapshot(self) -> Desktop:
        return self._desktop

    def set_cursor(self, point: Point):
        self._cursor = point

    def cursor(self) -> Point:
        return self._cursor

    def frame(self, win) -> Rect:
        return self._frames[win]

    def set_frame(self, win, rect: Rect) -> None:
        src = self._desktop.owner(self._frames.get(win, rect))
        dst = self._desktop.owner(rect)
        if src.dpr != dst.dpr:
            dpi = round(dst.dpr * 96)
            size = SIZE(*rect.size)
            query = MSG(id(win), 0x02E4, dpi, C.addressof(size))
            answer = win.handle_geometry_message(
                self.decode(b"windows_generic_MSG", C.addressof(query))
            )
            if answer == (True, 1):
                rect = Rect(rect.x, rect.y, size.cx, size.cy)
            else:
                ratio = dst.dpr / src.dpr
                rect = Rect(rect.x, rect.y, round_px(rect.w * ratio), round_px(rect.h * ratio))
            hint = RECT(rect.x, rect.y, rect.x + rect.w, rect.y + rect.h)
            changed = MSG(id(win), 0x02E0, dpi | (dpi << 16), C.addressof(hint))
            win.handle_geometry_message(self.decode(b"windows_generic_MSG", C.addressof(changed)))
        self._frames[win] = rect
