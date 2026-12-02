"""文字模式的离线翻译；不读取 OCR 或表格状态，不接入主程序更新协议。"""

from .service import TranslationService, TranslationError, TranslationCancelled

__all__ = ["TranslationDialog", "TranslationCard", "TranslationService", "TranslationError", "TranslationCancelled"]


def __getattr__(name):
    if name in ("TranslationDialog", "TranslationCard"):
        from .dialog import TranslationCard, TranslationDialog
        return TranslationCard if name == "TranslationCard" else TranslationDialog
    raise AttributeError(name)
