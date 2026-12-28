"""截图交接真实窗口冒烟。

Windows 强制使用 ``windows`` QPA 后端并检查 HWND 可见性、owner 和 Z 序。
其他平台保留相同状态机与 scene 几何断言，便于本地离屏回归。
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys

if sys.platform == "win32":
    os.environ["QT_QPA_PLATFORM"] = "windows"
else:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from annotate import AnnotationWindow, FloatPanel
from annotate.items import ArrowMarkItem
from capture import DesktopCapture, ScreenFrame, ScreenShotWindow
from styles import tokens as T


class _NoopOCRService(QObject):
    finished = Signal(object, object, str)
    stage = Signal(object, str)
    active = None


def _pump(app):
    app.processEvents()
    QTest.qWait(20)
    app.processEvents()


def _image(screen):
    geometry = screen.geometry()
    dpr = screen.devicePixelRatio()
    image = QPixmap(round(720 * dpr), round(420 * dpr))
    image.setDevicePixelRatio(dpr)
    image.fill(QColor(T.PAPER_BACKGROUND))
    return geometry, image


def _assert_windows(annotation, toolbar, region, screen):
    assert annotation.isVisible() and toolbar.isVisible()
    assert annotation.windowHandle().screen() is screen
    assert annotation._canvas.sceneRect().getRect() == (0, 0, 720, 420)
    assert annotation.geometry().topLeft() == region.topLeft() - QPoint(1, 1)
    assert annotation.geometry().size().width() == 722
    assert annotation.geometry().size().height() == 422
    assert annotation._toolbar.isVisible()
    assert region.contains(annotation._capture_region)


def _win32_probe(annotation, toolbar):
    if sys.platform != "win32":
        return
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetTopWindow.argtypes = [wintypes.HWND]
    user32.GetTopWindow.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    annotation_hwnd = int(annotation.winId())
    toolbar_hwnd = int(toolbar.winId())
    assert user32.IsWindowVisible(annotation_hwnd)
    assert user32.IsWindowVisible(toolbar_hwnd)
    assert user32.GetWindowLongPtrW(annotation_hwnd, -8) == 0
    assert user32.GetWindowLongPtrW(toolbar_hwnd, -8) == 0

    order = []
    hwnd = user32.GetTopWindow(None)
    while hwnd and len(order) < 4096:
        value = int(hwnd)
        order.append(value)
        hwnd = user32.GetWindow(hwnd, 2)  # GW_HWNDNEXT
    assert toolbar_hwnd in order and annotation_hwnd in order
    assert order.index(toolbar_hwnd) < order.index(annotation_hwnd)

    rect = wintypes.RECT()
    assert user32.GetWindowRect(annotation_hwnd, ctypes.byref(rect))
    dpr = annotation.windowHandle().screen().devicePixelRatio()
    assert rect.right - rect.left == round(annotation.width() * dpr)
    assert rect.bottom - rect.top == round(annotation.height() * dpr)


def main():
    app = QApplication.instance() or QApplication([])
    # 冒烟只覆盖窗口交接，避免为了构造 OCRController 启动常驻 ONNX QThread。
    from ocr import controller as ocr_controller
    ocr_controller._get_service = lambda: _NoopOCRService()
    screen = app.primaryScreen()
    logical, pixmap = _image(screen)
    region = QRect(logical.left() + 30, logical.top() + 30, 720, 420)
    frame = ScreenFrame(screen, logical, pixmap, logical.topLeft())
    overlay = ScreenShotWindow(DesktopCapture([frame]), keep_open=True)
    panel = FloatPanel(mode="light")
    annotation = None
    try:
        overlay.show()
        _pump(app)
        overlay._sel = QRect(region)
        overlay.selection_pixels = QRect(region)
        overlay.confirm()
        overlay.freeze_background()
        panel.show()
        _pump(app)
        annotation = AnnotationWindow(pixmap, region.topLeft(), capture_region=region,
                                     toolbar_pos=panel.main_position(), toolbar=panel,
                                     target_screen=screen)
        annotation.show()
        annotation.raise_()
        annotation.ensure_toolbar_visible()
        _pump(app)
        _assert_windows(annotation, panel, region, screen)
        viewport = annotation._canvas.viewport()
        annotation.select_tool("arrow")
        start, end = QPoint(20, 20), QPoint(684, 398)
        QTest.mousePress(viewport, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(viewport, end)
        QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, end)
        _pump(app)
        arrows = [item for item in annotation._canvas.scene().items() if isinstance(item, ArrowMarkItem)]
        assert arrows and max(item.sceneBoundingRect().right() for item in arrows) >= 682
        _win32_probe(annotation, panel)
        print("annotation windows desktop smoke: PASS", flush=True)
    finally:
        if annotation is not None:
            annotation.close()
        # 复用工具条由 AnnotationWindow 的生命周期统一销毁。
        if panel is not None:
            panel.close()
        overlay.close()
        _pump(app)
        assert not overlay._windows


if __name__ == "__main__":
    main()
