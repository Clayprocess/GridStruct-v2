"""界面使用 TranslationClient，独立 host 按需创建 TranslationService。"""

from .package import (
    ABI, PACKAGE_ID, PLATFORM, RUNTIME_FILES, SCHEMA,
    RuntimeMetadata, TranslationCancelled, TranslationError,
    install_package, is_installed, uninstall_package, use_install, verify_install,
)

__all__ = [
    "ABI", "PACKAGE_ID", "PLATFORM", "RUNTIME_FILES", "SCHEMA",
    "RuntimeMetadata", "TranslationCancelled", "TranslationError",
    "install_package", "is_installed", "uninstall_package", "use_install", "verify_install",
    "TranslationClient", "TranslationService", "run_host",
    "detect_direction", "integrity_warning", "skip_reason",
]


def __getattr__(name):
    if name in {"TranslationClient", "run_host"}:
        from . import host
        return getattr(host, name)
    if name == "TranslationService":
        from .service import TranslationService
        return TranslationService
    if name in {"detect_direction", "integrity_warning", "skip_reason"}:
        from . import integrity
        return getattr(integrity, name)
    raise AttributeError(name)
