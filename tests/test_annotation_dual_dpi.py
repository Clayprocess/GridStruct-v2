"""双屏异缩放下截图交接的窗口归属与标注几何回归。"""

import pytest
from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QTest

from annotate import AnnotationWindow
from annotate.items import ArrowMarkItem
from capture import DesktopCapture, ScreenFrame, ScreenShotWindow
from styles import tokens as T


CASES = [
    ((2560, 1440, 1.0), (1920, 1200, 1.25)),
    ((1920, 1080, 1.5), (2560, 1440, 1.25)),
]


def _pixmap(size, dpr):
    image = QPixmap(round(size[0] * dpr), round(size[1] * dpr))
    image.setDevicePixelRatio(dpr)
    image.fill(QColor(T.PAPER_BACKGROUND))
    return image


@pytest.mark.parametrize("first, second", CASES)
def test_freeze_background_never_chains_transient_parent(qapp, monkeypatch, first, second):
    from capture.overlay import _ScreenOverlay

    primary = qapp.primaryScreen()
    secondary = object()
    frames = [
        ScreenFrame(primary, QRect(0, 0, first[0], first[1]), _pixmap(first[:2], first[2]), QPoint()),
        ScreenFrame(secondary, QRect(first[0], 0, second[0], second[1]), _pixmap(second[:2], second[2]),
                    QPoint(first[0], 0)),
    ]
    monkeypatch.setattr(_ScreenOverlay, "setScreen", lambda *_: None)
    controller = ScreenShotWindow(DesktopCapture(frames), keep_open=True)
    try:
        controller.confirm = lambda: True
        windows = controller.freeze_background()
        assert windows == tuple(controller._windows)
        assert all(window.windowHandle().transientParent() is None for window in windows)
        assert all(window.windowHandle().flags() & Qt.WindowDoesNotAcceptFocus for window in windows)
    finally:
        controller.close()


@pytest.mark.parametrize("first, second", CASES)
@pytest.mark.parametrize("screen_index", [0, 1])
def test_annotation_toolbar_and_arrow_keep_full_scene(qapp, first, second, screen_index):
    # 用两个真实 QScreen 句柄中的主屏建立 HWND，异缩放组合由参数覆盖；画布尺寸仍由 pixmap DPR 决定。
    screen = qapp.primaryScreen()
    dpr = (first, second)[screen_index][2]
    size = (600, 360)
    pixmap = _pixmap(size, dpr)
    window = AnnotationWindow(pixmap, QPoint(30, 30), target_screen=screen,
                              capture_region=QRect(30, 30, size[0], size[1]))
    try:
        window.show()
        qapp.processEvents()
        assert window.isVisible() and window._toolbar.isVisible()
        assert window.windowHandle().screen() is screen
        expected = QRectF(0, 0, size[0], size[1])
        assert window._canvas.sceneRect() == expected
        assert window.geometry().size() == QSize(size[0] + 2, size[1] + 2)

        viewport = window._canvas.viewport()
        window.select_tool("arrow")
        start = QPoint(20, 20)
        end = QPoint(round(size[0] * 0.95), round(size[1] * 0.95))
        QTest.mousePress(viewport, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(viewport, end)
        QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, end)
        qapp.processEvents()
        arrows = [item for item in window._canvas.scene().items() if isinstance(item, ArrowMarkItem)]
        assert arrows and max(item.sceneBoundingRect().right() for item in arrows) >= end.x() - 2
        window.select_tool("rect")
        qapp.processEvents()
        assert window.isVisible() and window._toolbar.isVisible()
    finally:
        window.close()
        qapp.processEvents()
