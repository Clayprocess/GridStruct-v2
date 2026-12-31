"""工作台和截图卡片共用数字口径；工作台选区复用 Excel 导出列语义与单格类型覆盖。"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext

from number_summary import Summary, summarize

from .excel import excel_cell

__all__ = ["SelectionStats", "Summary", "selection_summary", "summarize", "summarize_selection"]


@dataclass(frozen=True)
class SelectionStats:
    summary: Summary | None
    excluded: int = 0


def _summarize_decimals(numbers: list[tuple[Decimal, str]]) -> Summary | None:
    count = len(numbers)
    if count < 2:
        return None
    suffix = numbers[0][1]
    if any(unit != suffix for _, unit in numbers):
        return Summary(count)
    # 与 number_summary.summarize 保持同精度与舍入口径，消除 Decimal→str→regex→Decimal 往返。
    places = max(max(0, -value.as_tuple().exponent) for value, _ in numbers)
    digits = max(value.adjusted() for value, _ in numbers) + 1
    with localcontext() as context:
        context.prec = max(1, digits) + places + 2 * len(str(count)) + 3
        context.rounding = ROUND_HALF_UP
        total = sum(value for value, _ in numbers)
        mean = round(total / count, max(places, 2))
        average = f"{mean if mean else abs(mean):,f}"
        if places < 2:
            average = average.rstrip("0").rstrip(".")
        return Summary(count, f"{total:,.{places}f}" + suffix, average + suffix)


def selection_summary(document, selected, *, types=None) -> SelectionStats:
    """复用 table/excel.py 导出判定：返回可计算汇总与被排除的非空单元格数。"""
    col_types = types if types is not None else document.column_types
    included: list[tuple[Decimal, str]] = []
    excluded = 0
    for row, column in selected:
        cell = document.cell(row, column)
        value, pattern = excel_cell(cell, col_types[column])
        if pattern == "@":
            if cell.text.strip():
                excluded += 1
            continue
        if pattern.endswith("%"):
            included.append((value.scaleb(2), "%"))
        else:
            included.append((value, ""))
    return SelectionStats(_summarize_decimals(included), excluded)


def summarize_selection(document, selected, *, types=None):
    return selection_summary(document, selected, types=types).summary
