"""在同一工作线程中抓取物理像素并编码，避免排队积压大帧。"""
from contextlib import ExitStack, contextmanager
import ctypes as c
import logging
import sys
from struct import pack
from threading import Condition
from time import monotonic

from PySide6.QtCore import QPoint, QRect, QThread
from PySide6.QtGui import QGuiApplication

from styles import tokens as T
from .mf_writer import FPS, SECOND, writer


def aligned_region(rect):
    # 只裁右下边缘，不让选区外的信息进入文件。
    return rect.adjusted(0, 0, -(rect.width() % 2), -(rect.height() % 2))


def screen_pixels(manager, screen):
    geometry = screen.geometry()
    # 分数 DPI 整屏宽高已取整。用光标坐标的屏内钳制取真实最后一列和一行。
    last = manager.logical_to_physical(geometry.bottomRight() + QPoint(1, 1), screen)
    return QRect(manager.logical_to_physical(geometry.topLeft(), screen), last)


def capture_regions(manager, region, pixels):
    """外接矩形只决定编码尺寸。采集范围必须先用逻辑选区逐屏相交。"""
    bounds, parts = QRect(), []
    for screen in manager.screens:
        geometry = screen.geometry()
        area = region.intersected(geometry)
        if area.isEmpty():
            continue
        native = screen_pixels(manager, screen)
        if pixels is not None and area == region:
            part = pixels.intersected(native)
        else:
            part = manager.logical_rect_to_physical(area, screen)
            if area.right() == geometry.right():
                part.setRight(native.right())
            if area.bottom() == geometry.bottom():
                part.setBottom(native.bottom())
            if pixels is not None:
                part = part.intersected(pixels)
        if not part.isEmpty():
            parts.append(part)
            bounds = bounds.united(part)
    bounds = aligned_region(bounds)
    return bounds, [part.intersected(bounds) for part in parts if part.intersects(bounds)]


def exclude(window):
    user = c.WinDLL("user32", use_last_error=True)
    if not user.SetWindowDisplayAffinity(c.c_void_p(int(window.winId())), 0x11):
        raise c.WinError(c.get_last_error())


class _CursorInfo(c.Structure):
    _fields_ = [("size", c.c_uint32), ("flags", c.c_uint32), ("handle", c.c_void_p),
                ("x", c.c_int32), ("y", c.c_int32)]


class _IconInfo(c.Structure):
    _fields_ = [("icon", c.c_int32), ("hot_x", c.c_uint32), ("hot_y", c.c_uint32),
                ("mask", c.c_void_p), ("color", c.c_void_p)]


def _draw_cursor(user, gdi, dc, rect, parts):
    # PerMonitorV2 下 GetCursorInfo 和 BitBlt 都是桌面物理坐标，不能再乘屏幕缩放。
    cursor = _CursorInfo(c.sizeof(_CursorInfo))
    if not user.GetCursorInfo(c.byref(cursor)) or cursor.flags != 1:  # CURSOR_SHOWING
        return
    if not any(part.contains(cursor.x, cursor.y) for part in parts):
        return
    handle = c.c_void_p(cursor.handle)
    info = _IconInfo()
    if not user.GetIconInfo(handle, c.byref(info)):
        return
    # 光标句柄归系统，GetIconInfo 返回的位图副本归调用方。
    gdi.DeleteObject(c.c_void_p(info.mask))
    if info.color:
        gdi.DeleteObject(c.c_void_p(info.color))
    user.DrawIconEx(dc, cursor.x - rect.x() - info.hot_x, cursor.y - rect.y() - info.hot_y,
                    handle, 0, 0, 0, None, 3)  # DI_NORMAL，保留原始光标尺寸


def _clip_parts(gdi, dc, rect, parts):
    # DIB 会跨帧复用。把裁剪区一次性设为各屏采集块的并集，禁止光标尾部在空隙留影。
    gdi.CreateRectRgn.restype = c.c_void_p
    with ExitStack() as cleanup:
        region = c.c_void_p(gdi.CreateRectRgn(0, 0, 0, 0))
        if not region:
            raise c.WinError(c.get_last_error())
        cleanup.callback(gdi.DeleteObject, region)
        for part in parts:
            x, y, w, h = part.translated(-rect.topLeft()).getRect()
            chunk = c.c_void_p(gdi.CreateRectRgn(x, y, x + w, y + h))
            if not chunk:
                raise c.WinError(c.get_last_error())
            cleanup.callback(gdi.DeleteObject, chunk)
            if not gdi.CombineRgn(region, region, chunk, 2):  # RGN_OR
                raise c.WinError(c.get_last_error())
        if not gdi.SelectClipRgn(dc, region):
            raise c.WinError(c.get_last_error())


