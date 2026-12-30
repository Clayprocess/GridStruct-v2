"""应用完成调色板和 QSS 切换后，通知持有位图或自绘内容的控件。"""

from ctypes import wintypes
import sys

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPlatformSurfaceEvent, QWindow
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from .icons import app_icon
from .menu import prepare_menu
from .taskbar import sync_taskbar, taskbar_mode


class _TaskbarEvents(QAbstractNativeEventFilter):
    def __init__(self, updates):
        super().__init__()
        # 同一次系统切换会广播到多个 HWND，等消息处理完再统一读取注册表。
        self.timer = QTimer(updates)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(updates.refresh_icons)

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message in (0x001A, 0x031A):  # WM_SETTINGCHANGE / WM_THEMECHANGED
                self.timer.start(0)
        return False, 0


_THEME_EVENTS = frozenset((
    QEvent.Show, QEvent.PlatformSurface, QEvent.Polish, QEvent.DynamicPropertyChange,
))


class _ThemeUpdates(QObject):
    changed = Signal(str)
    icon_mode = None

    def eventFilter(self, watched, event):
        t = event.type()
        if t not in _THEME_EVENTS:
            return False
        if t == QEvent.Show:
            if isinstance(watched, QWidget) and watched.windowType() in (Qt.Window, Qt.Dialog):
                if not watched.testAttribute(Qt.WA_SetWindowIcon):
                    watched.setWindowIcon(self.parent().windowIcon())
                if (QGuiApplication.platformName() == "windows" and not watched.parentWidget()
                        and not watched.windowHandle().property("taskbarHwnd")):
                    hwnd = int(watched.winId())
                    watched.windowHandle().setProperty("taskbarHwnd", hwnd)
                    sync_taskbar(hwnd, mode=self.icon_mode)
        elif t == QEvent.PlatformSurface:
            if (isinstance(watched, QWindow)
                    and event.surfaceEventType() == QPlatformSurfaceEvent.SurfaceAboutToBeDestroyed
                    and (hwnd := watched.property("taskbarHwnd"))):
                sync_taskbar(hwnd, clear=True)
                watched.setProperty("taskbarHwnd", None)
        elif t == QEvent.Polish:
            if isinstance(watched, QMenu):
                prepare_menu(watched)
        elif watched is self.parent() and event.propertyName() == b"theme_mode":
            mode = watched.property("theme_mode")
            self.refresh_icons()
            self.changed.emit(mode)
        return False

    def refresh_icons(self):
        app = self.parent()
        mode = taskbar_mode(app.property("theme_mode") or "light")
        if mode == self.icon_mode:
            return
        self.icon_mode = mode
        icon = app_icon(mode)
        app.setWindowIcon(icon)
        # 显式交给任务栏的窗口图标不会继承 QApplication 的变化。
        for window in app.topLevelWidgets():
            if window.windowType() in (Qt.Window, Qt.Dialog) and window.testAttribute(Qt.WA_SetWindowIcon):
                window.setWindowIcon(icon)
                handle = window.windowHandle()
                if handle and (hwnd := handle.property("taskbarHwnd")):
                    sync_taskbar(hwnd, mode=mode)
        for tray in app.findChildren(QSystemTrayIcon):
            tray.setIcon(app_icon(mode, compact=True))


def install_theme_updates(app):
    """两个入口在首次换肤前安装。离屏脚本也可在首次订阅时补装。"""
    updates = app.findChild(_ThemeUpdates, options=Qt.FindDirectChildrenOnly)
    if updates is None:
        updates = _ThemeUpdates(app)
        app.installEventFilter(updates)
        if sys.platform == "win32":
            updates.native_filter = _TaskbarEvents(updates)
            app.installNativeEventFilter(updates.native_filter)
        updates.refresh_icons()
    return updates


def subscribe_theme(slot, *, initial=True):
    """传入接收实际模式的 QObject 实例槽，接收者销毁时由 Qt 断开。"""
    app = QApplication.instance()
    install_theme_updates(app).changed.connect(slot)
    if initial:
        slot(app.property("theme_mode") or "light")
