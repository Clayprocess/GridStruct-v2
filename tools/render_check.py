# 离屏渲染自查：把演示窗口抓成 PNG，Codex/人工看图验收。
# 用法：QT_QPA_PLATFORM=offscreen python tools/render_check.py
# 演示窗口输出到临时目录，设置六页与消息、菜单输出到 .scratch/settings/。

import os, sys
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from unittest.mock import patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtCore import QSettings, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from settings import SettingsDialog
from ui import MessageDialog
from tray import create_tray
from styles import apply_theme, tokens as T
from main import build_demo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def render(mode: str, path: str):
    app = QApplication.instance() or QApplication([])
    apply_theme(app, mode)
    w = build_demo(mode)
    w.show()
    app.processEvents()
    pm = w.grab()
    assert pm.save(path)
    print(f"{mode}: {path} ({pm.width()}x{pm.height()})")
    w.close()


def check_checkbox_focus(dialog, mode):
    box = dialog._snap_only
    original = box.isChecked()
    color = QColor(T.THEMES[mode]["table_focus"])
    for checked in (False, True):
        box.setChecked(checked)
        dialog._nav.setFocus()
        before = box.grab().toImage()
        QTest.keyClick(dialog._nav, Qt.Key_Tab)
        assert box.hasFocus()
        after = box.grab().toImage()
        assert before.size() == after.size()
        assert sum(after.pixelColor(x, y) == color and before.pixelColor(x, y) != color
                   for x in range(after.height()) for y in range(after.height())) >= 30, (mode, checked)
    dialog._nav.setFocus()
    box.setChecked(original)


def render_settings():
    app = QApplication.instance() or QApplication([])
    output = Path(__file__).resolve().parents[1] / ".scratch" / "settings"
    output.mkdir(parents=True, exist_ok=True)
    path = "C:/" + "GridStruct/测试目录/" * 12 + "本月截图"
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        settings.setValue("screenshot_dir", path)
        with patch("settings.dialog.get_settings", return_value=settings), \
                patch("settings.dialog._read_autostart", return_value=None):
            dialog = SettingsDialog()
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            dialog.show()
            dialog.activateWindow()
            dialog._nav.setFocus()
            for width, height in ((640, 440), (760, 540)):
                dialog.resize(width, height)
                for row in range(6):
                    dialog._nav.setCurrentRow(row)
                    # 卡片换行后滚动区在下一轮布局中确定最终宽度。
                    app.processEvents()
                    app.processEvents()
                    page = dialog._pages.currentWidget()
                    assert dialog.width() == width and dialog.height() == height
                    assert page.horizontalScrollBar().maximum() == 0
                    assert dialog.grab().save(str(output / f"{mode}-{width}-{row}.png"))
                    if row == 1:
                        check_checkbox_focus(dialog, mode)
                    if row == 2:
                        edit = dialog._shot_dir
                        assert edit.toolTip() == path and edit.cursorPosition() == len(path)
                        assert edit.rect().contains(edit.cursorRect().center())
            for name, message in (
                ("discard", MessageDialog(None, "退出截图", "未保存的标注将丢失。", confirm_text="丢弃标注",
                                          destructive=True, checkbox_text="不再提醒")),
                ("files", MessageDialog(None, "部分文件已跳过", "\n".join(f"第 {i} 份.pdf 无法读取" for i in range(80)))),
            ):
                message.show()
                app.processEvents()
                assert message.grab().save(str(output / f"{mode}-{name}.png"))
                message.close()
            tray = create_tray(app, dict.fromkeys(
                ("screenshot", "document", "pin", "restore_pin_input", "settings", "update", "about", "exit"),
                lambda: None))
            tray.set_hotkey("screenshot", "Ctrl+1")
            menu = tray.contextMenu()
            menu.popup(QPoint())
            menu.setActiveAction(menu.actions()[4])
            app.processEvents()
            assert menu.grab().save(str(output / f"{mode}-menu.png"))
            menu.close()
            tray.deleteLater()
        dialog.close()
    print(f"设置六页、菜单、消息明暗截图 {output}")


if __name__ == "__main__":
    folder = Path(gettempdir() if sys.platform == "win32" else "/tmp")
    for mode in ("light", "dark"):
        render(mode, str(folder / f"theme_{mode}.png"))
    render_settings()
