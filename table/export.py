"""剪贴板（TSV + HTML）、CSV、HTML 和 XLSX 共用表格输出规则。"""

import csv
import re
from html import escape
from io import StringIO
from math import ceil
from unicodedata import east_asian_width

from styles import tokens as T
from .amounts import clean_excel_amount
from .excel import column_types, excel_cell, output_type
from .continuation import stack as stack
from .review import join_lines
from .session import SHEET_NAME as SHEET_NAME
from .model import CORRECTED, CellMerge, GridSpec, TableCell, TableDocument
from .validation import Severity, severity

FONT_NAME = "Microsoft YaHei UI"
MINIMUM_COLUMN_WIDTH = 8.0
MAXIMUM_COLUMN_WIDTH = 42.0
DEFAULT_ROW_HEIGHT = 22.0
MAXIMUM_ROW_HEIGHT = 110.0

# 货币代码紧贴数字时可能是单元格引用（+USD1），不能沿用金额清洗的宽松规则。
_SIGNED_NUMBER = re.compile(
    r"[+-] *(?:[¥￥$€£] *|(?:RMB|CNY|USD|HKD|EUR) +)?"
    r"(?:(?:[0-9]+|[0-9]{1,3}(?:(?: *, *[0-9]{3})+|(?: +[0-9]{3})+))(?:\.[0-9]+)?|\.[0-9]+)",
    re.IGNORECASE | re.ASCII,
)


def single_line(text):
    return join_lines(text.splitlines()).replace("\t", " ")


def selection_document(document, selected, *, clean=False, flatten=True, types=None):
    """只输出选中的锚点，跨格与不连续选区之间的空位都保留。"""
    rows, columns = zip(*selected)
    top, left = min(rows), min(columns)
    bottom, right = max(rows) + 1, max(columns) + 1
    spans = []
    for merge in document.grid.merges:
        if (merge.top, merge.left) in selected:
            bottom, right = max(bottom, merge.bottom), max(right, merge.right)
            spans.append(CellMerge(merge.top - top, merge.left - left, merge.bottom - top, merge.right - left))
    cells = [[TableCell()] * (right - left) for _ in range(bottom - top)]
    # 截取后可能只剩一格，必须先按原列判定，再携带结果。
    types = types or column_types(document)
    for r, c in selected:
        cell = document.cell(r, c)
        text = single_line(cell.text) if flatten else cell.text
        _, pattern = excel_cell(cell, types[c])
        if clean and pattern != "@":
            text = clean_excel_amount(text)
        mode = output_type(cell, types[c]) if pattern == "@" else "number"
        cells[r - top][c - left] = TableCell(text, export_type=mode)
    grid = GridSpec(tuple(range(bottom - top + 1)), tuple(range(right - left + 1)), tuple(spans))
    return TableDocument(grid, tuple(map(tuple, cells)))


def _formula(value):
    text = re.sub(r"^[\s\ufeff]+", "", value).rstrip()
    if text.startswith(("+", "-")) and len(text) > 1:
        return not _SIGNED_NUMBER.fullmatch(re.sub(r"[\u00a0\u202f\u3000]", " ", text))
    return text.startswith(("=", "@", "{=", "＝", "＠"))


def spreadsheet_text(value):
    """纯文本无法携带 Excel 单元格类型，公式前加单引号。"""
    return "'" + value if _formula(value) else value


def _delimited(rows, delimiter):
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter=delimiter, lineterminator="\r\n")
    writer.writerows(rows)
    return output.getvalue()


def to_tsv(document, *, excel_clipboard=True):
    """剪贴板防公式执行，文档草稿投影仍保留原文。"""
    if not excel_clipboard:
        return _delimited(document.rows, "\t")
    types = column_types(document)
    # TSV 没有类型字段，保留原文和小数位；只给有执行风险的文本加引号。
    rows = ([spreadsheet_text(cell.text) if excel_cell(cell, types[c])[1] == "@" else cell.text
             for c, cell in enumerate(row)] for row in document.cells)
    return _delimited(rows, "\t")


def to_csv(document):
    return _delimited((map(spreadsheet_text, row) for row in document.rows), ",")


