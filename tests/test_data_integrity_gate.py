"""八条永久数据红线，所有场景必须通过。"""

import csv
from decimal import Decimal
import re
import sys
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage
from xlsxwriter.utility import xl_rowcol_to_cell

from table import TableDialog, copy_capture_table, export
from table.amounts import total_warnings
from table.analysis import TableResult
from table.session import PageState as _PageState, TableState as _TableState
from table.export_plan import ExportPlan
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import CORRECTED, GridSpec, Rect, TableCell, TableDocument, Token
from table.pages import ImagePage
from table.review import TableReview
from table.validation import Severity
from table.workbench import SEVERITY_ROLE

FIRST_PAGE = (("项目", "金额"), ("甲", "12.00"), ("合计", "13.00"))


def document(*rows):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)))
    return TableDocument(grid, tuple(tuple(TableCell(v) for v in row) for row in rows))


def assert_sheet(book, rows, number=1):
    # 共享字符串表可能仍留有已丢失的内容，必须按工作表的实际单元格引用回读。
    sheet = ET.fromstring(book.read(f"xl/worksheets/sheet{number}.xml"))
    assert sheet.find(".//{*}f") is None
    cells = sheet.findall("{*}sheetData/{*}row/{*}c")
    expected = {xl_rowcol_to_cell(r, c): value
                for r, row in enumerate(rows) for c, value in enumerate(row)}
    assert len(cells) == len(expected)
    strings = ET.fromstring(book.read("xl/sharedStrings.xml")) if "xl/sharedStrings.xml" in book.namelist() else ()
    actual = {}
    for cell in cells:
        if cell.get("t", "n") == "n":
            actual[cell.get("r")] = Decimal(cell.findtext("{*}v"))
            continue
        assert cell.get("t") == "s"
        index = int(cell.findtext("{*}v"))
        assert 0 <= index < len(strings)
        actual[cell.get("r")] = strings[index].findtext("{*}t")
    assert actual == expected


def assert_xlsx(tmp_path, *values, expected=None):
    path = tmp_path / "table.xlsx"
    export.save(document(values), str(path))
    with ZipFile(path) as book:
        assert_sheet(book, (expected or values,))


