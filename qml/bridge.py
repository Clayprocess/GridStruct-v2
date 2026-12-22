"""为嵌入 Widgets 的 Qt Quick 页面提供主题、动效和离线图标。"""

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Slot
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtQuickWidgets import QQuickWidget

from styles import tokens as T
from ui import icon_image, subscribe_theme
import ui.motion


class _Icons(QQuickImageProvider):
    def __init__(self):
        super().__init__(QQuickImageProvider.Image)

    def requestImage(self, identifier, size, requested):
        mode, role, name = identifier.split("/")
        size.setWidth(requested.width())
        size.setHeight(requested.height())
        if name == "gridstruct":
            # 关于页的宽度绑定 g.control，requested 已含屏幕缩放。
            return icon_image(name, T.APP_ICON_MARK[mode], requested, logical_size=T.GEMINI_METRICS["control"])
        return icon_image(name, T.GEMINI[mode][role], requested)


class GeminiView(QQuickWidget):
    def __init__(self, source, parent):
        super().__init__(parent)
        self.setResizeMode(QQuickWidget.SizeRootObjectToView)
        self.setFocusPolicy(Qt.StrongFocus)
        self.engine().addImageProvider("icons", _Icons())
        subscribe_theme(self._refresh)
        self.setSource(QUrl.fromLocalFile(str(Path(__file__).parent / source)))
        if self.status() == QQuickWidget.Error:
            raise RuntimeError("\n".join(error.toString() for error in self.errors()))

    @Slot(str)
    def _refresh(self, mode):
        # 传值给上下文，销毁时绑定不依赖另一个 QObject 的析构顺序。
        self.rootContext().setContextProperty("g", {
            **T.GEMINI_METRICS, **T.GEMINI[mode], "mode": mode,
            "duration": T.MOTION_BASE if ui.motion.motion_enabled() else 0,
        })
