"""长截图平台边界。窗口探针与 DIB 使用桌面原生像素坐标。"""

import ctypes
from ctypes import wintypes as W
from functools import cache
import sys
from threading import current_thread, local, main_thread
from typing import NamedTuple

import cv2
import numpy as np
from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication, QImage, QRegion
from shiboken6 import isValid

from .screen import _source_pixels


def native_windows():
    return sys.platform == 'win32' and QGuiApplication.platformName() == 'windows'


class LayoutChangedError(RuntimeError):
    pass


def pixmap_bgra(pm):
    if pm.isNull() or pm.width() <= 0 or pm.height() <= 0:
        raise RuntimeError('无法读取选区')
    image = pm.toImage().convertToFormat(QImage.Format_RGB32)
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


def _opaque_copy(pixels):
    result = pixels.copy(order='C')
    words = result.view(np.uint32).reshape(-1)
    words |= np.uint32(0xFF000000)
    return result


class _DIB:
    def __init__(self, area):
        self.area = area
        self.user = u = ctypes.WinDLL('user32', use_last_error=True)
        self.gdi = g = ctypes.WinDLL('gdi32', use_last_error=True)
        u.GetDC.argtypes, u.GetDC.restype = [W.HWND], W.HDC
        u.ReleaseDC.argtypes = [W.HWND, W.HDC]
        g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [W.HDC], W.HDC
        g.CreateDIBSection.argtypes = [W.HDC, ctypes.c_void_p, W.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       W.HANDLE, W.DWORD]
        g.CreateDIBSection.restype = W.HBITMAP
        g.SelectObject.argtypes, g.SelectObject.restype = [W.HDC, W.HANDLE], W.HANDLE
        g.BitBlt.argtypes = [W.HDC, W.INT, W.INT, W.INT, W.INT, W.HDC, W.INT, W.INT, W.DWORD]
        g.DeleteObject.argtypes = [W.HANDLE]
        g.DeleteDC.argtypes = [W.HDC]
        w, h = area.width(), area.height()
        # BITMAPINFOHEADER：负高度让第一行直接对应选区顶边。32bpp BI_RGB 无调色板。
        header = (W.DWORD * 10)(40, w, -h, (32 << 16) | 1)
        bits = ctypes.c_void_p()
        self.desktop = u.GetDC(None)
        self.dc = self.desktop and g.CreateCompatibleDC(self.desktop)
        self.bitmap = self.dc and g.CreateDIBSection(self.desktop, header, 0, ctypes.byref(bits), None, 0)
        self.previous = self.bitmap and g.SelectObject(self.dc, self.bitmap)
        if not self.previous:
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error
        self.pixels = np.ctypeslib.as_array((ctypes.c_ubyte * (w*h*4)).from_address(bits.value)).reshape(h, w, 4)
        self.bounds = self.virtual_bounds()

    def virtual_bounds(self):
        return tuple(self.user.GetSystemMetrics(i) for i in range(76, 80))

    def grab(self):
        x, y, w, h = self.area.getRect()
        if not self.gdi.BitBlt(self.dc, 0, 0, w, h, self.desktop, x, y, 0x00CC0020) or not self.gdi.GdiFlush():
            raise ctypes.WinError(ctypes.get_last_error())
        # 只返回可复用 DIB 视图；帧所有权复制和 alpha 归一化在 Worker 完成，避免 GUI 扫完整帧。
        return self.pixels

    def close(self):
        if self.previous:
            self.gdi.SelectObject(self.dc, self.previous)
        if self.bitmap:
            self.gdi.DeleteObject(self.bitmap)
        if self.dc:
            self.gdi.DeleteDC(self.dc)
        if self.desktop:
            self.user.ReleaseDC(None, self.desktop)


class RegionGrabber:
    def __init__(self, manager, region, physical_rect=None):
        self.manager, self.region, self.physical_rect = manager, region, physical_rect
        self.epoch = manager.layout_epoch
        self.dib = None
        if native_windows():
            for screen, (logical, physical, dpr) in manager._records.items():
                if not (physical.contains(physical_rect) if physical_rect is not None else logical.contains(region)):
                    continue
                self.screen, self.logical, self.dpr = screen, logical, dpr
                pixels = _source_pixels(region, physical_rect, logical, physical, dpr)
                self.dib = _DIB(pixels.translated(physical.topLeft()))
                break

    def _check(self):
        if self.manager.layout_epoch != self.epoch or (self.dib and (
                not isValid(self.screen) or self.screen.geometry() != self.logical
                or self.screen.devicePixelRatio() != self.dpr or self.dib.virtual_bounds() != self.dib.bounds)):
            raise LayoutChangedError('屏幕已变，请完成或重截')

    def grab_bgra(self, *, normalize=True):
        self._check()
        if self.dib:
            pixels = self.dib.grab()
        else:
            pm = self.manager.capture_region(self.region, self.physical_rect)
            if pm.isNull():
                raise RuntimeError('无法读取选区')
            pixels = pixmap_bgra(pm)
        self._check()
        return _opaque_copy(pixels) if normalize and self.dib else pixels

    def close(self):
        if self.dib:
            self.dib.close()
            self.dib = None


