"""八条永久数据红线。只放行已复现的业务缺口，准备数据、写文件等错误仍须失败。"""

import csv
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PySide6.QtGui import QImage
from xlsxwriter.utility import xl_rowcol_to_cell

from table import TableDialog, copy_capture_table, export
from table.amounts import total_warnings
from table.analysis import TableResult
from table.dialog import _PageState, _TableState
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import CORRECTED, GridSpec, Rect, TableCell, TableDocument, Token
from table.pages import ImagePage
from table.review import TableReview
from table.validation import Severity
from table.workbench import SEVERITY_ROLE

FIRST_PAGE = (("项目", "金额"), ("甲", "12.00"), ("合计", "13.00"))


class KnownGap(AssertionError):
    """只有明确观察到当前错误输出时，才算预期失败。"""


def document(*rows):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)))
    return TableDocument(grid, tuple(tuple(TableCell(v) for v in row) for row in rows))


def assert_sheet_text(book, rows, number=1):
    # 共享字符串表可能仍留有已丢失的内容，必须按工作表的实际单元格引用回读。
    sheet = ET.fromstring(book.read(f"xl/worksheets/sheet{number}.xml"))
    assert sheet.find(".//{*}f") is None
    cells = sheet.findall("{*}sheetData/{*}row/{*}c")
    expected = {xl_rowcol_to_cell(r, c): value
                for r, row in enumerate(rows) for c, value in enumerate(row)}
    assert len(cells) == len(expected)
    strings = ET.fromstring(book.read("xl/sharedStrings.xml"))
    actual = {}
    for cell in cells:
        assert cell.get("t") == "s"
        index = int(cell.findtext("{*}v"))
        assert 0 <= index < len(strings)
        actual[cell.get("r")] = strings[index].findtext("{*}t")
    assert actual == expected


def assert_xlsx_text(tmp_path, *values):
    path = tmp_path / "table.xlsx"
    export.save(document(values), str(path))
    with ZipFile(path) as book:
        assert_sheet_text(book, (values,))


