"""系统托盘：单击截图，右键按创建、贴图、设置与帮助、退出分组。"""

from PySide6.QtWidgets import QSystemTrayIcon, QMenu

from ui import app_icon

TRAY_TOOLTIP = "GridStruct-V2"

_MENU_GROUPS = (
    (("screenshot", "截图"), ("document", "识别文档…"), ("selection", "划词翻译")),
    (("pin", "从剪贴板贴图 / 文字"), ("restore_pin_input", "恢复所有贴图鼠标操作")),
    (("settings", "设置"), ("update", "检查更新"), ("about", "关于")),
    (("exit", "退出"),),
)


class _TrayIcon(QSystemTrayIcon):
    def __init__(self, app, callbacks):
        super().__init__(app_icon(app.property("theme_mode")), app)
        self.setToolTip(TRAY_TOOLTIP)
        self._actions = {}
        menu = QMenu()
        for group in _MENU_GROUPS:
            items = [(key, text) for key, text in group if key in callbacks]
            if items and self._actions:
                menu.addSeparator()
            for key, text in items:
                action = menu.addAction(text)
                action.triggered.connect(lambda _checked=False, cb=callbacks[key]: cb())
                self._actions[key] = (action, text)
        self.setContextMenu(menu)
        if "screenshot" in callbacks:
            self.activated.connect(lambda reason: callbacks["screenshot"]() if reason == QSystemTrayIcon.Trigger else None)

    def set_hotkey(self, name, shortcut):
        # 制表符后只显示右侧提示，不通过 QAction 再注册一遍快捷键。
        action, label = self._actions[name]
        action.setText(f"{label}\t{shortcut}" if shortcut else label)


def create_tray(app, callbacks: dict | None) -> _TrayIcon:
    """只显示有回调的菜单项，调用方负责 show()。"""
    return _TrayIcon(app, callbacks or {})
