"""表格包公开入口：按 PEP 562 惰性加载子模块，避免导入 table.session 等纯逻辑模块时拉起 QtWidgets。"""

from importlib import import_module

_EXPORTS = {
    "SelectionSummary": ("workbench", "SelectionSummary"),
    "copy_capture_table": ("workbench", "copy_capture_table"),
    "summarize_selection": ("summary", "summarize_selection"),
    "selection_document": ("export", "selection_document"),
    "spreadsheet_text": ("export", "spreadsheet_text"),
    "to_html": ("export", "to_html"),
    "to_tsv": ("export", "to_tsv"),
    "capture_layout": ("capture", "capture_layout"),
    "capture_tables": ("capture", "capture_tables"),
    "CaptureReference": ("document_reference", "CaptureReference"),
    "has_header": ("document", "has_header"),
    "open_document": ("controller", "open_document"),
    "open_table": ("controller", "open_table"),
    "open_text_workbench": ("controller", "open_text_workbench"),
    "TableDialog": ("dialog", "TableDialog"),
    "ColumnGroup": ("layout", "ColumnGroup"),
    "PageLayout": ("layout", "PageLayout"),
    "SourceSpan": ("model", "SourceSpan"),
    "TableBlock": ("layout", "TableBlock"),
    "TextBlock": ("layout", "TextBlock"),
    "build_page_layout": ("layout", "build_page_layout"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    value = getattr(import_module(f".{module_name}", __name__), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