@contextmanager
def desktop(rect, parts, capture_cursor=True):
    """正高度 DIB 与 MFVideoFormat_RGB32 默认的底行在前一致。"""
    user, gdi = c.WinDLL("user32", use_last_error=True), c.WinDLL("gdi32", use_last_error=True)
    for function in (user.GetDC, gdi.CreateCompatibleDC, gdi.CreateDIBSection, gdi.SelectObject):
        function.restype = c.c_void_p
    draw_cursor = capture_cursor and sys.platform == "win32" and QGuiApplication.platformName() == "windows"
    x, y, w, h = rect.getRect()
    info = pack("<IiiHH6I", 40, w, h, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = c.c_void_p()
    with ExitStack() as cleanup:
        screen = c.c_void_p(user.GetDC(None))
        if not screen:
            raise c.WinError(c.get_last_error())
        cleanup.callback(user.ReleaseDC, None, screen)
        dc = c.c_void_p(gdi.CreateCompatibleDC(screen))
        if not dc:
            raise c.WinError(c.get_last_error())
        cleanup.callback(gdi.DeleteDC, dc)
        bitmap = c.c_void_p(gdi.CreateDIBSection(screen, info, 0, c.byref(bits), None, 0))
        if not bitmap:
            raise c.WinError(c.get_last_error())
        cleanup.callback(gdi.DeleteObject, bitmap)
        old = c.c_void_p(gdi.SelectObject(dc, bitmap))
        if not old:
            raise c.WinError(c.get_last_error())
        cleanup.callback(gdi.SelectObject, dc, old)
        # 复用同一块 DIB，未选中的间隙仅初始化一次，以后没有任何 BitBlt 会写入。
        if parts != [rect]:
            if draw_cursor:
                _clip_parts(gdi, dc, rect, parts)
            background = bytes((*reversed(T.CAPTURE_BACKGROUND), 0))
            c.memmove(bits, background * (w * h), w * h * 4)

        def grab():
            # SRCCOPY | CAPTUREBLT，包含桌面上的分层窗口，由 DWM 排除录制 UI。
            for part in parts:
                sx, sy, width, height = part.getRect()
                if not gdi.BitBlt(dc, sx - x, sy - y, width, height, screen, sx, sy, 0x40CC0020):
                    raise c.WinError(c.get_last_error())
            if draw_cursor:
                _draw_cursor(user, gdi, dc, rect, parts)
            gdi.GdiFlush()
            return bits

        yield grab


class Recorder(QThread):
    def __init__(self, rect, parts, path, capture_cursor=True):
        super().__init__()
        self.rect, self.path = rect, path
        self.parts = parts
        self.capture_cursor = capture_cursor
        self.error = ""
        self._condition = Condition()
        self._paused_at = None
        self._start = monotonic()
        self._done = False
        self.duration = 0

    @property
    def paused(self):
        return self._paused_at is not None

    def toggle(self):
        with self._condition:
            if self.paused:
                self._start += monotonic() - self._paused_at
                self._paused_at = None
            else:
                self._paused_at = monotonic()
            self._condition.notify()

    def stop(self):
        with self._condition:
            self._done = True
            self._condition.notify()

    def run(self):
        try:
            with (writer(self.path, self.rect.size().toTuple()) as write,
                  desktop(self.rect, self.parts, self.capture_cursor) as grab):
                due = 0
                while True:
                    with self._condition:
                        if self._done:
                            break
                        if self.paused:
                            self._condition.wait()
                            continue
                        elapsed = monotonic() - self._start
                        if elapsed < due:
                            self._condition.wait(due - elapsed)
                            continue
                        # 暂停返回之后不能再去读取桌面。编码在锁外，不阻塞控制条。
                        timestamp = round(elapsed * SECOND) if due else 0
                        due = elapsed + 1 / FPS
                        pixels = grab()
                        self.duration = (timestamp + SECOND // FPS) / SECOND
                    write(pixels, timestamp, SECOND // FPS)
        except OSError as exc:
            logging.exception("录制写入失败")
            self.error = str(exc)
