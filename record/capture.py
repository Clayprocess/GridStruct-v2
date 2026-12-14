"""在同一工作线程中抓取物理像素并编码，避免排队积压大帧。"""
from contextlib import ExitStack, contextmanager
import ctypes as c
import logging
from struct import pack
from threading import Condition
from time import monotonic

from PySide6.QtCore import QThread

from .mf_writer import FPS, SECOND, writer


def aligned_region(rect):
    # 只裁右下边缘，不让选区外的信息进入文件。
    return rect.adjusted(0, 0, -(rect.width() % 2), -(rect.height() % 2))


def exclude(window):
    user = c.WinDLL("user32", use_last_error=True)
    if not user.SetWindowDisplayAffinity(c.c_void_p(int(window.winId())), 0x11):
        raise c.WinError(c.get_last_error())


@contextmanager
def desktop(rect):
    """正高度 DIB 与 MFVideoFormat_RGB32 默认的底行在前一致。"""
    user, gdi = c.WinDLL("user32", use_last_error=True), c.WinDLL("gdi32", use_last_error=True)
    for function in (user.GetDC, gdi.CreateCompatibleDC, gdi.CreateDIBSection, gdi.SelectObject):
        function.restype = c.c_void_p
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

        def grab():
            # SRCCOPY | CAPTUREBLT，包含桌面上的分层窗口，由 DWM 排除录制 UI。
            if not gdi.BitBlt(dc, 0, 0, w, h, screen, x, y, 0x40CC0020):
                raise c.WinError(c.get_last_error())
            gdi.GdiFlush()
            return bits

        yield grab


class Recorder(QThread):
    def __init__(self, rect, path):
        super().__init__()
        self.rect, self.path = rect, path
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
            with writer(self.path, self.rect.size().toTuple()) as write, desktop(self.rect) as grab:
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