def find_quiet_cursor_point(first_frame_bgra, region, bar_rect, ignored_hwnd):
    """原生坐标。先选最宽低梯度沟槽，再向中心逐级核对窗口，绝不跨窗停泊。"""
    if bar_rect.contains(region):
        return None
    center = region.center()
    if bar_rect.contains(center):
        center = max(QRegion(region) - QRegion(bar_rect), key=lambda r: r.width()*r.height()).center()
    _, expected, expected_leaf = _scroll_window_with_child(WindowProbe(ignored_hwnd, center))
    h, w = first_frame_bgra.shape[:2]
    if w <= 36:
        return center
    top, bottom = min(80, h//4), h-min(64, h//4)
    gray = cv2.cvtColor(first_frame_bgra[top:bottom, 8:w-28], cv2.COLOR_BGRA2GRAY)
    gradient = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    energy = gradient.mean(axis=0)
    quiet = energy <= energy.min()+1
    runs = np.flatnonzero(np.diff(np.r_[False, quiet, False])).reshape(-1, 2)
    left, right = max(runs, key=lambda pair: pair[1]-pair[0])
    x = int((left+right)//2)
    cost = gradient[:, left:right].mean(1) + np.abs(np.arange(len(gray))-len(gray)//2)/len(gray)
    y = top + int(cost.argmin())
    gutter = region.topLeft() + QPoint(round((8+x)*region.width()/w), round(y*region.height()/h))
    for i in range(8):
        point = gutter + (center-gutter)*(i/8)
        if bar_rect.contains(point):
            continue
        try:
            _, owner, owner_leaf = _scroll_window_with_child(WindowProbe(ignored_hwnd, point))
        except OSError:
            continue
        if owner == expected and owner_leaf == expected_leaf:
            return point
    return center


def exclude_window_from_capture(window_id):
    if not native_windows():
        return True
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.SetWindowDisplayAffinity.argtypes = [W.HWND, W.DWORD]
    return bool(user.SetWindowDisplayAffinity(window_id, 0x11))


class WindowProbe(NamedTuple):
    ignored_hwnd: int
    pixel: QPoint | None = None


_window_state = local()


@cache
def _scroll_api():
    from .snap import _win32_api
    user = _win32_api()
    user.SetForegroundWindow.argtypes = [W.HWND]
    return user


def _probe_window(probe):
    if not native_windows():
        raise OSError('当前系统不支持自动滚动')
    from .snap import _window_at
    user = _scroll_api()
    if probe.pixel is None:
        point = W.POINT()
        if not user.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError(ctypes.get_last_error())
        x, y = point.x, point.y
    else:
        x, y = probe.pixel.toTuple()
    # 每次采样都查命中窗口和 IsHungAppWindow，但只在后台停泊时等待 WM_NULL 回应。
    target, _, leaf = _window_at(user, x, y, probe.ignored_hwnd,
                                 check_response=current_thread() is not main_thread())
    if not target:
        raise OSError('选区内没有可响应的滚动窗口')
    return user, target, leaf


def _scroll_window(probe):
    user, target, leaf = _probe_window(probe)
    _window_state.leaf = leaf
    return user, target


def _scroll_window_with_child(probe):
    _window_state.leaf = None
    user, target = _scroll_window(probe)
    return user, target, _window_state.leaf or target


def focus_scroll_target(ignored_hwnd, expected_hwnd=0):
    user, target = _scroll_window(WindowProbe(ignored_hwnd))
    if expected_hwnd and target != expected_hwnd:
        raise OSError('选区中的窗口已经改变')
    user.SetForegroundWindow(target)
    if user.GetForegroundWindow() != target:
        raise OSError('无法激活选区内的滚动窗口')
    return target


def verify_capture_target(expected_hwnd, controls_hwnd, probe_point):
    user, target = _scroll_window(probe_point)
    if target != expected_hwnd or user.GetForegroundWindow() not in (expected_hwnd, controls_hwnd):
        raise OSError('滚动目标窗口已变化')


def verify_scroll_target(expected_hwnd, ignored_hwnd, controls_hwnd=0):
    verify_capture_target(expected_hwnd, controls_hwnd, WindowProbe(ignored_hwnd))


def send_scroll_step(horizontal, notches, injection_tag):
    class MouseInput(ctypes.Structure):
        _fields_ = [('dx', W.LONG), ('dy', W.LONG), ('mouseData', W.DWORD),
                    ('flags', W.DWORD), ('time', W.DWORD), ('extra', ctypes.c_size_t)]

    class Input(ctypes.Structure):
        _fields_ = [('type', W.DWORD), ('mi', MouseInput)]

    user = ctypes.WinDLL('user32', use_last_error=True)
    user.SendInput.argtypes = [W.UINT, ctypes.POINTER(Input), ctypes.c_int]
    user.SendInput.restype = W.UINT
    data = round((120 if horizontal else -120)*notches)
    event = Input(0, MouseInput(0, 0, data, 0x1000 if horizontal else 0x0800, 0, injection_tag))
    if user.SendInput(1, ctypes.byref(event), ctypes.sizeof(Input)) != 1:
        raise OSError(ctypes.get_last_error(), '无法自动滚动该窗口，请手动滚动')