def _workbench(qapp, page_count):
    # 只调用复制、导出入口，不显示窗口，避免离屏 Qt 回收共享屏幕对象。
    image = QImage(200, 120, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog([ImagePage(image) for _ in range(page_count)])
    dialog._file_document = page_count > 1
    tokens = tuple(Token(text, 1, Rect(c * 100 + 5, r * 40 + 5, c * 100 + 75, r * 40 + 25))
                   for r, row in enumerate(FIRST_PAGE) for c, text in enumerate(row))
    grid = GridSpec((0, 40, 80, 120), (0, 100, 200))
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
    dialog.apply_analysis(tokens, [TableResult(None, tokens, suggestion)])
    try:
        yield dialog
    finally:
        qapp.clipboard().clear()
        dialog.close()


@pytest.fixture
def workbench(qapp):
    yield from _workbench(qapp, 1)


@pytest.fixture
def multipage(qapp):
    yield from _workbench(qapp, 2)


def copy_whole(dialog, qapp):
    with patch("table.dialog.show_toast"):
        dialog._copy()
    return qapp.clipboard().mimeData()


# 1、2. Excel 剪贴板须同时保留原始字符和文本格式，文件检查实际单元格类型。
@pytest.mark.parametrize("value", ["1234567890123456", "12345678901234567",
                                   "123456789012345678", "1234567890123456789", "001234"])
def test_identifiers(workbench, qapp, tmp_path, value):
    workbench._review.edit(1, 0, value)
    mime = copy_whole(workbench, qapp)
    assert mime.text().splitlines()[1].split("\t")[0] == value
    assert rf"""<td style="mso-number-format:'\@'">{value}</td>""" in mime.html()
    assert export.selection_document(document((value,)), {(0, 0)}, clean=True).rows == ((value,),)
    assert_xlsx_text(tmp_path, value)


# 3. 原文和清洗后的数值分别验证。
@pytest.mark.parametrize("raw", ["-1,234.56", "(1,234.56)"])
def test_negative(tmp_path, raw):
    result = export.selection_document(document((raw,)), {(0, 0)}, clean=True)
    assert export.to_tsv(result) == "-1234.56\r\n"
    assert_xlsx_text(tmp_path, raw, result.cell(0, 0).text)


# 4. 从工作台组表入口验证，覆盖列数增加、等宽换序及漏列。
def continuation_page(doc):
    review = TableReview((), doc.grid)
    review.document = doc
    suggestion = Suggestion(Candidate(doc.grid, STRUCTURE, 1), (), "")
    table = _TableState(review=review, joined=True, suggestion=suggestion, cell=(0, 0))
    return _PageState(tokens=(), tables=[table])


@pytest.mark.parametrize("header, row", [
    (("项目", "数量", "金额"), ("乙", "2", "24.00")),
    (("金额", "项目"), ("24.00", "乙")),
    (("姓名", "数量"), ("乙", "24.00")),
    (("乙",), ("24.00",)),
])
def test_incompatible_continuation(multipage, header, row):
    doc = document(header, row)
    multipage._states[1] = continuation_page(doc)
    sheets = multipage._sheets()
    assert [sheet.rows for _, sheet, _ in sheets] == [FIRST_PAGE, (header, row)]
    assert sheets[1][1] is doc
    assert "请检查" in multipage._pending_note(sheets)


def test_align_missing_column_and_copy(multipage, qapp, tmp_path):
    first = document(("项目", "期初", "期末"), ("A", "100", "200"))
    multipage._review.document = first
    page = document(("项目", "期末"), ("B", "300"))
    multipage._states[1] = continuation_page(page)
    assert copy_whole(multipage, qapp).text().splitlines() == ["项目\t期初\t期末", "A\t100\t200", "B\t\t300"]
    save_workbook(multipage, tmp_path, ((*first.rows, ("B", "", "300")),))
    assert multipage._states[1].tables[0].review.document is page
    # 首段修改后映射不再唯一，已勾选的续页也必须恢复独立输出。
    multipage._review.document = document(("项目", "期末", "期末"), ("A", "100", "200"))
    sheets = multipage._sheets()
    assert [sheet.rows for _, sheet, _ in sheets] == [multipage._review.document.rows, page.rows]
    assert "重复" in multipage._pending_note(sheets)


@pytest.mark.parametrize("rows", [(("乙", "24.00"),), (FIRST_PAGE[0], ("乙", "24.00"))])
def test_compatible_continuation(multipage, rows):
    multipage._states[1] = continuation_page(document(*rows))
    review = multipage._states[1].tables[0].review
    review.edit(len(rows) - 1, 1, "25.00")
    (_, combined, members), = multipage._sheets()
    assert members == [(0, 0), (1, 0)]
    assert combined.rows == FIRST_PAGE + (("乙", "25.00"),)
    assert combined.cells[-1][1].status == CORRECTED


@pytest.mark.parametrize("tail", [(), (("北京", "李四"),)])
def test_headerless_subset_keeps_manual_edit(multipage, qapp, tmp_path, tail):
    first = (("上海", "华东", "张三"), ("北京", "华北", "王五"))
    multipage._review.document = document(*first)
    multipage._states[1] = continuation_page(document(("上海", "张叁"), *tail))
    multipage.show_page(1)
    multipage._table.item(0, 1).setText("张三")
    expected = (("上海", "张三"), *tail)
    assert multipage._review.document.cell(0, 1).status == CORRECTED
    _, _, note = save_workbook(multipage, tmp_path, (first, expected))
    assert "未接续" in note and "表头" in note
    assert copy_whole(multipage, qapp).text().splitlines() == ["\t".join(row) for row in expected]


@pytest.mark.parametrize("first, second", [
    ((("上海", "张三"),), (("上海", "李四"),)),
    ((("上海", "2000", "2100"), ("深圳", "2500", "3000")),
     (("上海", "2000", "2100"), ("北京", "2400", "2600"))),
])
def test_headerless_same_width_stays_joined(multipage, qapp, tmp_path, first, second):
    multipage._review.document = document(*first)
    multipage._states[1] = continuation_page(document(*second))
    rows = first + second
    save_workbook(multipage, tmp_path, (rows,))
    assert copy_whole(multipage, qapp).text().splitlines() == ["\t".join(row) for row in rows]


@pytest.mark.parametrize("first, second", [
    ((("上海", "华东", "2000", "2100"), ("深圳", "华南", "2500", "3000")),
     (("上海", "2000", "2100"), ("北京", "2400", "2600"))),
    ((("项目", "2024年", "2025年"), ("A", "100", "200")), (("项目", "2025年", "2024年"), ("B", "300", "400"))),
    ((("上海", "华东", "张三"), ("深圳", "华南", "-")), (("上海", "张三"), ("北京", "-"))),
    ((("项目", "金额"), ("A", "100")), (("部门", "负责人"), ("销售部", "李四"))),
    ((("项目", "期初", "期末"), ("A", "100", "200")), (("品名", "金额", "金额"), ("钢材", "10", "20"))),
])
def test_conflicting_pages_remain_separate(multipage, qapp, tmp_path, first, second):
    multipage._review.document = document(*first)
    multipage._states[1] = continuation_page(document(*second))
    _, _, note = save_workbook(multipage, tmp_path, (first, second))
    assert "未接续" in note and "表头" in note and "列线" in note
    assert copy_whole(multipage, qapp).text().splitlines() == ["\t".join(row) for row in first]
    multipage.show_page(1)
    assert copy_whole(multipage, qapp).text().splitlines() == ["\t".join(row) for row in second]


# 5. 新证据冲突时保留人工值，同时确认相邻格确实重识别了。
def test_manual_correction_survives():
    grid = GridSpec((0, 40), (0, 80, 160))
    review = TableReview((Token("旧", 1, Rect(10, 5, 40, 20)),), grid)
    review.edit(0, 0, "校正")
    review.set_grid(GridSpec((0, 40), (0, 75, 160)), final=False)
    review.replace_source((Token("误读", 1, Rect(9, 4, 39, 19)),
                           Token("新", 1, Rect(95, 5, 120, 20))), grid, (1, 1))
    assert review.document.rows == (("校正", "新"),)
    assert review.document.cell(0, 0).status == CORRECTED


def save_workbook(dialog, tmp_path, expected=(FIRST_PAGE,)):
    path = tmp_path / "result.xlsx"
    with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")) as chooser, \
            patch("settings.get_settings") as settings, patch("table.dialog.show_toast") as toast:
        settings.return_value.value.return_value = str(tmp_path)
        dialog._export_file()
    with ZipFile(path) as book:
        assert len(ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")) == len(expected)
        for number, rows in enumerate(expected, 1):
            assert_sheet_text(book, rows, number)
        content = "".join(book.read(p).decode() for p in book.namelist() if p.endswith(".xml"))
    return Path(chooser.call_args.args[2]).name, content, toast.call_args.args[0]


# 6. 现有事后提示必须保留，另锁定保存时与成品的区分。
def test_partial_export_notice(multipage, tmp_path):
    _, _, note = save_workbook(multipage, tmp_path)
    assert "1 页还在分析，未包含" in note


@pytest.mark.xfail(strict=True, raises=KnownGap, reason="未完成导出仅有事后提示，文件与默认名均无标记")
def test_partial_export_identifiable(multipage, tmp_path):
    name, content, _ = save_workbook(multipage, tmp_path)
    if not any(word in name + content for word in ("部分", "未完成", "未包含", "仅已识别", "不完整")):
        raise KnownGap("缺页导出无法与完整文件区分")


# 7. 选区、截图与工作台整表复制走不同路径。CSV 没有 XLSX 的文本类型。
FORMULAS = ("=1+2", "=SUM(A1:A2)")


def test_formula_text(workbench, qapp, tmp_path):
    assert_xlsx_text(tmp_path, *FORMULAS)
    for c, formula in enumerate(FORMULAS):
        workbench._review.edit(1, c, formula)
    workbench._refresh()
    workbench._table.clearSelection()
    workbench._table.selectRow(1)
    workbench._table.copy_selection()
    for capture in (False, True):
        if capture:
            copy_capture_table(document(FORMULAS))
        mime = qapp.clipboard().mimeData()
        assert mime.text().splitlines() == ["\t".join(FORMULAS)]
        for value in FORMULAS:
            assert rf"""<td style="mso-number-format:'\@'">{value}</td>""" in mime.html()


@pytest.mark.parametrize("value", FORMULAS)
@pytest.mark.xfail(strict=True, raises=KnownGap, reason="整表复制未给公式设置 Excel 文本格式")
def test_whole_clipboard_formula(workbench, qapp, value):
    workbench._review.edit(1, 0, value)
    html = copy_whole(workbench, qapp).html()
    if f"<td>{value}</td>" in html:
        raise KnownGap("整表复制仍可能执行公式")
    assert rf"""<td style="mso-number-format:'\@'">{value}</td>""" in html


@pytest.mark.parametrize("value", FORMULAS)
@pytest.mark.xfail(strict=True, raises=KnownGap, reason="CSV 仍裸写公式")
def test_csv_formula(tmp_path, value):
    path = tmp_path / "result.csv"
    export.save(document((value,)), str(path))
    with path.open(encoding="utf-8-sig", newline="") as stream:
        [[cell]] = list(csv.reader(stream))
    if cell == value:
        raise KnownGap("CSV 打开时仍可能执行公式")
    assert cell.endswith(value) and not cell.lstrip().startswith("=")


# 8. 合计本身的文字不算异常记录。
def test_warning_detected(workbench):
    assert set(total_warnings(workbench._review.document.rows)) == {(2, 1)}


def test_warning_exported(workbench, tmp_path):
    assert (2, 1) in total_warnings(workbench._review.document.rows)
    _, content, _ = save_workbook(workbench, tmp_path)
    assert "合计不符：上方明细合计 12.00，当前值 13.00，差额 +1.00" in content
    with ZipFile(tmp_path / "result.xlsx") as book:
        comment = ET.fromstring(book.read("xl/comments1.xml")).find(".//{*}comment[@ref='B3']")
        assert "合计不符" in "".join(comment.itertext())


@pytest.mark.parametrize("label,total,delta", [
    ("本页小计", "300", "+100"), ("页小计", "200", ""),
    ("合计", "300", ""), ("总计", "310", "+10"),
])
def test_joined_scope_and_confirmation(multipage, tmp_path, label, total, delta):
    header = ("项目", "金额")
    first = (header, ("甲", "60"), ("乙", "40"))
    second = (header, ("丙", "200"), (label, total))
    multipage._review.document = document(*first)
    multipage._states[1] = continuation_page(document(*second))
    multipage._states[1].table.joined = False
    multipage.show_page(1)
    multipage._join.click()
    cell = multipage._table.item(2, 1)
    assert multipage._pending.text() == f"待核对 {int(bool(delta))} 处"
    path = tmp_path / "result.xlsx"
    combined = (*first, *second[1:])
    if delta:
        assert cell.data(SEVERITY_ROLE) == Severity.ERROR and f"差额 {delta}" in cell.toolTip()
        multipage._table.setCurrentCell(2, 1)
        multipage._confirm()
        assert "已确认" in cell.toolTip() and not cell.data(SEVERITY_ROLE)
    else:
        assert not cell.data(SEVERITY_ROLE) and not cell.toolTip()
    _, _, note = save_workbook(multipage, tmp_path, (combined,))
    assert "待核对" not in note
    with ZipFile(path) as book:
        if delta:
            comments = ET.fromstring(book.read("xl/comments1.xml"))
            item, = comments.findall(".//{*}comment[@ref='B5']")
            assert "".join(item.itertext()) == cell.toolTip()
        else:
            assert "xl/comments1.xml" not in book.namelist()
    multipage._join.click()
    if label == "合计":
        assert "差额 +100" in cell.toolTip()
