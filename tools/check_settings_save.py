"""离屏验收：设置写不进磁盘时，已经生效的快捷键、开机自启和内存里的配置都恢复原样。

原来快捷键和开机自启先生效、配置文件最后写；写失败只弹提示，前两项留在新值，界面说失败、实际改了一半。

用法：python -X utf8 tools/check_settings_save.py。只用临时配置，假装是 Windows 以走到开机自启分支，注册表写入是假的。
"""

from contextlib import nullcontext
import os
from pathlib import Path, PureWindowsPath
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QSystemTrayIcon


class _UnwritableSettings(QSettings):
    """模拟应用目录变成只读：内存里能改，sync 写不进磁盘。"""

    def status(self):
        return QSettings.AccessError


def check_sync_failure(folder, original, enable):
    """original：打开设置时注册表里的自启项；enable：用户在设置里把自启改成开还是关。"""
    from settings import SettingsDialog
    from tray import HOTKEY_DEFAULTS
    s = _UnwritableSettings(str(Path(folder) / f"sync-{enable}.ini"), QSettings.IniFormat)
    s.setValue("theme", "light")
    applied, registry = [], []
    with patch("settings.dialog.get_settings", return_value=s), \
            patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=original), \
            patch("settings.dialog._write_autostart", side_effect=registry.append), \
            patch("settings.dialog._restore_autostart", side_effect=registry.append), \
            patch("settings.dialog.apply_theme"), \
            patch("settings.dialog.show_message") as warning:
        dialog = SettingsDialog(apply_hotkeys=lambda texts: applied.append(dict(texts)))
        dialog._hotkeys["screenshot"].setKeySequence("Ctrl+Shift+B")
        dialog._autostart.setChecked(enable)
        dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
        assert warning.call_count == 3 and "不可写" in warning.call_args.args[2]
        assert dialog._theme.currentData() == "light" and dialog._autostart.isChecked() != enable
        assert dialog._hotkey_texts() == HOTKEY_DEFAULTS
        assert applied == [{"screenshot": "Ctrl+Shift+B", "document": "", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""}, HOTKEY_DEFAULTS], \
            f"写配置失败后快捷键必须换回原来的：{applied}"
        assert registry == [enable, original], \
            f"写配置失败后注册表里的自启项必须原样恢复：{registry}"
        assert s.value("theme") == "light" and not s.contains("hotkey/screenshot") and not s.contains("autostart"), \
            "内存里的配置也要回到打开设置前，别的地方读到的才不是没保存的新值"
        dialog.deleteLater()


def check_restore_writes_original():
    """回滚写注册表时用打开设置时读到的命令和类型，不是当前程序重新生成的命令。"""
    from settings.dialog import _restore_autostart
    calls = []

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    fake = SimpleNamespace(HKEY_CURRENT_USER=0, KEY_SET_VALUE=0, REG_SZ=1,
                           CreateKeyEx=lambda *_: Key(),
                           SetValueEx=lambda _k, name, _r, kind, value: calls.append((name, value, kind)),
                           DeleteValue=lambda _k, name: calls.append((name, None)))
    stable = r'"C:\Apps\GridStruct-stable\GridStruct.exe"'
    with patch.dict(sys.modules, {"winreg": fake}):
        _restore_autostart((stable, 2))
        _restore_autostart(None)
    assert calls == [("PixShot", stable, 2), ("PixShot", None)], calls


