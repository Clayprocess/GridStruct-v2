# settings 模块公开接口（PEP 562 惰性导出，避免读取版本/配置时拉起 QML 与更新模块）

from pathlib import Path
import re


def _read_version() -> str:
    # 源码运行直接从唯一真值源 settings/dialog.py 读取版本号，不导入 QML/QtQuick 运行时；
    # 便携冻结包无 .py 源码时再回落导入 dialog._VERSION，保证版本单一真值源。
    dialog_file = Path(__file__).with_name("dialog.py")
    if dialog_file.is_file():
        match = re.search(r'^_VERSION = "([^"\n]+)"$', dialog_file.read_text(encoding="utf-8"), re.MULTILINE)
        if match:
            return match.group(1)
    from .dialog import _VERSION
    return _VERSION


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
    "SettingsDialog",
    "VERSION", "check_updates", "data_directory", "get_settings", "install_crash_logger",
]


def __getattr__(name: str):
    if name == "install_crash_logger":
        from .crash import install_crash_logger
        value = install_crash_logger
    elif name in ("stored_hotkeys", "get_settings", "translation_warmup_enabled", "translation_glossary_enabled"):
        from . import storage
        value = getattr(storage, name)
    elif name == "SettingsDialog":
        from .dialog import SettingsDialog
        value = SettingsDialog
    elif name == "check_updates":
        from .dialog import check_updates
        value = check_updates
    elif name == "VERSION":
        value = _read_version()
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
