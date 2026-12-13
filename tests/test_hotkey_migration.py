from PySide6.QtCore import QSettings
import pytest

from settings import get_settings, stored_hotkeys
from settings import storage
from tray import HOTKEY_DEFAULTS


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    registry = QSettings(str(tmp_path / "registry.ini"), QSettings.IniFormat)
    monkeypatch.setattr(storage, "data_directory", lambda: tmp_path)
    class IsolatedSettings(QSettings):
        def __init__(self, path, fmt):
            if path == "GridStruct":
                path, fmt = registry.fileName(), QSettings.IniFormat
            super().__init__(path, fmt)

    monkeypatch.setattr(storage, "QSettings", IsolatedSettings)
    return registry


def test_new_install(legacy):
    settings = get_settings()
    assert settings.value("config_version", type=int) == 2
    assert stored_hotkeys(settings) == HOTKEY_DEFAULTS == {
        "screenshot": "Alt+1", "document": "", "selection": "Alt+T", "pin": "Alt+2"}
    assert not settings.contains("hotkey/screenshot")


@pytest.mark.parametrize("source", ["ini", "registry"])
@pytest.mark.parametrize("custom", [{}, {"document": "Alt+2"}, {"selection": "Alt+Num+2"},
                                    {"screenshot": "Alt+2", "selection": "", "document": "F5"},
                                    {"pin": "F7", "document": "Alt+Q"}])
def test_upgrade(tmp_path, legacy, source, custom):
    old = legacy if source == "registry" else QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    old.setValue("theme", "dark")
    if source == "ini":
        old.setValue("config_version", 1)
    for name, key in custom.items():
        old.setValue("hotkey/" + name, key)
    old.sync()
    expected = {"screenshot": "Ctrl+1", "document": "", "selection": "Alt+Q", "pin": "Alt+2"}
    if custom.get("document") == "Alt+Q":
        expected["selection"] = ""
    if any(key in ("Alt+2", "Alt+Num+2") for key in custom.values()):
        expected["pin"] = ""
    expected.update(custom)
    for _ in range(2):
        current = get_settings()
        assert current.value("theme") == "dark"
        assert current.value("config_version", type=int) == 2
        assert stored_hotkeys(current) == expected
        for name, key in expected.items():
            assert current.value("hotkey/" + name) == key
    assert not legacy.contains("config_version")
