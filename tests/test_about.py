"""通过真实设置窗口验证关于入口，外部启动由测试截住。"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID

from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtTest import QTest

import update
from settings import SettingsDialog, VERSION
from settings import dialog, feedback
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
        assert not window._source.isVisible()
        channel = window._item("updateChannel")
        assert channel.isVisible() and channel.currentData() == "stable" and not window._source.isVisible()
        channel.setCurrentIndex(channel.findData("custom"))
        assert window._source.isVisible()
        assert window._save_source() and config.value("update/url") == ""
        assert update.manifest_url(cleared=True) == update.GITHUB_RELEASES + "/latest/download/manifest.json"

        def launch(name):
            with patch.object(dialog.QDesktopServices, "openUrl", return_value=True) as opened:
                window._item(name).click()
                QTest.qWait(30)
                opened.assert_called_once()
                return opened.call_args.args[0]

        assert launch("help").toString() == "https://gridstruct.clayclay.cc/guide"
        assert launch("dataFolder").toLocalFile() == tmp_path.as_posix()
        monkeypatch.setattr(feedback, "translation_installed", lambda: (False, ""))
        monkeypatch.setattr(feedback, "taskbar_mode", lambda mode: "dark")
        launch("teams")
        copied = qapp.clipboard().text()
        assert "主题：浅色（任务栏：深色）｜离线翻译：未安装" in copied
        apply_theme(qapp, "dark")
        monkeypatch.setattr(feedback, "translation_installed", lambda: (True, ""))
        updated = feedback.feedback_template(VERSION)
        assert "主题：深色（任务栏：深色）｜离线翻译：已安装" in updated
        project = "https://github.com/Clayprocess/GridStruct-v2"
        for name, target in (
            ("maintainer", "https://clayclay.cc/"), ("project", project),
            ("license", project + "/blob/master/LICENSE"),
            ("notices", project + "/blob/master/THIRD_PARTY_NOTICES.md"),
        ):
            assert launch(name).toString() == target
            assert qapp.clipboard().text() == copied
        message = updated
        url = urlsplit(bytes(launch("teams").toEncoded()).decode())
        assert (url.scheme, url.netloc, url.path) == ("https", "teams.microsoftonline.cn", "/dl/launcher/launcher.html")
        params = parse_qs(url.query, strict_parsing=True)
        chat, = params.pop("url")
        expected = f"/_#/l/chat/0/0?users=support%2Btest%40example.invalid&message={quote(message, safe='')}"
        assert chat == expected and VERSION in message
        link_id, = params.pop("deeplinkId")
        assert UUID(link_id).version == 4
        assert url.query == (
            f"url={quote(expected, safe='')}&type=chat&deeplinkId={link_id}"
            "&directDl=true&msLaunch=true&enableMobilePage=true"
        )
        assert params == {"type": ["chat"], "directDl": ["true"], "msLaunch": ["true"],
                          "enableMobilePage": ["true"]}
        _, query = chat.split("?")
        assert parse_qs(query) == {"users": [recipient], "message": [message]}
        assert qapp.clipboard().text() == message
    finally:
        window.close()
        window.deleteLater()
        tray.deleteLater()


def test_feedback_specs(qapp, monkeypatch):
    apply_theme(qapp, "light")
    primary, secondary = Mock(), Mock()
    primary.size.return_value = QSize(2560, 1440)
    primary.devicePixelRatio.return_value = 1.5
    secondary.size.return_value = QSize(1920, 1080)
    secondary.devicePixelRatio.return_value = 1.0
    primary.name.return_value = "private-host"
    monkeypatch.setattr(feedback, "QGuiApplication", SimpleNamespace(
        instance=lambda: qapp, primaryScreen=lambda: primary, screens=lambda: [secondary, primary]))
    monkeypatch.setattr(feedback, "sys", SimpleNamespace(platform="win32", frozen=True,
                        getwindowsversion=lambda: SimpleNamespace(build=22631, product_type=1)))
    monkeypatch.setattr(feedback, "taskbar_mode", lambda mode: "dark")
    monkeypatch.setattr(feedback, "translation_installed", lambda: (True, ""))
    registry = MagicMock(REG_SZ=1)
    registry.QueryValueEx.return_value = ("Intel(R) Core(TM) i7-12700 CPU @ 2.50GHz", 1)
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(feedback.os, "cpu_count", lambda: 20)

    def memory(pointer):
        assert pointer._obj.length == 64
        pointer._obj.total = 32 * 2**30
        return 1

    monkeypatch.setattr(feedback, "ctypes", SimpleNamespace(
        windll=SimpleNamespace(kernel32=SimpleNamespace(GlobalMemoryStatusEx=memory)),
        sizeof=feedback.ctypes.sizeof, byref=feedback.ctypes.byref))
    template = feedback.feedback_template(VERSION)
    assert template.splitlines()[1:5] == [
        f"版本：v{VERSION}（便携版）｜主题：浅色（任务栏：深色）｜离线翻译：已安装",
        "系统：Windows 11 (Build 22631)",
        "硬件：Intel(R) Core(TM) i7-12700 CPU @ 2.50GHz 20 线程 / 32 GB",
        "屏幕：2 屏（主 3840×2160@150%，副 1920×1080@100%）",
    ]
    assert len(dialog._teams_url("dev@example.invalid", template).toEncoded()) < 2048
    assert "private-host" not in template
    primary.name.assert_not_called()
    registry.OpenKey.assert_called_once_with(registry.HKEY_LOCAL_MACHINE,
                                             r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
    assert registry.QueryValueEx.call_args.args[1] == "ProcessorNameString"
    registry.OpenKey.side_effect = PermissionError("private-path")
    monkeypatch.setattr(feedback.platform, "processor", lambda: "AMD Ryzen 7 7700")
    assert "硬件：AMD Ryzen 7 7700 20 线程" in feedback.feedback_template(VERSION)


def test_feedback_unavailable(qapp, monkeypatch):
    monkeypatch.setattr(feedback, "_processor", lambda: "/Users/private-user/secret.txt 192.0.2.1")
    monkeypatch.setattr(feedback, "_system", Mock(side_effect=OSError("private-host")))
    monkeypatch.setattr(feedback, "_screens", Mock(side_effect=RuntimeError("private-display")))
    monkeypatch.setattr(feedback, "translation_installed", lambda: (False, "private-path"))
    template = feedback.feedback_template(VERSION)
    assert "离线翻译：未知\n系统：未知\n硬件：CPU" in template and "屏幕：未知" in template
    assert not any(value in template for value in ("private", "secret.txt", "192.0.2.1"))


def test_feedback_rejects_unrecognized_cpu(monkeypatch):
    for value in ("private-host", "Intel.private.invalid", "AMD Ryzen 7 7700 private-host",
                  "Intel Core i7-12700\nprivate-user", "ARM 192.0.2.1", "x86_64 /Users/private"):
        monkeypatch.setattr(feedback, "_processor", Mock(return_value=value))
        assert feedback._hardware().split()[0] == "CPU", value


def test_feedback_four_displays(qapp, monkeypatch):
    screens = [Mock() for _ in range(4)]
    for screen in screens:
        screen.size.return_value = QSize(2560, 1440)
        screen.devicePixelRatio.return_value = 1.5
    monkeypatch.setattr(feedback, "QGuiApplication", SimpleNamespace(
        instance=lambda: qapp, primaryScreen=lambda: screens[-1], screens=lambda: screens))
    monkeypatch.setattr(feedback, "_system", lambda: "Windows 11 (Build 22631)")
    monkeypatch.setattr(feedback, "_hardware", lambda: "Intel(R) Core(TM) i7-12700 CPU @ 2.50GHz 20 线程 / 32 GB")
    template = feedback.feedback_template(VERSION)
    summary = template.splitlines()[4]
    assert summary.startswith("屏幕：主 3840×2160@150%")
    assert summary.count("副 3840×2160@150%") == 2 and summary.endswith("等 4 屏")
    assert len(dialog._teams_url("dev@example.invalid", template).toEncoded()) < 2048

    # 长地址只省去问题类型示例，不能截断多字节正文或丢掉填写项。
    recipient = "a" * 80 + "@example.invalid"
    assert len(dialog._teams_url(recipient, template).toEncoded()) >= 2048
    with patch.object(dialog.QDesktopServices, "openUrl", return_value=True) as opened:
        SettingsDialog._open_feedback(None, recipient, template)
        opened.assert_called_once()
        encoded = bytes(opened.call_args.args[0].toEncoded())
        assert len(encoded) < 2048
        chat, = parse_qs(urlsplit(encoded.decode()).query)["url"]
        message, = parse_qs(chat.split("?")[1])["message"]
        assert summary in message and message.endswith("问题类型：\n复现步骤：\n实际结果：\n期望结果：")
    assert qapp.clipboard().text() == template


def test_about_source_and_search(qapp, tmp_path, monkeypatch):
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.setattr(dialog, "get_settings", lambda: config)
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    with patch("update.check_update") as check, patch("urllib.request.OpenerDirector.open") as network:
        window = SettingsDialog()
        window.show()
        window._root.navigate(6)
        QTest.qWait(40)
        for query, name in (("更新", "update"), ("关于", "maintainer"), ("反馈", "feedbackRow"),
                            ("版本号", "copyVersion"), ("更新通道", "updateChannel"),
                            ("稳定版", "updateChannel"), ("测试版", "updateChannel"),
                            ("自定义", "updateChannel"), ("自定义更新源", "updateChannel"),
                            ("测试通道", "updateChannel"), ("更新源", "updateChannel"),
                            ("HTTPS", "updateChannel")):
            window._item("search").setProperty("text", query)
            assert window._item(name).isVisible(), query
        window._root.navigate(6)
        channel = window._item("updateChannel")
        assert channel.isVisible() and not window._source.isVisible() and channel.currentData() == "stable"
        assert channel.property("model") == ["稳定版", "测试版", "自定义"]
        assert window._item("advancedRow") is None and window._item("restoreSource") is None
        channel.setCurrentIndex(channel.findData("custom"))
        for key, url in ((Qt.Key_Return, "https://example.invalid/one"), (Qt.Key_Tab, "https://example.invalid/two")):
            window._source.forceActiveFocus()
            window._source.selectAll()
            QTest.keyClicks(window._view, url)
            QTest.keyClick(window._view, key)
            assert config.value("update/url") == url
        channel.setCurrentIndex(channel.findData("beta"))
        QTest.qWait(240)
        assert not window._source.isVisible() and channel.currentData() == "beta"
        channel.setCurrentIndex(channel.findData("custom"))
        QTest.qWait(240)
        window._source.forceActiveFocus()
        window._source.setProperty("text", "http://example.invalid/")
        QTest.keyClick(window._view, Qt.Key_Return)
        assert window._root.property("sourceError") and config.value("update/url") == ""
        assert window._source.isVisible()
        channel.setCurrentIndex(channel.findData("stable"))
        QTest.qWait(240)
        assert config.value("update/url") == update.manifest_url() == window._source.property("text")
        assert channel.currentData() == "stable" and not window._source.isVisible()
        assert not window._root.property("sourceError")
        window.close()
        window.deleteLater()
        check.assert_not_called()
        network.assert_not_called()
