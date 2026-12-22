"""系统托盘：单击截图，右键按创建、贴图、设置与帮助、退出分组。"""

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import QSystemTrayIcon, QMenu

from ui import app_icon, install_theme_updates, menu_icon, round_corners, subscribe_theme

TRAY_TOOLTIP = "GridStruct-V2"

_MENU_GROUPS = (
    (("screenshot", "截图"), ("record", "录制区域"), ("document", "识别文档…"), ("selection", "划词翻译")),
    (("pin", "贴出剪贴板内容"), ("toggle_pins", "隐藏全部贴图"), ("restore_pin_input", "取消所有贴图鼠标穿透")),
    (("settings", "设置"), ("update", "检查更新"), ("about", "关于")),
    (("exit", "退出"),),
)


_ICONS = {
    "screenshot": "screenshot", "record": "record", "document": "scan-text", "selection": "languages",
    "pin": "pin", "toggle_pins": "eye-off", "restore_pin_input": "mouse", "settings": "settings", "update": "download",
    "about": "info", "exit": "x",
}


class _TrayIcon(QSystemTrayIcon):
    hotkeyChanged = Signal(str, str)

    def __init__(self, app, callbacks):
        mode = install_theme_updates(app).icon_mode
        super().__init__(app_icon(mode, compact=True), app)
        self.setToolTip(TRAY_TOOLTIP)
        self._actions = {}
        menu = round_corners(QMenu())
        for group in _MENU_GROUPS:
            items = [(key, text) for key, text in group if key in callbacks]
            if items and self._actions:
                menu.addSeparator()
            for key, text in items:
                action = menu.addAction(text)
                action.triggered.connect(lambda _checked=False, cb=callbacks[key]: cb())
                self._actions[key] = (action, text)
        if "toggle_pins" in self._actions:
            menu.aboutToShow.connect(self._refresh_toggle)
        subscribe_theme(self._refresh_icons)
        self.setContextMenu(menu)
        if "screenshot" in callbacks:
            self.activated.connect(lambda reason: callbacks["screenshot"]() if reason == QSystemTrayIcon.Trigger else None)

    @Slot(str)
    def _refresh_icons(self, _mode):
        for key, (action, _) in self._actions.items():
            action.setIcon(menu_icon(_ICONS[key]))

    def _refresh_toggle(self):
        from pin import pins_hidden

        action, _ = self._actions["toggle_pins"]
        hidden = pins_hidden()
        label = "显示全部贴图" if hidden else "隐藏全部贴图"
        action.setIcon(menu_icon("eye" if hidden else "eye-off"))
        shortcut = action.data()
        action.setText(f"{label}\t{shortcut}" if shortcut else label)
        self._actions["toggle_pins"] = action, label

    def set_hotkey(self, name, shortcut):
        # 制表符后只显示右侧提示，不通过 QAction 再注册一遍快捷键。
        action, label = self._actions[name]
        action.setData(shortcut)
        action.setText(f"{label}\t{shortcut}" if shortcut else label)
        self.hotkeyChanged.emit(name, shortcut)
        if name == "screenshot":
            self.setToolTip(f"{TRAY_TOOLTIP} · 截图 ({shortcut})" if shortcut else TRAY_TOOLTIP)


def create_tray(app, callbacks: dict | None) -> _TrayIcon:
    """只显示有回调的菜单项，调用方负责 show()。"""
    # 主程序在创建托盘后从这份回调表生成全局热键，并统一避开设置页录入状态。
    if callbacks and "pin" in callbacks:
        from pin import toggle_pins
        callbacks.setdefault("toggle_pins", toggle_pins)
    return _TrayIcon(app, callbacks or {})
