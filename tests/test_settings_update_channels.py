"""更新通道复用原有 URL，不需要迁移或额外保存通道字段。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest

from settings import SettingsDialog
from styles import tokens as T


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
        channel = dialog._item("updateChannel")
        assert channel.isVisible() and dialog._item("advancedRow") is None and dialog._item("restoreSource") is None
        channel.setCurrentIndex(channel.findData("beta"))
        QTest.qWait(T.MOTION_BASE + 60)
        beta = "https://downloads.clayclay.cc/beta/manifest.json"
        assert config.value("update/url") == beta and not dialog._source.isVisible()
        with patch.object(config, "status", return_value=QSettings.AccessError), patch("settings.dialog.show_message") as warning:
            channel.setCurrentIndex(channel.findData("stable"))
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
        channel.setCurrentIndex(channel.findData("stable"))
        QTest.qWait(T.MOTION_BASE + 60)
        assert not dialog._source.isVisible() and not dialog._root.property("sourceError")
        assert config.value("update/url") == "https://downloads.clayclay.cc/stable/manifest.json"
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("motion", [True, False])
def test_switch_from_focused_custom_to_stable(qapp, tmp_path, monkeypatch, motion):
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    config.setValue("update/url", "")
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    with patch("ui.motion.motion_enabled", return_value=motion), patch("settings.dialog.get_settings", return_value=config):
        dialog = SettingsDialog()
    dialog.show()
    try:
        dialog._root.navigate(6)
        QTest.qWait(50)
        assert dialog._source.isVisible()
        dialog._source.forceActiveFocus()
        assert dialog._source.hasActiveFocus()
        dialog._channel.setCurrentIndex(dialog._channel.findData("stable"))
        QTest.qWait(T.MOTION_BASE + 60)
        assert dialog._channel.currentData() == "stable"
        assert config.value("update/url") == "https://downloads.clayclay.cc/stable/manifest.json"
        assert not dialog._source.isVisible()
        dialog._channel.setCurrentIndex(dialog._channel.findData("custom"))
        QTest.qWait(T.MOTION_BASE + 60)
        assert dialog._source.isVisible()
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("motion", [True, False])
@pytest.mark.parametrize(("url", "expected_channel"), [
    ("https://downloads.clayclay.cc/beta", "beta"),
    ("https://downloads.clayclay.cc/stable", "stable"),
])
def test_auto_switch_releases_focus_before_backspace_and_esc(qapp, tmp_path, monkeypatch, motion, url, expected_channel):
    config = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    config.setValue("update/url", "")
    monkeypatch.delenv("GRIDSTRUCT_UPDATE_URL", raising=False)
    with patch("ui.motion.motion_enabled", return_value=motion), patch("settings.dialog.get_settings", return_value=config):
        dialog = SettingsDialog()
    dialog.show()
    try:
        dialog._root.navigate(6)
        QTest.qWait(50)
        assert dialog._source.isVisible()
        dialog._source.forceActiveFocus()
        QTest.keyClicks(dialog._view, url)
        QTest.keyClick(dialog._view, Qt.Key_Return)
        QTest.qWait(T.MOTION_BASE + 60)
        assert dialog._channel.currentData() == expected_channel
        assert not dialog._source.isVisible()
        assert not dialog._source.hasActiveFocus()
        QTest.keyClick(dialog._view, Qt.Key_Backspace)
        QTest.keyClick(dialog._view, Qt.Key_Escape)
        QTest.qWait(40)
        assert not dialog.isVisible()
        assert config.value("update/url") == url
        assert dialog._source.property("text") == url
    finally:
        dialog.close()
        dialog.deleteLater()
