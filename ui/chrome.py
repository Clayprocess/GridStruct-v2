"""在 QWidget / GeminiView 内容铺满窗口后安装，左栏无需为顶栏让出高度。"""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QEvent, QOperatingSystemVersion, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QRegion
from PySide6.QtWidgets import QApplication, QWidget

from styles import tokens as T
from .primitives import AppButton, HEIGHT, M, SHADOW_SPACE, _colors, _draw_panel


def native_corners():
    # Qt 直接读取系统构建号，避免宿主缺少兼容声明时被报告为 Windows 8。
    version = QOperatingSystemVersion.current()
    return (QApplication.platformName() == "windows" and version.type() == QOperatingSystemVersion.Windows
            and version.microVersion() >= 22000)


def _apply_frame(window):
    # 逐像素透明窗口不能由 DWM 裁圆角。保留系统缩放框，客户区由 BaseDialog 铺满。
    hwnd = wintypes.HWND(window.winId())
    user = ctypes.windll.user32
    GWL_STYLE, WS_THICKFRAME = -16, 0x00040000
    style = user.GetWindowLongW(hwnd, GWL_STYLE)
    if not style & WS_THICKFRAME:
        user.SetWindowLongW(hwnd, GWL_STYLE, style | WS_THICKFRAME)
        # FRAMECHANGED，不移动、缩放、激活或改变叠放顺序。
        user.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)
    DWMWA_WINDOW_CORNER_PREFERENCE = 33
    DWMWCP_DONOTROUND, DWMWCP_ROUND = 1, 2
    preference = wintypes.DWORD(DWMWCP_DONOTROUND if window.isMaximized() else DWMWCP_ROUND)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(
        hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(preference), ctypes.sizeof(preference))


class _DialogSurface(QWidget):
    def paintEvent(self, event):
        if self.window().isMaximized() or native_corners():
            with QPainter(self) as painter:
                painter.fillRect(self.rect(), QColor(_colors()["canvas"]))
        else:
            _draw_panel(self, "canvas", "edge", inset=self.window().contentsMargins().left())


class FramelessChrome(QWidget):
    """仅覆盖外沿、右上角和从 drag_left 开始的空白拖拽区。"""

    def __init__(self, window, *, drag_left=0, rounded=False):
        window.setWindowFlag(Qt.FramelessWindowHint)
        super().__init__(window)
        self._native = native_corners()
        self._shadow = rounded and not self._native
        if not self._native:
            window.setWindowFlag(Qt.NoDropShadowWindowHint)
            window.setAttribute(Qt.WA_TranslucentBackground)
        self._surface = _DialogSurface(window)
        self._surface.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._surface.lower()
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setMouseTracking(True)
        self._drag_left = drag_left
        self._press = None
        self._min = AppButton("最小化", self, kind="icon", icon="minus")
        self._max = AppButton("最大化", self, kind="icon", icon="square")
        self._close = AppButton("关闭", self, kind="icon", icon="x")
        self._close.setObjectName("ChromeClose")
        self._min.clicked.connect(window.showMinimized)
        self._max.clicked.connect(self._toggle)
        self._close.clicked.connect(window.close)
        window.installEventFilter(self)
        self._sync()
        self.show()

    def set_drag_left(self, drag_left):
        if drag_left != self._drag_left:
            self._drag_left = drag_left
            self._sync()

    def _toggle(self):
        window = self.window()
        if window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Show, QEvent.WindowStateChange) and self._native:
            _apply_frame(watched)
        if event.type() in (QEvent.Resize, QEvent.WindowStateChange, QEvent.Show):
            self._sync()
        return False

    def _sync(self):
        window = self.window()
        inset = SHADOW_SPACE if self._shadow and not window.isMaximized() else 0
        window.setContentsMargins(inset, inset, inset, inset)
        self._surface.setGeometry(window.rect())
        self._surface.update()
        self.setGeometry(window.rect())
        self.raise_()
        if window.isMaximized():
            self._max.set_symbol("还原", "copy")
        else:
            self._max.set_symbol("最大化", "square")
        self._grip = T.HAIRLINE if window.isMaximized() else M["tiny"] + inset
        inside = self.rect().adjusted(self._grip, self._grip, -self._grip, -self._grip)
        mask = QRegion(self.rect()) - QRegion(inside)
        top = M["small"] + inset
        for i, button in enumerate((self._close, self._max, self._min), 1):
            button.move(self.width() - top - i * HEIGHT, top)
        start = min(self._drag_left + inset, self._min.x())
        self.setMask(mask | QRegion(QRect(start, 0, self.width() - start, HEIGHT + top + M["small"])))

    def _edges(self, point):
        edges = Qt.Edge(0)
        if self.window().isMaximized():
            return edges
        if point.x() < self._grip:
            edges |= Qt.LeftEdge
        elif point.x() >= self.width() - self._grip:
            edges |= Qt.RightEdge
        if point.y() < self._grip:
            edges |= Qt.TopEdge
        elif point.y() >= self.height() - self._grip:
            edges |= Qt.BottomEdge
        return edges

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and not self._edges(event.position()):
            self._press = None
            self._toggle()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        window = self.window()
        self._press = None
        edges = self._edges(event.position())
        handle = window.windowHandle()
        if edges and handle.startSystemResize(edges):
            return
        if not edges and handle.startSystemMove():
            return
        # 离屏或平台插件不提供系统拖动时，始终用按下时的全局坐标，防止窗口反复跳动。
        initial = window.geometry() if edges else window.frameGeometry()
        self._press = (event.globalPosition().toPoint(), initial, edges)

    def mouseReleaseEvent(self, event):
        self._press = None

    def mouseMoveEvent(self, event):
        if not (event.buttons() & Qt.LeftButton and self._press):
            edges = self._edges(event.position())
            self.setCursor({
                Qt.TopEdge | Qt.LeftEdge: Qt.SizeFDiagCursor,
                Qt.BottomEdge | Qt.RightEdge: Qt.SizeFDiagCursor,
                Qt.BottomEdge | Qt.LeftEdge: Qt.SizeBDiagCursor,
                Qt.TopEdge | Qt.RightEdge: Qt.SizeBDiagCursor,
                Qt.LeftEdge: Qt.SizeHorCursor, Qt.RightEdge: Qt.SizeHorCursor,
                Qt.TopEdge: Qt.SizeVerCursor, Qt.BottomEdge: Qt.SizeVerCursor,
            }.get(edges, Qt.ArrowCursor))
            return
        origin, initial, edges = self._press
        delta = event.globalPosition().toPoint() - origin
        window = self.window()
        if not edges:
            if not window.isMaximized():
                window.move(initial.topLeft() + delta)
            return
        size = initial.size()
        if edges & Qt.LeftEdge:
            size.setWidth(size.width() - delta.x())
        elif edges & Qt.RightEdge:
            size.setWidth(size.width() + delta.x())
        if edges & Qt.TopEdge:
            size.setHeight(size.height() - delta.y())
        elif edges & Qt.BottomEdge:
            size.setHeight(size.height() + delta.y())
        # 到达尺寸上下限时，固定对边，不能让窗口随鼠标继续移动。
        size = size.expandedTo(window.minimumSize()).boundedTo(window.maximumSize())
        rect = QRect(initial.topLeft(), size)
        if edges & Qt.LeftEdge:
            rect.moveRight(initial.right())
        if edges & Qt.TopEdge:
            rect.moveBottom(initial.bottom())
        window.setGeometry(rect)
