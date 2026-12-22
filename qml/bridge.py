"""为嵌入 Widgets 的 Qt Quick 页面提供主题、动效和离线图标。"""

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Slot
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtQuickWidgets import QQuickWidget

from styles import tokens as T
from ui import app_icon_pixmap, icon_image, subscribe_theme
import ui.motion


class _Icons(QQuickImageProvider):
    def __init__(self):
        super().__init__(QQuickImageProvider.Image)

    def requestImage(self, identifier, size, requested):
        mode, role, name = identifier.split("/")
        size.setWidth(requested.width())
        size.setHeight(requested.height())
        if name == "gridstruct":
            return app_icon_pixmap(requested.width(), mode=mode).toImage()
        return icon_image(name, T.GEMINI[mode][role], requested)


class GeminiView(QQuickWidget):
    def __init__(self, source, parent):
        super().__init__(parent)
        self.setResizeMode(QQuickWidget.SizeRootObjectToView)
        self.setFocusPolicy(Qt.StrongFocus)
        self.engine().addImageProvider("icons", _Icons())
        self.rootContext().setContextProperty("hostWindow", None)
        subscribe_theme(self._refresh)
        self.setSource(QUrl.fromLocalFile(str(Path(__file__).parent / source)))
        if self.status() == QQuickWidget.Error:
            raise RuntimeError("\n".join(error.toString() for error in self.errors()))

    # QQuickWidget 的离屏 Quick 窗口不随桌面窗口激活，动效需观察真正的顶层窗口。
    def showEvent(self, event):
        super().showEvent(event)
        self.rootContext().setContextProperty("hostWindow", self.window().windowHandle())

    def hideEvent(self, event):
        self.rootContext().setContextProperty("hostWindow", None)
        super().hideEvent(event)

    @Slot(str)
    def _refresh(self, mode):
        # 传值给上下文，销毁时绑定不依赖另一个 QObject 的析构顺序。
        self.rootContext().setContextProperty("g", {
            **T.GEMINI_METRICS, **T.GEMINI[mode], "mode": mode,
            "duration": T.MOTION_BASE if ui.motion.motion_enabled() else 0,
        })