def check_frozen_entries(folder):
    from settings import SettingsDialog
    from settings.dialog import _autostart_command

    config = QSettings(str(Path(folder) / "frozen.ini"), QSettings.IniFormat)
    config.setValue("hotkey/screenshot", "F4")
    main = PureWindowsPath(r"C:\Program Files\GridStruct\GridStruct-V2.exe")
    registry = {"PixShot": (f'"{main}"', 1)}
    writes = []

    def write(key, name, reserved, kind, value):
        writes.append(value)
        registry[name] = (value, kind)

    fake = SimpleNamespace(HKEY_CURRENT_USER=0, KEY_SET_VALUE=0, REG_SZ=1,
                           OpenKey=lambda *_: nullcontext(), CreateKeyEx=lambda *_: nullcontext(),
                           QueryValueEx=lambda key, name: registry.get(name), SetValueEx=write,
                           DeleteValue=lambda key, name: registry.pop(name))
    system = SimpleNamespace(platform="win32", frozen=True, executable=str(main))
    with patch.dict(sys.modules, {"winreg": fake}), patch("settings.dialog.sys", system), \
            patch("settings.dialog.Path", PureWindowsPath), patch("settings.dialog.get_settings", return_value=config):
        apply = Mock(return_value=None)
        tray = SettingsDialog(apply_hotkeys=apply)
        assert tray._autostart.isEnabled() and tray._autostart.isChecked()
        apply.assert_not_called()
        assert not writes
        tray._autostart.setChecked(False)
        tray._autostart.setChecked(True)
        tray._hotkeys["screenshot"].setKeySequence("F5")
        apply.reset_mock()
        tray._hotkeys["screenshot"].setKeySequence("F4")
        apply.assert_called_once_with({"screenshot": "F4", "document": "", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""})
        assert writes == [_autostart_command()] and writes[0].strip('"') == str(main)
        tray.deleteLater()

        system.executable = str(main.with_name("GridStruct-Doc.exe"))
        assert _autostart_command() == writes[0]
        document = SettingsDialog()
        assert not document._autostart.isEnabled()
        assert all(not edit.isEnabled() for edit in document._hotkeys.values())
        # 即便禁用的控件被程序修改，也不能用未经托盘验证的值覆盖配置。
        document._hotkeys["screenshot"].setKeySequence("F5")
        document._autostart.setChecked(False)
        assert config.value("hotkey/screenshot") == "F4"
        assert config.value("autostart", type=bool)
        assert len(writes) == 1 and registry["PixShot"] == (writes[0], 1)
        document.deleteLater()


def check_tray(app, folder):
    from main import _bind_hotkeys
    from settings import SettingsDialog
    from tray import create_tray

    settings = _UnwritableSettings(str(Path(folder) / "hotkeys.ini"), QSettings.IniFormat)
    settings.setValue("hotkey/document", "F2")
    callbacks = {key: Mock() for key in (
        "screenshot", "document", "selection", "pin", "record", "restore_pin_input", "settings", "update", "about", "exit")}
    tray = create_tray(app, callbacks)
    actions = tray.contextMenu().actions()
    assert [a.text() if not a.isSeparator() else "|" for a in actions] == [
        "截图", "录制区域", "识别文档…", "划词翻译", "|", "贴出剪贴板内容", "隐藏全部贴图", "取消所有贴图鼠标穿透", "|",
        "设置", "检查更新", "关于", "|", "退出"]
    tray.activated.emit(QSystemTrayIcon.Trigger)
    callbacks["screenshot"].assert_called_once_with()
    actions[7].trigger()
    callbacks["restore_pin_input"].assert_called_once_with()

    hotkey = Mock()
    hotkey.register.side_effect = [1, None, 7, 8, 9]
    apply, intro = _bind_hotkeys(hotkey, callbacks, settings, tray)
    shot, record, doc = actions[:3]
    assert record.text() == "录制区域\tAlt+4"
    assert actions[5].text() == "贴出剪贴板内容\tAlt+2"
    assert "Alt+1" in tray.toolTip()
    hotkey.register.call_args_list[-2].args[1]()
    callbacks["pin"].assert_called_once_with()
    assert actions[3].text() == "划词翻译\tAlt+T"
    assert intro == "Alt+1" and shot.text() == "截图\tAlt+1" and doc.text() == "识别文档…"
    assert shot.shortcut().isEmpty() and doc.shortcut().isEmpty()
    # 原组合没有生效时允许保存其他项，明确修改的组合仍要验证并回滚。
    assert apply({"screenshot": "Alt+1", "document": "F2", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""}) is None
    assert hotkey.register.call_count == 5 and doc.text() == "识别文档…"
    hotkey.register.side_effect = [2, None, 3]
    assert apply({"screenshot": "F3", "document": "F6", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""})
    hotkey.release.assert_called_once_with(2)
    assert shot.text() == "截图\tAlt+1" and doc.text() == "识别文档…"
    assert apply({"screenshot": "Alt+1", "document": "F6", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""}) is None
    assert doc.text() == "识别文档…\tF6"
    assert apply({"screenshot": "Alt+1", "document": "F6", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""}) is None
    assert hotkey.register.call_count == 8

    restore = apply.snapshot()
    assert apply({"pin": "Alt+1", "screenshot": "Alt+2"}) is None
    assert actions[5].text().endswith("Alt+1") and "Alt+2" in tray.toolTip()
    hotkey.set_callback.assert_any_call(1, callbacks["pin"])
    assert not restore()
    assert actions[5].text().endswith("Alt+2") and "Alt+1" in tray.toolTip()
    settings.setValue("hotkey/document", "F6")
    # 配置写失败时按实际恢复结果更新菜单，并保留两种恢复错误。
    with patch("settings.dialog.get_settings", return_value=settings), \
            patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=None), \
            patch("settings.dialog._write_autostart"), \
            patch("settings.dialog._restore_autostart", side_effect=OSError("拒绝访问")), \
            patch("settings.dialog.show_message") as warning:
        dialog = SettingsDialog(apply_hotkeys=apply)
        hotkey.register.side_effect = [4, 5]
        dialog._hotkeys["screenshot"].setKeySequence("F4")
        assert shot.text() == "截图\tAlt+1"
        hotkey.register.side_effect = [6, None]
        dialog._hotkeys["screenshot"].setKeySequence("F5")
        assert shot.text() == "截图\tF5"
        assert all(word in warning.call_args.args[2] for word in ("不可写", "快捷键恢复失败"))
        dialog._autostart.setChecked(True)
        assert all(word in warning.call_args.args[2] for word in ("不可写", "未能恢复原来的开机自启设置"))
        assert not dialog._autostart.isChecked() and shot.text() == "截图\tF5"
        assert apply({"screenshot": "F5", "document": "", "selection": "Alt+T", "pin": "Alt+2", "record": "Alt+4", "toggle_pins": ""}) is None
        assert not apply({"pin": ""})
        assert actions[5].text() == "贴出剪贴板内容"
        assert doc.text() == "识别文档…"
        dialog.deleteLater()
    tray.deleteLater()


