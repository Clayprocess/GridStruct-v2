"""便携配置随应用目录保存；首次启动保留并迁移旧注册表配置。"""

import sys
from pathlib import Path

from PySide6.QtCore import QSettings

from tray import HOTKEY_DEFAULTS, parse_hotkey


def stored_hotkeys(settings):
    """启动和保存失败回滚必须使用同一套实际组合。旧用户已用 Alt+Q 时保留原入口。"""
    result = {}
    used = set()
    for name, default in HOTKEY_DEFAULTS.items():
        text = settings.value(f"hotkey/{name}", default)
        try:
            key = parse_hotkey(text) if text or name == "screenshot" else None
        except ValueError:
            text = default
            key = parse_hotkey(default) if default else None
        if name == "selection" and key in used and not settings.contains("hotkey/selection"):
            text = ""
        result[name] = text
        if key:
            used.add(key)
    return result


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
        settings.setValue("config_version", 1)
        settings.sync()
        if settings.status() != QSettings.NoError:
            raise OSError(f"无法保存配置文件，请检查文件夹写入权限：{path}")
    return settings


def translation_warmup_enabled(settings):
    # QSettings 的 bool 转换也会把不认识的非空字符串判为真。
    return str(settings.value("translation/warmup", False)).lower() == "true"
