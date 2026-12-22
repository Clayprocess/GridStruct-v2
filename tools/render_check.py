# 离屏渲染自查：把演示窗口抓成 PNG，Codex/人工看图验收。
# 用法：QT_QPA_PLATFORM=offscreen python tools/render_check.py
# 演示窗口输出到临时目录，设置七页与消息、菜单输出到 .scratch/qml_settings/。

import os, sys
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from unittest.mock import patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtCore import QSettings, QPoint, QRectF, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from settings import SettingsDialog
from ui import MessageDialog
from tray import create_tray, HOTKEY_DEFAULTS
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
    color = QColor(T.GEMINI[mode]["accent"])
    for checked in (False, True):
        box.setChecked(checked)
        dialog._root.navigate(1)
        QTest.qWait(T.MOTION_BASE + 30)
        before = dialog._view.grabFramebuffer()
        QTest.keyClick(dialog._view, Qt.Key_Tab)
        assert box.hasActiveFocus() and box.property("visualFocus")
        after = dialog._view.grabFramebuffer()
        assert before.size() == after.size()
        top = box.mapToScene(box.boundingRect().topLeft())
        scale = after.width() / dialog._view.width()
        assert sum(after.pixelColor(x, y) == color and before.pixelColor(x, y) != color
                   for x in range(int((top.x() - 6) * scale), int((top.x() + box.width() + 6) * scale))
                   for y in range(int((top.y() - 6) * scale), int((top.y() + box.height() + 6) * scale))) >= 30
    dialog._root.navigate(1)
    box.setChecked(original)


def render_settings():
    app = QApplication.instance() or QApplication([])
    output = Path(__file__).resolve().parents[1] / ".scratch" / "qml_settings"
    output.mkdir(parents=True, exist_ok=True)
    path = "C:/" + "GridStruct/测试目录/" * 12 + "本月截图"
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        settings.setValue("screenshot_dir", path)
        with patch("settings.dialog.get_settings", return_value=settings), \
                patch("settings.dialog._read_autostart", return_value=None):
            dialog = SettingsDialog(apply_hotkeys=lambda _: None)
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            dialog.show()
            dialog.activateWindow()
            dialog._theme.setCurrentIndex(dialog._theme.findData(mode))
            for width, height in ((640, 440), (760, 540)):
                dialog.resize(width, height)
                for row in range(7):
                    dialog._root.navigate(row)
                    # 关于页的点阵入场长于导航过渡，整窗截图需要等最后一块落定。
                    QTest.qWait(T.MOTION_BASE * (6 if row == 6 else 2))
                    scroll = dialog._item("scroll")
                    assert dialog.width() == width and dialog.height() == height
                    assert scroll.property("contentWidth") == scroll.width()
                    image = dialog.grab().toImage()
                    items = dialog._item("search").parentItem().childItems()
                    nav = next(item for item in items if item.objectName() == f"nav{row}")
                    point = nav.boundingRect().center()
                    point.setX(nav.width() - T.GEMINI_METRICS["inset"])
                    sample = (nav.mapToScene(point) + dialog._view.pos()) * image.devicePixelRatio()
                    assert image.pixelColor(sample.toPoint()) == QColor(T.GEMINI[mode]["selected"])
                    assert image.save(str(output / f"{mode}-{width}-{row}.png"))
                    if row == 1:
                        check_checkbox_focus(dialog, mode)
                    if row == 2:
                        edit = dialog._shot_dir
                        edit.forceActiveFocus()
                        QTest.qWait(30)
                        assert edit.property("text") == path and edit.property("cursorPosition") == len(path)
                        assert QRectF(0, 0, edit.width(), edit.height()).contains(edit.property("cursorRectangle"))
                    if scroll.property("contentHeight") > scroll.height():
                        scroll.setProperty("contentY", scroll.property("contentHeight") - scroll.height())
                        QTest.qWait(40)
                        assert dialog.grab().save(str(output / f"{mode}-{width}-{row}-end.png"))
            search = dialog._item("search")
            search.forceActiveFocus()
            for query, name in (("启动", "search"), ("zzzzzz", "empty")):
                search.setProperty("text", query)
                QTest.qWait(T.MOTION_BASE + 30)
                assert dialog.grab().save(str(output / f"{mode}-{name}.png"))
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
                ("screenshot", "record", "document", "selection", "pin", "restore_pin_input", "settings", "update", "about", "exit"),
                lambda: None))
            for name, key in HOTKEY_DEFAULTS.items():
                tray.set_hotkey(name, key)
            menu = tray.contextMenu()
            menu.popup(QPoint())
            menu.setActiveAction(menu.actions()[4])
            app.processEvents()
            assert menu.grab().save(str(output / f"{mode}-menu.png"))
            menu.close()
            tray.deleteLater()
        dialog.close()
    print(f"设置七页、菜单、消息明暗截图 {output}")


if __name__ == "__main__":
    folder = Path(gettempdir() if sys.platform == "win32" else "/tmp")
    for mode in ("light", "dark"):
        render(mode, str(folder / f"theme_{mode}.png"))
    render_settings()
