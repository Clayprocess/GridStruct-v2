"""为嵌入 Widgets 的 Qt Quick 页面提供主题、动效和 Lucide 图标。"""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, Slot
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtQuickWidgets import QQuickWidget

from styles import tokens as T
from ui import subscribe_theme, tinted_icon
import ui.motion


class _Icons(QQuickImageProvider):
    def __init__(self):
        super().__init__(QQuickImageProvider.Image)

    def requestImage(self, identifier, size, requested):
        mode, role, name = identifier.split("/")
        size.setWidth(T.ICON_SIZE)
        size.setHeight(T.ICON_SIZE)
        icon = tinted_icon(name, T.GEMINI[mode][role], T.ICON_SIZE)
        return icon.pixmap(QSize(T.ICON_SIZE, T.ICON_SIZE), requested.width() / T.ICON_SIZE).toImage()


class GeminiView(QQuickWidget):
    def __init__(self, source, parent):
        super().__init__(parent)
        self.setResizeMode(QQuickWidget.SizeRootObjectToView)
        self.setFocusPolicy(Qt.StrongFocus)
        self.engine().addImageProvider("lucide", _Icons())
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