def _excel_attributes(cell, column_type):
    value, pattern = excel_cell(cell, column_type)
    if pattern == "@":
        if value and (output_type(cell, column_type) == "text" or _formula(value) or any(c.isdigit() for c in value)):
            return r''' style="mso-number-format:'\@'"'''
        return ""
    if cell.text == str(value) and len(cell.text) < 12:
        return ""
    # 货币、括号负数和百分比不能依赖目标软件按地区猜测。
    return (' xmlns:x="urn:schemas-microsoft-com:office:excel"'
            f''' x:num="{value:f}" style="mso-number-format:'{escape(pattern)}'"''')


def to_html(document, *, excel_clipboard=False):
    """合并格保留行列跨度；Excel 文本标记只用于剪贴板，不写入网页导出。"""
    grid, rows = document.grid, []
    types = column_types(document) if excel_clipboard else ()
    for row, values in enumerate(document.cells):
        cells = []
        for column, cell in enumerate(values):
            if grid.is_covered(row, column):
                continue
            merge = grid.merge_at(row, column)
            attributes = ""
            if merge is not None and merge.bottom - merge.top > 1:
                attributes += f' rowspan="{merge.bottom - merge.top}"'
            if merge is not None and merge.right - merge.left > 1:
                attributes += f' colspan="{merge.right - merge.left}"'
            if excel_clipboard:
                attributes += _excel_attributes(cell, types[column])
            cells.append(f"<td{attributes}>{escape(cell.text).replace(chr(10), '<br>')}</td>")
        rows.append(f"<tr>{''.join(cells)}</tr>")
    return f"<table>{''.join(rows)}</table>"


def _sheets(content):
    """单张表或 [(工作表名, 表), ...]；截图/贴图只有一张表，用默认表名。"""
    return [(SHEET_NAME, content)] if isinstance(content, TableDocument) else list(content)


def save(content, path, *, frozen=None, audit=False, pages=None):
    """按扩展名写文件；content 为一张表或 [(工作表名, 表), ...]。

    XLSX 每张表一个工作表；HTML 依次排列、各带表名标题；CSV 只能放一张表，多张时报 ValueError。
    frozen 按工作表名记录冻结的 (行数, 列数)，只写入 XLSX。
    pages 按工作表名记录各段原始页码，只有开启 audit 才写入批注。
    CSV 带 BOM，Excel 双击打开中文不乱码。
    """
    sheets = _sheets(content)
    suffix = path.rsplit(".", 1)[-1].lower()
    if suffix == "xlsx":
        from xlsxwriter.exceptions import FileCreateError
        try:
            _save_xlsx(sheets, path, frozen, audit, pages)
        except FileCreateError as error:
            # XlsxWriter 包装了文件写入异常，统一为与 CSV/HTML 相同的 IO 错误交给界面提示。
            if error.args and isinstance(error.args[0], OSError):
                raise OSError(error.args[0].errno, str(error)) from error
            raise OSError(str(error)) from error
        return
    if suffix == "csv":
        if len(sheets) > 1:
            raise ValueError(f"CSV 仅支持单张表格（当前共 {len(sheets)} 张），请改用 Excel 工作簿（.xlsx）或网页导出。")
        content, encoding = to_csv(sheets[0][1]), "utf-8-sig"
    else:
        body = to_html(sheets[0][1]) if len(sheets) == 1 else "".join(
            f"<h2>{escape(name)}</h2>{to_html(document)}" for name, document in sheets)
        content = ('<!doctype html><html><head><meta charset="utf-8"><title>表格识别结果</title></head><body>'
                   f"{body}</body></html>")
        encoding = "utf-8"
    with open(path, "w", encoding=encoding, newline="") as handle:
        handle.write(content)


