"""更新通道复用原有 URL，不需要迁移或额外保存通道字段。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest

from settings import SettingsDialog


@pytest.mark.parametrize(("saved", "channel"), [
    (None, "stable"),
    ("https://downloads.clayclay.cc/stable/", "stable"),
    ("https://downloads.clayclay.cc/stable/manifest.json", "stable"),
    ("https://downloads.clayclay.cc/beta", "beta"),
    ("https://DOWNLOADS.clayclay.cc/beta/", "beta"),
    ("https://downloads.clayclay.cc/beta/manifest.json", "beta"),
    ("https://mirror.example.org/team/beta/", "custom"),
    ("", "custom"),
])
def test_existing_source_opens_without_writing(qapp, tmp_path, monkeypatch, saved, channel):
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    if saved is not None:
        config.setValue("update/url", saved)
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    with patch("settings.dialog.get_settings", return_value=config):
        dialog = SettingsDialog()
    try:
        dialog._root.navigate(6)
        dialog._item("advanced").click()
        assert dialog._item("updateChannel").currentData() == channel
        assert dialog._source.isVisible() == (channel == "custom")
        assert config.value("update/url") == saved
    finally:
        dialog.deleteLater()


def test_switch_update_channel_save_and_rollback(qapp, tmp_path, monkeypatch):
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    with patch("settings.dialog.get_settings", return_value=config):
        dialog = SettingsDialog()
    dialog.show()
    try:
        dialog._root.navigate(6)
        dialog._item("advanced").click()
        channel = dialog._item("updateChannel")
        channel.setCurrentIndex(channel.findData("beta"))
        beta = "https://downloads.clayclay.cc/beta/manifest.json"
        assert config.value("update/url") == beta and not dialog._source.isVisible()
        with patch.object(config, "status", return_value=QSettings.AccessError), patch("settings.dialog.show_message") as warning:
            dialog._item("restoreSource").click()
            QTest.qWait(30)
            warning.assert_called_once()
            assert channel.currentData() == "beta" and config.value("update/url") == beta
        with patch("settings.dialog._UpdateJob") as start:
            start.return_value.future.done.return_value = False
            start.return_value.status = ("checking", 0)
            dialog._item("update").click()
            assert start.call_args.args[1] == beta
            channel.setCurrentIndex(channel.findData("custom"))
            start.return_value.cancel.assert_called_once()
        assert dialog._source.isVisible()
        dialog._source.setProperty("text", "https://mirror.example.org/a/%2e%2e/b")
        assert not dialog._save_source() and dialog._root.property("sourceError")
        dialog._item("restoreSource").click()
        assert not dialog._source.isVisible() and not dialog._root.property("sourceError")
        assert config.value("update/url") == "https://downloads.clayclay.cc/stable/manifest.json"
    finally:
        dialog.close()
        dialog.deleteLater()
