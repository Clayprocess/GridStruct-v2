# settings 模块公开接口

from .crash import install_crash_logger
from .storage import (
    stored_hotkeys, data_directory, get_settings, translation_warmup_enabled,
    translation_glossary_enabled, translation_glossary_disabled_files,
)
from .dialog import SettingsDialog, check_updates, _VERSION as VERSION

__all__ = [
    "stored_hotkeys", "translation_warmup_enabled", "translation_glossary_enabled",
    "translation_glossary_disabled_files", "SettingsDialog",
    "VERSION", "check_updates", "data_directory", "get_settings", "install_crash_logger",
]
