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
    "download_package", "can_resume_download", "download_state", "download_identity", "discard_download",
    "TranslationClient", "TranslationService", "run_host",
    "TranslationResult", "check_result", "detect_direction", "integrity_warning", "is_value_block", "skip_reason",
    "Glossary", "GlossaryFile", "load_glossary", "normalize_glossary_key",
    "import_glossary_file", "delete_glossary_file", "open_glossary_dir",
    "ensure_default_finance", "builtin_finance_path", "builtin_finance_sha256",
]


def __getattr__(name):
    if name in {"download_package", "can_resume_download", "download_state", "download_identity", "discard_download"}:
        from . import download
        return getattr(download, name)
    if name in {"TranslationClient", "run_host"}:
        from . import host
        return getattr(host, name)
    if name == "TranslationService":
        from .service import TranslationService
        return TranslationService
    if name in {"TranslationResult", "check_result", "detect_direction", "integrity_warning",
                "is_value_block", "skip_reason"}:
        from . import integrity
        return getattr(integrity, name)
    if name in {"Glossary", "GlossaryFile", "load_glossary", "normalize_glossary_key",
                "import_glossary_file", "delete_glossary_file", "open_glossary_dir",
                "ensure_default_finance", "builtin_finance_path", "builtin_finance_sha256"}:
        from . import glossary
        return getattr(glossary, name)
    raise AttributeError(name)
