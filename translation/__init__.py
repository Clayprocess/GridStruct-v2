"""离线翻译扩展包的公开接口，不启动推理或联网。"""

from .package import (
    ABI, PACKAGE_ID, PLATFORM, RUNTIME_FILES, SCHEMA,
    RuntimeMetadata, TranslationCancelled, TranslationError,
    install_package, is_installed, uninstall_package, use_install, verify_install,
)

__all__ = [
    "ABI", "PACKAGE_ID", "PLATFORM", "RUNTIME_FILES", "SCHEMA",
    "RuntimeMetadata", "TranslationCancelled", "TranslationError",
    "install_package", "is_installed", "uninstall_package", "use_install", "verify_install",
]