def _workbench(qapp, page_count):
    # 只调用复制、导出入口，不显示窗口，避免离屏 Qt 回收共享屏幕对象。
    image = QImage(200, 120, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog([ImagePage(image) for _ in range(page_count)], initial_mode="table")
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
    assert_xlsx(tmp_path, value)


# 3. 原文和清洗后的数值分别验证。
@pytest.mark.parametrize("raw", ["-1,234.56", "(1,234.56)"])
def test_negative(tmp_path, raw):
    result = export.selection_document(document((raw,)), {(0, 0)}, clean=True)
    assert export.to_tsv(result) == "-1234.56\r\n"
    assert_xlsx(tmp_path, raw, result.cell(0, 0).text, expected=(Decimal("-1234.56"),) * 2)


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


def assert_sample_sheet(book, rows, number):
    # 这些续表样本中的 2000 和 2100 也可能是年份，其他短整数和两位小数是金额。
    def expected(value):
        if value not in {"2000", "2100"} and re.fullmatch(r"[1-9][0-9]{0,3}(?:[.]00)?", value):
            return Decimal(value)
        return value

    values = tuple(tuple(map(expected, row)) for row in rows)
    assert_sheet(book, values, number)


def save_workbook(dialog, tmp_path, expected=(FIRST_PAGE,)):
    path = tmp_path / "result.xlsx"
    with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")) as chooser, \
            patch("settings.get_settings") as settings, patch("table.dialog.show_toast") as toast:
        settings.return_value.value.return_value = str(tmp_path)
        dialog._export_file()
    with ZipFile(path) as book:
        assert len(ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")) == len(expected)
        for number, rows in enumerate(expected, 1):
            assert_sample_sheet(book, rows, number)
        content = "".join(book.read(p).decode() for p in book.namelist() if p.endswith(".xml"))
    return Path(chooser.call_args.args[2]).name, content, toast.call_args.args[0]


# 6. 必须先选范围，默认文件名和事后提示都能识别部分导出。
def test_partial_export_notice(multipage, tmp_path):
    with patch.object(multipage, "_choose_export", return_value="partial") as choose:
        _, _, note = save_workbook(multipage, tmp_path)
    assert choose.call_args.args[0].count == "1/2"
    assert "1 页还在分析，未包含" in note


def test_partial_export_identifiable(multipage, tmp_path):
    with patch.object(multipage, "_choose_export", return_value="partial"):
        name, _, _ = save_workbook(multipage, tmp_path)
    assert "部分" in name and "1页，共2页" in name


def test_range_frozen_across_late_results(multipage, tmp_path):
    def choose(plan, can_export):
        assert plan.count == "1/2" and can_export
        multipage._states[1] = continuation_page(document(("乙", "24.00")))
        return "partial"

    with patch.object(multipage, "_choose_export", side_effect=choose):
        name, _, note = save_workbook(multipage, tmp_path)
        assert "部分" in name and "1 页还在分析" in note


def test_failure_while_choosing_path_blocks_write(multipage, tmp_path):
    path = tmp_path / "result.xlsx"

    def choose_path(*args):
        multipage.show_error("识别失败", 1)
        return str(path), ""

    with patch.object(multipage, "_choose_export", return_value="partial"), \
            patch("table.dialog.QFileDialog.getSaveFileName", side_effect=choose_path), \
            patch("table.dialog.ask_confirmation", return_value=False) as confirm, \
            patch("table.dialog.show_toast"), patch("settings.get_settings") as settings:
        settings.return_value.value.return_value = str(tmp_path)
        multipage._export_file()
    assert "第 2 页识别失败" in confirm.call_args.args[2]
    assert not path.exists()


def test_plan_excludes_incomplete_tables_and_lists_failures():
    ready = continuation_page(document(("甲", "12.00")))
    pending = _PageState(tokens=(), tables=[ready.table, _TableState()])
    states = [ready, pending, _PageState(error="失败"), _PageState(tokens=()), _PageState()]
    plan = ExportPlan.evaluate(states)
    assert plan.completed == (0, 3) and plan.table_pages == (0,)
    assert plan.waiting == (1, 4) and plan.waiting_tables == 1 and plan.failed == (2,)
    states[4].error = "失败"
    strategy, partial = plan.resolve("partial", ExportPlan.evaluate(states))
    assert strategy == "confirm" and partial.waiting == (1,)
    assert "第 3、5 页识别失败" in partial.failure_warning
    states[0].error = "重算失败"
    _, partial = plan.resolve("partial", ExportPlan.evaluate(states))
    assert partial.completed == (3,) and not partial.table_pages


def test_wait_before_first_result(qapp):
    image = QImage(200, 120, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog([ImagePage(image), ImagePage(image)], initial_mode="table")
    with patch.object(dialog, "_choose_export", return_value="wait") as choose, \
            patch("table.dialog.show_toast"), patch("table.dialog.show_message") as message, \
            patch("table.dialog.QFileDialog.getSaveFileName") as save:
        dialog._export.click()
        plan, can_export = choose.call_args.args
        assert plan.count == "0/2" and not can_export
        dialog.show_error("失败", 0)
        assert dialog._pending_export
        dialog.show_error("失败", 1)
        assert "第 1、2 页识别失败" in message.call_args.args[2]
        assert not dialog._pending_export
        save.assert_not_called()
    dialog.close()


def test_wait_then_export_once(multipage, tmp_path):
    path = tmp_path / "all.xlsx"
    with patch.object(multipage, "_choose_export", return_value="wait") as choose, \
            patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")) as save, \
            patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
        settings.return_value.value.return_value = str(tmp_path)
        multipage._export_file()
        save.assert_not_called()
        result = TableResult(None, multipage._state.tokens, multipage._current.suggestion)
        multipage.apply_analysis(result.tokens, [result], page=1)
        choose.assert_called_once()
        save.assert_called_once()
        assert not multipage._pending_export and "部分" not in save.call_args.args[2]
    with ZipFile(path) as book:
        assert_sample_sheet(book, FIRST_PAGE, 2)


def test_failure_confirmed_before_save(multipage, tmp_path):
    with patch.object(multipage, "_choose_export", return_value="wait"), \
            patch("table.dialog.show_toast"), patch("table.dialog.ask_confirmation", return_value=False) as confirm, \
            patch("table.dialog.QFileDialog.getSaveFileName") as save:
        multipage._export_file()
        multipage.show_error("失败", 1)
        assert "第 2 页识别失败" in confirm.call_args.args[2]
        save.assert_not_called()
        assert not multipage._pending_export
    with patch("table.dialog.ask_confirmation", return_value=True) as confirm:
        name, _, note = save_workbook(multipage, tmp_path)
        confirm.assert_called_once()
        assert "部分" in name and "1 页识别失败" in note


@pytest.mark.parametrize("choice", ["wait", "partial", "already_waiting"])
def test_reanalysis_failed_during_choice(multipage, tmp_path, choice):
    original = multipage._current
    original.review.edit(1, 0, "旧表人工改字")
    multipage._states[1] = continuation_page(document(("乙", "24.00")))
    bounds = QRect(0, 0, 190, 120)
    multipage._resize_table_bounds(bounds)
    multipage.show_page(1)

    def fail_during_choice(plan, can_export):
        assert plan.waiting == (0,) and can_export
        if choice == "already_waiting":
            return "wait"
        multipage.show_error("重算失败", 0)
        return choice

    with patch.object(multipage, "_choose_export", side_effect=fail_during_choice), \
            patch("table.dialog.ask_confirmation", return_value=False) as confirm, \
            patch("table.dialog.QFileDialog.getSaveFileName", return_value=("", "")) as save:
        multipage._export_file()
        if choice == "already_waiting":
            assert multipage._pending_export
            multipage.show_error("重算失败", 0)
        confirm.assert_called_once()
        assert "第 1 页识别失败" in confirm.call_args.args[2]
        save.assert_not_called()
    with patch("table.dialog.ask_confirmation", return_value=True):
        name, content, _ = save_workbook(multipage, tmp_path, ((("乙", "24.00"),),))
        assert "部分" in name and "旧表人工改字" not in content
    multipage.show_page(0)
    assert multipage._current is original and original.review.document.rows[1][0] == "旧表人工改字"
    multipage._resize_table_bounds(bounds)
    assert ExportPlan.evaluate(multipage._states).waiting == (0,)
    tokens = multipage._state.tokens
    multipage.apply_analysis(tokens, [TableResult(bounds, tokens, original.suggestion)])
    assert ExportPlan.evaluate(multipage._states).completed == (0, 1)


# 7. HTML 和 XLSX 用文本类型，纯文本粘贴及 CSV 用单引号保护。
FORMULAS = ("=1+2", "=SUM(A1:A2)", "+1+2", "@SUM(1)", "-1+2", "  =1+2",
            "+USD1", "-CNY2", "-A1", "+usd123")


@pytest.mark.parametrize("values", [FORMULAS[i:i + 2] for i in range(0, len(FORMULAS), 2)])
def test_formula_text(workbench, qapp, tmp_path, values):
    assert_xlsx(tmp_path, *values)
    for c, formula in enumerate(values):
        workbench._review.edit(1, c, formula)
    workbench._refresh()
    workbench._table.clearSelection()
    workbench._table.selectRow(1)
    workbench._table.copy_selection()
    for capture in (False, True):
        if capture:
            copy_capture_table(document(values))
        mime = qapp.clipboard().mimeData()
        assert mime.text().splitlines() == ["\t".join("'" + value for value in values)]
        for value in values:
            assert rf"""<td style="mso-number-format:'\@'">{value}</td>""" in mime.html()


@pytest.mark.parametrize("value", FORMULAS)
def test_whole_clipboard_formula(workbench, qapp, value):
    workbench._review.edit(1, 0, value)
    mime = copy_whole(workbench, qapp)
    assert mime.text().splitlines()[1].split("\t")[0] == "'" + value
    assert rf"""<td style="mso-number-format:'\@'">{value}</td>""" in mime.html()
    workbench._refresh()
    workbench._table.clearSelection()
    workbench._table.setCurrentCell(1, 0)
    workbench._table.copy_selection()
    assert qapp.clipboard().text() == "'" + value


def test_single_cell_does_not_split_out_formula(workbench, qapp):
    workbench._review.edit(1, 0, "项目\t=1+2")
    workbench._refresh()
    workbench._table.clearSelection()
    workbench._table.setCurrentCell(1, 0)
    workbench._table.copy_selection()
    assert qapp.clipboard().text() == '"项目\t=1+2"'


@pytest.mark.parametrize("value", FORMULAS + ("\t=SUM(1)", "\r\n+1+2", "\ufeff =1+2"))
def test_csv_formula(tmp_path, value):
    path = tmp_path / "result.csv"
    export.save(document((value,)), str(path))
    with path.open(encoding="utf-8-sig", newline="") as stream:
        [[cell]] = list(csv.reader(stream))
    assert cell == "'" + value


@pytest.mark.parametrize("value, expected", [
    ("-1,234.56", Decimal("-1234.56")), ("-500.00", -500), ("-¥1,234.56", Decimal("-1234.56")),
    ("(1,234.56)", Decimal("-1234.56")), ("001234", "001234"),
    ("1234567890123456789", "1234567890123456789"), ("+500.00", 500), ("-¥100", -100),
    ("-CNY 200", -200), ("+USD 1", 1), ("-1\u202f234.56", Decimal("-1234.56")),
    ("1,234", "1,234"), ("1.234", "1.234"),
])
def test_copy_and_csv_keep_values(workbench, qapp, tmp_path, value, expected):
    workbench._review.edit(1, 0, value)
    assert copy_whole(workbench, qapp).text().splitlines()[1].split("\t")[0] == value
    workbench._refresh()
    workbench._table.clearSelection()
    workbench._table.setCurrentCell(1, 0)
    workbench._table.copy_selection()
    assert qapp.clipboard().text() == value
    path = tmp_path / "result.csv"
    export.save(document((value,)), str(path))
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [[value]]
    assert_xlsx(tmp_path, value, expected=(expected,))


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


@pytest.mark.parametrize("raw", ["12,345.67①", "123²", "123₄", "123⑳", "123½", "123¼"])
def test_pdf_numeric_footnotes_stay_text_in_excel(tmp_path, raw):
    from PySide6.QtCore import QRectF

    from table.pdf_text import _lines

    glyphs = [(ch, QRectF(i * 7, 0, 6, 11), i) for i, ch in enumerate(raw)]
    result, = _lines(glyphs, raw)
    assert_xlsx(tmp_path, result.text, expected=(raw,))
    assert result.text == raw
    assert "".join(ch for ch, _, _ in result.chars) == raw


@pytest.mark.skipif(sys.platform != "darwin", reason="复现 macOS PingFang SC 的 PDF 字形取整")
@pytest.mark.parametrize("width, last, expected", [
    (400, "００１２３４５６", "00123456"),
    (560, "１２３４５６７８９０１２３４５６７８", "123456789012345678"),
])
def test_pdf_fullwidth_rounding_to_xlsx(qapp, tmp_path, width, last, expected):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont, QPainter, QPdfWriter

    from table.analysis import analyze
    from table.pages import collect_pages
    from table.pdf_text import read_pdf_text
    from table.review import build_document

    path = str(tmp_path / "fullwidth.pdf")
    writer = QPdfWriter(path)
    writer.setResolution(200)
    font = QFont("PingFang SC")
    font.setPixelSize(28)
    with QPainter(writer) as painter:
        painter.setFont(font)
        for r, value in enumerate(("１２３", "１２３．４５", last)):
            for c, text in enumerate((str(800 + r), value)):
                # 18 位全角长号需加宽右栏，避免绘制时截掉首尾。
                cell = QRect(100 + c * 400, 100 + r * 70, width if c else 400, 70)
                painter.drawRect(cell)
                painter.drawText(cell, Qt.AlignCenter, text)
    del writer
    (page,), _ = collect_pages([path], qapp)
    image = page.render()
    results = read_pdf_text(*page.pdf_source(), image)
    page.source.close()
    assert results and all(item.pdf_text for item in results)
    _, (table,) = analyze(image, results)
    doc = build_document(table.tokens, table.suggestion.selected.grid)
    output = tmp_path / "fullwidth.xlsx"
    export.save(doc, str(output))
    with ZipFile(output) as book:
        assert_sheet(book, ((Decimal("800"), Decimal("123")), (Decimal("801"), Decimal("123.45")),
                            (Decimal("802"), expected)))
    assert doc.rows == (("800", "123"), ("801", "123.45"), ("802", expected))
