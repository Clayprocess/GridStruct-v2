"""弹出菜单的圆角：QSS 的 border-radius 只画边框，窗口本身仍是方的，四角会露出方块。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from styles import tokens as T
from .icons import tinted_icon


def menu_icon(name):
    colors = T.GEMINI[QApplication.instance().property("theme_mode") or "light"]
    icon = tinted_icon(name, colors["text"], icon=QIcon())
    tinted_icon(name, colors["text"], icon=icon, mode=QIcon.Active)
    return tinted_icon(name, colors["note"], icon=icon, mode=QIcon.Disabled)


_EDIT_ICONS = {
    "edit-undo": "undo-2", "edit-redo": "redo-2", "edit-cut": "cut", "edit-copy": "copy",
    "edit-paste": "paste", "edit-delete": "trash", "select-all": "select-all", "link-copy": "copy",
}


def prepare_menu(menu):
    # Qt 在编辑框右键时临时创建标准动作。按对象名补图，保留本地化文字、选区和快捷键。
    round_corners(menu)
    for action in menu.actions():
        if key := _EDIT_ICONS.get(action.objectName()):
            action.setIcon(menu_icon(key))


def round_corners(menu):
    menu.setWindowFlags(menu.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
    # 系统阴影是按方形窗口画的，留着会在圆角外再框出一个方影，所以一起关掉。
    menu.setAttribute(Qt.WA_TranslucentBackground)
    return menu
