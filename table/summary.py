"""工作台和截图卡片共用数字口径。"""

from number_summary import Summary, summarize

from .amounts import clean_excel_amount
from .export import single_line

__all__ = ["Summary", "summarize", "summarize_selection"]


def summarize_selection(document, selected):
    return summarize(clean_excel_amount(single_line(document.cell(*cell).text)) for cell in selected)