def check_restore_defaults(app, folder):
    from main import _bind_hotkeys
    from settings import SettingsDialog, get_settings, stored_hotkeys
    from tray import GlobalHotkey, HOTKEY_DEFAULTS, create_tray, parse_hotkey
    from tray.hotkey import MOD_NOREPEAT

    config = QSettings(str(Path(folder) / "settings.ini"), QSettings.IniFormat)
    config.setValue("config_version", 1)
    config.setValue("hotkey/document", "Alt+2")
    config.sync()
    callbacks = {name: Mock() for name in HOTKEY_DEFAULTS}
    tray = create_tray(app, callbacks)
    active = {}

    def register(hwnd, hid, modifiers, key):
        combo = (modifiers & ~MOD_NOREPEAT, key)
        if combo in active:
            return False
        active[combo] = hid
        return True

    def release(hwnd, hid):
        del active[next(combo for combo, value in active.items() if value == hid)]

    with patch("settings.storage.data_directory", return_value=Path(folder)), \
            patch("tray.hotkey._user32") as user, patch("settings.dialog._read_autostart", return_value=None), \
            patch("settings.dialog._write_autostart"):
        user.RegisterHotKey.side_effect = register
        user.UnregisterHotKey.side_effect = release
        manager = GlobalHotkey(app)
        settings = get_settings()
        apply, _ = _bind_hotkeys(manager, callbacks, settings, tray)
        dialog = SettingsDialog(apply_hotkeys=apply)
        assert dialog._hotkey_texts() == {"screenshot": "Alt+1", "document": "Alt+2", "selection": "Alt+T", "pin": "", "record": "Alt+4", "toggle_pins": ""}
        assert stored_hotkeys(settings)["pin"] == ""
        manager._on_hotkey(active[parse_hotkey("Alt+2")])
        callbacks["document"].assert_called_once_with()
        dialog._item("reset").click()
        assert dialog._hotkey_texts() == stored_hotkeys(get_settings()) == HOTKEY_DEFAULTS
        assert set(active) == {parse_hotkey(k) for k in HOTKEY_DEFAULTS.values() if k}
        manager._on_hotkey(active[parse_hotkey("Alt+2")])
        callbacks["pin"].assert_called_once_with()
        assert tray.contextMenu().actions()[-2].text() == "贴出剪贴板内容\tAlt+2"
        manager.unregister()
        dialog.deleteLater()
    tray.deleteLater()


