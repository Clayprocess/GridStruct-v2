"""关于页反馈入口离屏验收。使用临时配置和保留测试域名，不打开浏览器或发送消息。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from settings import SettingsDialog, VERSION
from styles import apply_theme, tokens as T


def main():
    app = QApplication([])
    recipient = "反馈+qa&dev@example.invalid"
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
        with patch("settings.dialog.get_settings", return_value=settings), \
                patch("settings.dialog.QDesktopServices.openUrl") as launch, \
                patch("settings.dialog.show_message") as warning, patch("settings.dialog.show_toast"):
            for address in ("", "invalid", recipient):
                settings.setValue("feedback/email", address)
                dialog = SettingsDialog()
                dialog.show()
                dialog._root.navigate(6)
                buttons = {b.property("text"): b for b in map(dialog._item, ("copy", "teams", "help"))}
                buttons["复制反馈模板"].click()
                template = app.clipboard().text()
                lines = template.splitlines()
                assert lines[0] == "【GridStruct-V2 反馈】" and lines[1].startswith(f"版本：v{VERSION}（")
                assert lines[5:] == [
                    "问题类型：功能异常 / 界面 / 识别效果 / 建议（保留一项）",
                    "复现步骤：", "实际结果：", "期望结果：",
                ]
                teams = buttons["打开 Teams"]
                developer = dialog._item("maintainer")
                label = dialog._item("developerName")
                assert developer.property("text") == label.property("text") == "Clay Bai"
                assert developer.isVisible() == (address == recipient)
                assert label.isVisible() == (address != recipient)
                if address == recipient:
                    assert teams.isEnabled()
                    launch.return_value = True
                    teams.click()
                    app.processEvents()
                    url = urlsplit(bytes(launch.call_args.args[0].toEncoded()).decode("ascii"))
                    assert (url.scheme, url.netloc, url.path) == (
                        "https", "teams.microsoftonline.cn", "/dl/launcher/launcher.html")
                    outer = parse_qs(url.query, strict_parsing=True)
                    assert "suppressPrompt" not in outer
                    chat, = outer["url"]
                    path, query = chat.split("?")
                    assert path == "/_#/l/chat/0/0"
                    assert parse_qs(query, strict_parsing=True) == {
                        "users": [recipient], "message": [template]}
                    assert app.clipboard().text() == template
                    warning.assert_not_called()
                    launch.return_value = False
                    teams.click()
                    app.processEvents()
                    assert "复制反馈模板" in warning.call_args.args[2]
                else:
                    assert not teams.isEnabled()
                    assert "未配置 Teams 接收人" in dialog._item("feedbackRow").property("hint")
                    teams.click()
                    app.processEvents()
                    launch.assert_not_called()
                dialog.resize(640, 440)
                for mode in ("light", "dark", "light"):
                    apply_theme(app, mode)
                    dialog.show()
                    app.processEvents()
                    assert not dialog.grab().isNull()
                    dialog._root.navigate(6)
                    controls = ["update", "updateSource", "dataFolder", "help"]
                    if teams.isEnabled():
                        controls.insert(0, "maintainer")
                    for control in map(dialog._item, controls):
                        QTest.keyClick(dialog._view, Qt.Key_Tab)
                        assert control.hasActiveFocus(), control.objectName()
                    launch.reset_mock()
                    launch.return_value = True
                    QTest.keyClick(app.focusWidget(), Qt.Key_Return)
                    app.processEvents()
                    launch.assert_called_once_with(QUrl("https://downloads.clayclay.cc/stable/guide.html"))
                    assert dialog.isVisible() and not dialog.result()
                    launch.reset_mock()
                    if teams.isEnabled():
                        QTest.keyClick(dialog._view, Qt.Key_Tab)
                        assert teams.hasActiveFocus()
                    QTest.keyClick(dialog._view, Qt.Key_Tab)
                    assert buttons["复制反馈模板"].hasActiveFocus()
                    assert buttons["复制反馈模板"].x() - teams.x() - teams.width() == T.SPACE_2
                dialog.close()
    print("PASS: Teams 中国区聊天、特殊字符、预填版本、无收件人和打开失败时的复制入口")


if __name__ == "__main__":
    main()
