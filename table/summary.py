"""工作台和截图卡片共用数字口径；工作台选区复用 Excel 导出列语义与单格类型覆盖。"""

from dataclasses import dataclass

from number_summary import Summary, summarize

from .excel import column_types, excel_cell

__all__ = ["SelectionStats", "Summary", "selection_summary", "summarize", "summarize_selection"]


@dataclass(frozen=True)
class SelectionStats:
    summary: Summary | None
    excluded: int = 0


def _excel_summary_texts(document, selected, *, types=None) -> tuple[list[str], int]:
    col_types = types if types is not None else column_types(document)
    included = []
    excluded = 0
    for row, column in selected:
        cell = document.cell(row, column)
        value, pattern = excel_cell(cell, col_types[column])
        if pattern == "@":
            if cell.text.strip():
                excluded += 1
            continue
        if pattern.endswith("%"):
            included.append(f"{value.scaleb(2):f}%")
        else:
            included.append(f"{value:f}")
    return included, excluded


def selection_summary(document, selected, *, types=None) -> SelectionStats:
    """复用 table/excel.py 导出判定：返回可计算汇总与被排除的非空单元格数。"""
    included, excluded = _excel_summary_texts(document, selected, types=types)
    return SelectionStats(summarize(included), excluded)


def summarize_selection(document, selected, *, types=None):
    return selection_summary(document, selected, types=types).summary