def check_unavailable_rollback(app, folder, registry_failure):
    from main import _bind_hotkeys
    from settings import SettingsDialog, stored_hotkeys
    from tray import GlobalHotkey, HOTKEY_DEFAULTS, parse_hotkey
    from tray.hotkey import MOD_NOREPEAT

    settings = QSettings(str(Path(folder) / f"rollback-{registry_failure}.ini"), QSettings.IniFormat)
    active = {}
    attempts = []

    def register(hwnd, hid, modifiers, key):
        combo = (modifiers & ~MOD_NOREPEAT, key)
        attempts.append(combo)
        if combo == parse_hotkey("Alt+T") or combo in active.values():
            return False
        active[hid] = combo
        return True

    manager = GlobalHotkey(app)
    with patch("tray.hotkey._user32") as user, patch("tray.hotkey.show_message"), \
            patch("settings.dialog.get_settings", return_value=settings), \
            patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", return_value=None), \
            patch("settings.dialog._write_autostart") as write, patch("settings.dialog._restore_autostart"), \
            patch("settings.dialog.show_message") as warning:
        user.RegisterHotKey.side_effect = register
        user.UnregisterHotKey.side_effect = lambda hwnd, hid: active.pop(hid)
        apply, _ = _bind_hotkeys(manager, dict.fromkeys(HOTKEY_DEFAULTS), settings, Mock())
        dialog = SettingsDialog(apply_hotkeys=apply)
        attempts.clear()
        if registry_failure:
            write.side_effect = OSError("注册表拒绝访问")
            dialog._autostart.setChecked(True)
            assert not dialog._autostart.isChecked() and not attempts
        else:
            with patch.object(settings, "status", return_value=QSettings.AccessError):
                dialog._hotkeys["screenshot"].setKeySequence("F4")
                dialog._hotkeys["selection"].setKeySequence("Alt+E")
            assert dialog._hotkey_texts() == HOTKEY_DEFAULTS
        assert not dialog.result() and warning.called
        assert parse_hotkey("Alt+T") not in attempts, attempts
        assert "快捷键恢复失败" not in warning.call_args.args[2]
        assert set(active.values()) == {parse_hotkey("Alt+1"), parse_hotkey("Alt+2"), parse_hotkey("Alt+4")}
        assert apply.unavailable == {"selection": "Alt+T"} and stored_hotkeys(settings) == HOTKEY_DEFAULTS
        dialog.deleteLater()
        warning.reset_mock()
        dialog = SettingsDialog(apply_hotkeys=apply)
        assert "冲突未生效" in dialog._hotkeys["selection"].property("text")
        dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
        assert settings.value("theme") == "dark"
        warning.assert_not_called()
        dialog.deleteLater()
        manager.unregister()


