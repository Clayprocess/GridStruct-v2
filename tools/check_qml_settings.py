"""离屏操作真实设置页，覆盖搜索中断、热键录入、主题回滚与销毁。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from settings import SettingsDialog
from styles import apply_theme


def click(dialog, item):
    center = item.mapToScene(item.boundingRect().center()).toPoint()
    QTest.mouseClick(dialog._view, Qt.LeftButton, Qt.NoModifier, center)
    QTest.qWait(30)


def main():
    app = QApplication([])
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, patch("settings.dialog._write_autostart") as write, \
            patch("settings.dialog.get_settings") as read, patch("ui.motion.motion_enabled", return_value=False):
        config = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        read.return_value = config
        for close in ("cancel", "escape", "close"):
            dialog = SettingsDialog(apply_hotkeys=lambda _: None)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            dialog.show()
            QTest.qWait(30)
            view = dialog._view
            assert not view.rootContext().contextProperty("g")["duration"]
            click(dialog, dialog._theme)
            QTest.keyClick(view, Qt.Key_Up)
            QTest.keyClick(view, Qt.Key_Return)
            assert dialog.isVisible()
            assert app.property("theme_mode") == "dark"
            search = dialog._item("search")
            search.forceActiveFocus()
            QTest.keyClicks(view, "ocr")
            QTest.keyClick(view, Qt.Key_Return)
            assert dialog.isVisible() and dialog._ocr_copy.hasActiveFocus()
            search.setProperty("text", "截图")
            QTest.qWait(30)
            assert dialog._guides.isVisible() and dialog._hotkeys["screenshot"].isVisible()
            assert not dialog._theme.isVisible()
            edit = dialog._hotkeys["screenshot"]
            edit.forceActiveFocus()
            QTest.keyClick(view, Qt.Key_B, Qt.ControlModifier | Qt.ShiftModifier)
            assert dialog._hotkey_texts()["screenshot"] == "Ctrl+Shift+B"
            search.setProperty("text", "zzzzzz")
            QTest.qWait(30)
            assert dialog._item("empty").isVisible()
            dialog.show_translation()
            QTest.qWait(30)
            assert dialog._import_zip.isVisible() and not search.property("text")
            assert dialog._hotkey_texts()["screenshot"] == "Ctrl+Shift+B"
            if close == "cancel":
                dialog._item("cancel").click()
            elif close == "escape":
                QTest.keyClick(view, Qt.Key_Escape)
            else:
                dialog.close()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            assert app.property("theme_preference") == "light" and not config.allKeys()
            write.assert_not_called()

        config.setValue("table/export_dir", "sample")
        dialog = SettingsDialog()
        dialog.show()
        QTest.qWait(30)
        dialog._item("search").forceActiveFocus()
        QTest.keyClicks(dialog._view, "OCR")
        QTest.qWait(30)
        click(dialog, dialog._ocr_copy)
        dialog._root.navigate(1)
        QTest.qWait(30)
        click(dialog, dialog._guides)
        click(dialog, dialog._item("save"))
        assert dialog.result() and config.value("capture_guides", type=bool)
        assert config.value("ocr/direct_copy", type=bool)
        assert config.value("table/export_dir") == "sample"
        assert not config.contains("translation/warmup")
        write.assert_not_called()
        dialog.deleteLater()
    print("PASS 设置搜索、快捷键录制、直达翻译、关闭回滚与延迟销毁")


if __name__ == "__main__":
    main()
