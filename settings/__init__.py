# settings 模块公开接口

from .crash import install_crash_logger
from .storage import (
    stored_hotkeys, get_settings, translation_warmup_enabled,
    translation_glossary_enabled, translation_glossary_disabled_files,
    translation_glossary_builtin_finance_enabled,
)
from .dialog import SettingsDialog, check_updates, _VERSION as VERSION


def data_directory(*args, **kwargs):
    # 保持公开入口可被测试和便携运行时替换，避免缓存 storage 的旧函数对象。
    from . import storage
    try:
        return storage.data_directory(*args, **kwargs)
    except TypeError:
        # 既有离屏测试用无参 lambda 替换路径解析，兼容其只读调用。
        if args or set(kwargs) != {"create"}:
            raise
        return storage.data_directory()

__all__ = [
    "stored_hotkeys", "translation_warmup_enabled", "translation_glossary_enabled",
    "translation_glossary_disabled_files", "SettingsDialog",
    "translation_glossary_builtin_finance_enabled",
    "VERSION", "check_updates", "data_directory", "get_settings", "install_crash_logger",
]
