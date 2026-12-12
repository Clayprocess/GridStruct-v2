"""实绘贴图、托盘和文字菜单，检查主题切换、动作图标和中性选中底。"""

import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QTextEdit

from check_pin_interactions import sample
from pin.window import PinWindow, PinTextWindow
from styles import apply_theme, tokens as T
from tray import create_tray
from ui import install_theme_updates


def check_menu(menu, mode):
    menu.popup(QPoint())
    actions = [a for a in menu.actions() if not a.isSeparator()]
    assert actions
    for action in actions:
        if not action.text().removesuffix("%").isdigit():
            assert not action.icon().isNull(), action.text()
    current = next(a for a in actions if a.isEnabled() and not a.isChecked())
    menu.setActiveAction(current)
    QApplication.processEvents()
    image = menu.grab().toImage()
    assert menu.testAttribute(Qt.WA_TranslucentBackground)
    assert image.pixelColor(0, 0).alpha() < 128
    for action in actions:
        row = menu.actionGeometry(action)
        assert row.height() >= 30, (action.text(), row)
        if action == current or action.isChecked():
            role = "selected" if action.isChecked() else "hover"
            color = QColor(T.GEMINI[mode][role])
            y = row.center().y()
            assert sum(image.pixelColor(x, y) == color for x in range(row.left(), row.right())) > row.width() // 3
    menu.close()


def main():
    app = QApplication([])
    install_theme_updates(app)
    apply_theme(app, "light")
    tray = create_tray(app, dict.fromkeys(
        ("screenshot", "document", "selection", "pin", "restore_pin_input", "settings", "update", "about", "exit"),
        lambda: None))
    tray.set_hotkey("screenshot", "Ctrl+1")
    editor = QTextEdit("GridStruct")
    editor.selectAll()
    for mode in ("light", "dark"):
        apply_theme(app, mode)
        check_menu(tray.contextMenu(), mode)
        assert tray.contextMenu().actions()[0].text().endswith("Ctrl+1")
        check_menu(editor.createStandardContextMenu(), mode)
        for window in (PinWindow(sample()), PinTextWindow("GridStruct")):
            window.show()
            app.processEvents()
            menu = window._build_menu()
            check_menu(menu, mode)
            opacity, = [a.menu() for a in menu.actions() if a.menu()]
            check_menu(opacity, mode)
            window._allow_close = True
            window.close()
    print("PASS 图片与文字贴图、透明度、托盘与编辑菜单明暗渲染、圆角、图标和中性高亮")


if __name__ == "__main__":
    main()
