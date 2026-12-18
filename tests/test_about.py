"""通过真实设置窗口验证关于入口，外部启动由测试截住。"""

from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID

from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest

import update
from settings import SettingsDialog, VERSION
from settings import dialog
from styles import apply_theme
from tools.build_portable import write_feedback
from tray import create_tray


def test_feedback_defaults(tmp_path, monkeypatch):
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    path = tmp_path / "_internal/assets/app/feedback.txt"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(dialog, "_FEEDBACK_FILE", path)
    assert not dialog._feedback_recipient(config)
    monkeypatch.setenv("FEEDBACK_TEAMS_EMAIL", " support@example.invalid ")
    write_feedback(tmp_path)
    assert update.layer_for(path.relative_to(tmp_path).as_posix()) == "app"
    assert dialog._feedback_recipient(config) == "support@example.invalid"
    config.setValue("feedback/email", "local@example.invalid")
    assert dialog._feedback_recipient(config) == "local@example.invalid"
    config.setValue("feedback/email", "")
    assert dialog._feedback_recipient(config) == "support@example.invalid"
    monkeypatch.delenv("FEEDBACK_TEAMS_EMAIL")
    write_feedback(tmp_path)
    assert not dialog._feedback_recipient(config)


def test_about_actions(qapp, tmp_path, monkeypatch):
    apply_theme(qapp, "light")
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    recipient = "support+test@example.invalid"
    config.setValue("feedback/email", recipient)
    monkeypatch.setattr(dialog, "get_settings", lambda: config)
    monkeypatch.setattr(dialog, "data_directory", lambda: tmp_path)
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    window = SettingsDialog()
    tray = create_tray(qapp, {"about": lambda: SettingsDialog.open_from_tray(None, about=True)})
    try:
        window.show()
        window._item("search").setProperty("text", "截图")
        with patch.object(SettingsDialog, "exec") as execute, patch.object(window, "activateWindow") as activate:
            tray._actions["about"][0].trigger()
            activate.assert_called_once()
            execute.assert_not_called()
        assert window._root.property("page") == 6 and not window._root.property("query")
        assert window._source.property("text") == "https://downloads.clayclay.cc/stable/manifest.json"
        assert not config.contains("update/url")
        window._source.setProperty("text", "")
        assert window._save_source() and config.value("update/url") == ""
        assert update.manifest_url(cleared=True) == update.GITHUB_RELEASES + "/latest/download/manifest.json"

        def launch(name):
            with patch.object(dialog.QDesktopServices, "openUrl", return_value=True) as opened:
                window._item(name).click()
                QTest.qWait(30)
                opened.assert_called_once()
                return opened.call_args.args[0]

        assert launch("help").toString() == "https://downloads.clayclay.cc/stable/guide.html"
        assert launch("dataFolder").toLocalFile() == tmp_path.as_posix()
        for name, message in (("teams", dialog._FEEDBACK_TEMPLATE), ("maintainer", f"Hi Clay，关于 GridStruct-V2 v{VERSION}：")):
            url = urlsplit(bytes(launch(name).toEncoded()).decode())
            assert (url.scheme, url.netloc, url.path) == ("https", "teams.microsoftonline.cn", "/dl/launcher/launcher.html")
            params = parse_qs(url.query, strict_parsing=True)
            chat, = params.pop("url")
            expected = f"/_#/l/chat/0/0?users=support%2Btest%40example.invalid&message={quote(message, safe='')}"
            assert chat == expected and VERSION in message
            link_id, = params.pop("deeplinkId")
            assert UUID(link_id).version == 4
            assert url.query == (
                f"url={quote(expected, safe='')}&type=chat&deeplinkId={link_id}"
                "&directDl=true&msLaunch=true&enableMobilePage=true&suppressPrompt=true"
            )
            assert params == {"type": ["chat"], "directDl": ["true"], "msLaunch": ["true"],
                              "enableMobilePage": ["true"], "suppressPrompt": ["true"]}
            _, query = chat.split("?")
            assert parse_qs(query) == {"users": [recipient], "message": [message]}
    finally:
        window.close()
        window.deleteLater()
        tray.deleteLater()
