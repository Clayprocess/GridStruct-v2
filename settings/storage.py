"""便携配置随应用目录保存；首次启动保留并迁移旧注册表配置。"""

import sys
from pathlib import Path

from PySide6.QtCore import QSettings

from tray import HOTKEY_DEFAULTS, parse_hotkey


def stored_hotkeys(settings):
    """先保留有效配置，再给缺失或损坏项分配未占用的默认键。"""
    result = {}
    used = set()
    for name in HOTKEY_DEFAULTS:
        path = f"hotkey/{name}"
        if not settings.contains(path):
            continue
        text = settings.value(path)
        try:
            if text:
                used.add(parse_hotkey(text))
        except ValueError:
            continue
        result[name] = text
    for name, text in HOTKEY_DEFAULTS.items():
        if name in result:
            continue
        key = parse_hotkey(text) if text else None
        result[name] = "" if key in used else text
        if key:
            used.add(key)
    return {name: result[name] for name in HOTKEY_DEFAULTS}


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
        settings.setValue("config_version", 2)
        settings.sync()
        if settings.status() != QSettings.NoError:
            raise OSError(f"无法保存配置文件，请检查文件夹写入权限：{path}")
    return settings


def translation_warmup_enabled(settings):
    # QSettings 的 bool 转换也会把不认识的非空字符串判为真。
    return str(settings.value("translation/warmup", False)).lower() == "true"


def translation_glossary_enabled(settings):
    return str(settings.value("translation/glossary_enabled", False)).lower() == "true"


def translation_glossary_disabled_files(settings):
    value = settings.value("translation/glossary_disabled_files", [], type=list)
    if isinstance(value, str):
        return [item for item in value.split(",") if item]
    return [str(item) for item in (value or [])]


def translation_glossary_builtin_finance_enabled(settings):
    return str(settings.value("translation/glossary_builtin_finance", False)).lower() == "true"
