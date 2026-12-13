"""便携配置随应用目录保存；首次启动保留并迁移旧注册表配置。"""

import sys
from pathlib import Path

from PySide6.QtCore import QSettings

from tray import HOTKEY_DEFAULTS, parse_hotkey


_V1_DEFAULTS = {"screenshot": "Ctrl+1", "document": "", "selection": "Alt+Q"}


def stored_hotkeys(settings, defaults=HOTKEY_DEFAULTS):
    """先认领已保存的组合，再给缺失项分配默认键，按 Windows 实际键码防撞。"""
    result = {}
    used = set()
    for name in sorted(defaults, key=lambda name: not settings.contains(f"hotkey/{name}")):
        path = f"hotkey/{name}"
        text = settings.value(path, defaults[name])
        try:
            key = parse_hotkey(text) if text else None
        except ValueError:
            text = defaults[name]
            key = parse_hotkey(text) if text else None
        if key in used and not settings.contains(path):
            text = ""
        result[name] = text
        if key:
            used.add(key)
    return {name: result[name] for name in defaults}


def data_directory(*, create=True) -> Path:
    root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    path = root / "user-data"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def get_settings() -> QSettings:
    path = data_directory() / "settings.ini"
    first_run = not path.exists()
    settings = QSettings(str(path), QSettings.IniFormat)
    if settings.status() != QSettings.NoError:
        raise OSError(f"无法读取配置文件，文件可能已损坏：{path}")
    if first_run:
        legacy = QSettings("GridStruct", "GridStruct")
        for key in legacy.allKeys():
            settings.setValue(key, legacy.value(key))
    if settings.value("config_version", 0, type=int) < 2:
        if not first_run or settings.allKeys():
            # v1 只在点保存后才落盘。先冻结旧入口（含已被占用的划词默认键），再分配新键。
            for name, text in stored_hotkeys(settings, HOTKEY_DEFAULTS | _V1_DEFAULTS).items():
                if not settings.contains(f"hotkey/{name}"):
                    settings.setValue(f"hotkey/{name}", text)
        settings.setValue("config_version", 2)
        settings.sync()
        if settings.status() != QSettings.NoError:
            raise OSError(f"无法保存配置文件，请检查文件夹写入权限：{path}")
    return settings


def translation_warmup_enabled(settings):
    # QSettings 的 bool 转换也会把不认识的非空字符串判为真。
    return str(settings.value("translation/warmup", False)).lower() == "true"