def check_immediate(app, folder):
    """同一窗口里改多项、输入未完成时切页、失败后重开，用磁盘文件核对每项。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from settings import SettingsDialog

    path = Path(folder) / "immediate.ini"
    config = QSettings(str(path), QSettings.IniFormat)
    registry = [None]
    with patch("settings.dialog.get_settings", return_value=config), \
            patch("settings.dialog.sys", SimpleNamespace(platform="win32")), \
            patch("settings.dialog._read_autostart", side_effect=lambda: registry[0]), \
            patch("settings.dialog._write_autostart", side_effect=lambda on: registry.__setitem__(0, ("cmd", 1) if on else None)), \
            patch("settings.dialog.show_message") as warning, patch("settings.dialog.show_toast") as toast:
        register = Mock(return_value=None)
        dialog = SettingsDialog(apply_hotkeys=register)
        dialog.show()
        QTest.qWait(40)
        assert not config.allKeys()
        dialog._theme.setCurrentIndex(dialog._theme.findData("dark"))
        assert config.value("theme") == app.property("theme_mode") == "dark"
        assert dialog._item("language") is None
        dialog._img_fmt.setCurrentIndex(dialog._img_fmt.findData("jpg"))
        toggles = {"autostart": True, "snapOnly": True, "guides": True, "sameColor": False,
                   "confirmExit": True, "ocrCopy": True, "ocrPin": False, "warmup": True,
                   "selectionAuto": True, "selectionClipboard": True}
        for name, value in toggles.items():
            dialog._item(name).setChecked(value)
        register.assert_not_called()
        dialog._hotkeys["pin"].setKeySequence("F8")
        register.assert_called_once()
        assert config.value("hotkey/pin") == "F8"
        with patch.object(config, "status", return_value=QSettings.AccessError):
            dialog._theme.setCurrentIndex(dialog._theme.findData("light"))
            assert dialog._theme.currentData() == config.value("theme") == app.property("theme_mode") == "dark"
            dialog._guides.setChecked(False)
            assert dialog._guides.isChecked() and config.value("capture_guides", type=bool)
        assert warning.call_count == 2
        dialog._root.navigate(6)
        dialog._item("advanced").click()
        dialog._channel.setCurrentIndex(dialog._channel.findData("custom"))
        dialog._source.forceActiveFocus()
        dialog._source.selectAll()
        url = "https://dl.example.com/team"
        QTest.keyClicks(dialog._view, url)
        assert config.value("update/url") == ""
        QTest.keyClick(dialog._view, Qt.Key_Return)
        assert dialog.isVisible() and config.value("update/url") == url
        QTest.keyClicks(dialog._view, "/v2")
        assert config.value("update/url") == url
        dialog._root.navigate(2)
        QTest.qWait(30)
        assert config.value("update/url") == url + "/v2"
        dialog._shot_dir.forceActiveFocus()
        QTest.keyClicks(dialog._view, "D:/audit")
        assert not config.contains("screenshot_dir")
        dialog.close()
        # 换路径读取，排除 QSettings 同进程共享缓存造成的假阳性。
        copy = path.with_name("restart.ini")
        copy.write_bytes(path.read_bytes())
        with patch("settings.dialog.get_settings", return_value=QSettings(str(copy), QSettings.IniFormat)):
            reopened = SettingsDialog(apply_hotkeys=register)
        assert reopened._theme.currentData() == "dark" and reopened._item("language") is None
        assert reopened._img_fmt.currentData() == "jpg" and reopened._shot_dir.property("text") == "D:/audit"
        assert reopened._source.property("text") == url + "/v2"
        assert reopened._hotkey_texts()["pin"] == "F8"
        assert {name: reopened._item(name).isChecked() for name in toggles} == toggles
        reopened.show()
        reopened._root.navigate(6)
        reopened._item("advanced").click()
        QTest.qWait(30)
        reopened._source.forceActiveFocus()
        reopened._source.setProperty("text", "http://unsafe.invalid")
        QTest.keyClick(reopened._view, Qt.Key_Return)
        assert reopened.isVisible() and "https://" in reopened._root.property("sourceError")
        assert reopened._s.value("update/url") == url + "/v2"
        reopened._root.navigate(2)
        reopened._shot_dir.forceActiveFocus()
        reopened._shot_dir.setProperty("text", "D:/other")
        with patch.object(reopened._s, "status", return_value=QSettings.AccessError):
            reopened.close()
        assert not reopened.isVisible() and reopened._s.value("screenshot_dir") == "D:/audit"
        assert "目录未保存" in toast.call_args.args[0]
        reopened.deleteLater()
        dialog.deleteLater()


def main():
    app = QApplication.instance() or QApplication([])
    from styles import apply_theme
    apply_theme(app, "light")
    check_restore_writes_original()
    with TemporaryDirectory() as upgrade:
        check_restore_defaults(app, upgrade)
    with TemporaryDirectory() as folder:
        check_immediate(app, folder)
        check_frozen_entries(folder)
        check_tray(app, folder)
        check_unavailable_rollback(app, folder, False)
        check_unavailable_rollback(app, folder, True)
        check_sync_failure(folder, None, True)
        # 自启原本指向另一个目录的版本，在这里关掉：回滚要写回那条原命令，不能换成当前程序的路径。
        check_sync_failure(folder, (r'"C:\Apps\GridStruct-stable\GridStruct.exe"', 2), False)
    print("PASS: a failed settings write rolls back hotkeys, the exact autostart registry entry and in-memory values")


if __name__ == "__main__":
    main()
