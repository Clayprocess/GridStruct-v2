"""只展示已通过检查的选区，点击后才打开会激活的译文卡。"""

import ctypes as C
from ctypes import wintypes as W
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from qml import GeminiView
from styles import tokens as T
from .card import _anchor, placement


class SelectionBadge(GeminiView):
    def __init__(self, translate):
        super().__init__("selection/Badge.qml", None)
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_AlwaysShowToolTips)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.setClearColor(QColor(T.GEMINI_METRICS["clear"]))
        self.setFixedSize(28, 28)
        self.selection = None
        self.timeout = QTimer(self, interval=4500, singleShot=True)
        self.timeout.timeout.connect(self.dismiss)
        self.root = self.rootObject()
        self.root.translate.connect(translate)
        self.root.faded.connect(self.hide)

    def nativeEvent(self, kind, message):
        if sys.platform == "win32" and W.MSG.from_address(int(message)).message == 0x21:
            return True, 3  # WM_MOUSEACTIVATE → MA_NOACTIVATE，点击仍交给按钮。
        return super().nativeEvent(kind, message)

    def present(self, selection, point):
        screen, anchor = _anchor((*point, 1, 1))
        self.winId()
        self.windowHandle().setScreen(screen)
        if QApplication.platformName() == "windows":
            user = C.windll.user32
            hwnd = W.HWND(int(self.winId()))
            style = user.GetWindowLongW(hwnd, -20)
            user.SetWindowLongW(hwnd, -20, style | 0x08000000)  # WS_EX_NOACTIVATE
            if not user.GetWindowLongW(hwnd, -20) & 0x08000000:
                return
        self.setGeometry(placement(anchor, screen.availableGeometry(), self.size()))
        self.root.reset()
        self.selection = selection
        self.show()
        self.timeout.start()

    def dismiss(self, immediate=False):
        self.selection = None
        self.timeout.stop()
        if immediate:
            self.root.reset()
            self.hide()
        elif self.isVisible():
            self.root.dismiss()