def _save_xlsx(sheets, path, frozen, audit, pages):
    import xlsxwriter
    options = {"strings_to_formulas": False, "strings_to_urls": False, "strings_to_numbers": False}
    with xlsxwriter.Workbook(path, options) as workbook:
        base = {"border": 1, "border_color": T.LIGHT["border"], "font_name": FONT_NAME, "font_size": 10,
                "text_wrap": True, "valign": "vcenter"}
        colors = {Severity.WARNING: T.LIGHT["table_pending"], Severity.ERROR: T.LIGHT["table_error"]}
        formats = {}

        def style(pattern, level):
            key = pattern, level
            if key not in formats:
                options = {**base, "num_format": pattern}
                if level:
                    options["bg_color"] = colors[level]
                formats[key] = workbook.add_format(options)
            return formats[key]

        for name, document in sheets:
            sheet = workbook.add_worksheet(name)
            if frozen and name in frozen:
                rows, columns = document.grid.freeze_panes(*frozen[name])
                if rows or columns:
                    sheet.freeze_panes(rows, columns)
            sources = pages[name] if pages else ()
            _write_sheet(sheet, document, style, audit, sources)


def _audit_note(cell, page):
    parts = [f"来源：第 {page} 页"] if page and (cell.text or cell.original_text) else []
    if (cell.status == CORRECTED or cell.corrections) and cell.text != cell.original_text:
        parts.append(f"识别原值：{cell.original_text or '（空）'} → 修改为：{cell.text or '（空）'}")
    return "｜".join(parts)


def _write_sheet(sheet, document, style, audit, sources):
    grid = document.grid
    widths = _column_widths(document)
    for column, width in enumerate(widths):
        sheet.set_column(column, column, width)
    for row, height in enumerate(_row_heights(document, widths)):
        sheet.set_row(row, height)
    types = column_types(document)
    starts = [0, *(row for row, _ in document.page_starts)]
    if not sources:
        sources = range(1, len(starts) + 1)
    page_at = dict(zip(starts, sources))
    page = None
    for row, values in enumerate(document.cells):
        page = page_at.get(row, page)
        for column, cell in enumerate(values):
            if grid.is_covered(row, column):
                continue
            items = [item for item in document.findings.get((row, column), ()) if item.exportable]
            value, pattern = excel_cell(cell, types[column])
            fmt = style(pattern, severity(items) if items else None)
            merge = grid.merge_at(row, column)
            if merge is not None:
                sheet.merge_range(merge.top, merge.left, merge.bottom - 1, merge.right - 1, "", fmt)
            if pattern == "@":
                sheet.write_string(row, column, value, fmt)
            else:
                sheet.write_number(row, column, value, fmt)
            notes = [item.message if item.is_total else f"GridStruct-V2 提示：{item.message}，请人工核对。"
                     for item in items]
            if audit and (note := _audit_note(cell, page)):
                notes.append(note)
            if notes:
                sheet.write_comment(row, column, "\n".join(notes),
                                    {"author": "GridStruct-V2", "visible": False, "width": 275,
                                     "height": 55 * len(notes)})


def _spans(document, row, column):
    merge = document.grid.merge_at(row, column)
    return (1, 1) if merge is None else (merge.bottom - merge.top, merge.right - merge.left)


def _column_widths(document):
    widths = [MINIMUM_COLUMN_WIDTH] * document.grid.column_count
    for row, values in enumerate(document.rows):
        for column, value in enumerate(values):
            if document.grid.is_covered(row, column):
                continue
            span = _spans(document, row, column)[1]
            preferred = min(MAXIMUM_COLUMN_WIDTH, max(MINIMUM_COLUMN_WIDTH, (_display_width(value) + 2) / span))
            for index in range(column, column + span):
                widths[index] = max(widths[index], preferred)
    return widths


def _row_heights(document, widths):
    heights = [DEFAULT_ROW_HEIGHT] * document.grid.row_count
    for row, values in enumerate(document.rows):
        for column, value in enumerate(values):
            if document.grid.is_covered(row, column):
                continue
            row_span, column_span = _spans(document, row, column)
            available = sum(widths[column:column + column_span])
            lines = sum(max(1, ceil(_display_width(line) / max(1, int(available) - 1))) for line in value.split("\n"))
            total = min(MAXIMUM_ROW_HEIGHT * row_span, max(DEFAULT_ROW_HEIGHT * row_span, 17.0 * lines + 5.0))
            for index in range(row, row + row_span):
                heights[index] = max(heights[index], total / row_span)
    return heights


def _display_width(value):
    """全角字符按 2 个字符宽度估算 Excel 列宽。"""
    return max((sum(4 if c == "\t" else 2 if east_asian_width(c) in {"F", "W"} else 1 for c in line)
                for line in value.split("\n")), default=0)
