"""表格复制、实际工作簿与可选的溯源批注只使用合成数据。"""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from pin.cells import CellSelection
from table import copy_capture_table, export
from table.dialog import AUDIT_FILTER
from table.excel import column_types, excel_cell
from table.model import GridSpec, TableCell, TableDocument
from table.review import TableReview
from tools.check_table_clipboard import merged_dialog


def document(*rows):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)))
    return TableDocument(grid, tuple(tuple(TableCell(v, v) for v in row) for row in rows))


def values(doc):
    types = column_types(doc)
    return [[excel_cell(cell, types[c])[0] for c, cell in enumerate(row)] for row in doc.cells]


@pytest.mark.parametrize("name", [
    "科目代码", "会计科目", "科目编码", "日期", "会计期间", "年份", "凭证号", "单据号", "发票号码", "银行账号",
    "税号", "身份证号", "手机号", "编号", "Account No.", "Invoice ID",
])
def test_text_columns(name):
    doc = document((name,), ("1001",), ("100201",), ("20261217",), ("2025",))
    assert values(doc) == list(map(list, doc.rows))
    selection = export.selection_document(doc, {(1, 0)})
    assert r"""<td style="mso-number-format:'\@'">1001</td>""" in export.to_html(selection, excel_clipboard=True)


@pytest.mark.parametrize("name", [
    "借方", "贷方", "本期发生额", "余额", "数量", "单价", "税额", "小计", "合计", "比例", "金额", "Amount",
])
def test_numeric_columns(name):
    protected = ("00123", "1234567890123456", "12345678901234.56", "X-12", "1-2-3", "2/3", "2026/12/17",
                 "1,234", "1.234", "1,23", "1.234,56", "12,34,567", "=5+1", "+USD1", "-CNY2")
    doc = document(*[(text,) for text in (name, "2025", "123456789012345", "(1,234.56)", "-8", "12.50%", *protected)])
    assert [row[0] for row in values(doc)] == [
        name, 2025, 123456789012345, Decimal("-1234.56"), -8, Decimal("0.125"), *protected]


def test_infer_from_other_rows():
    doc = document(("字段", "字段", "字段", "字段", "字段"), ("1001", "A-12", "00123", "20261217", "3"),
                   ("", "", "", "", ""), ("100201", "123", "456", "2025", "27"))
    assert values(doc)[1] == ["1001", "A-12", "00123", "20261217", 3]
    assert values(doc)[3] == ["100201", "123", "456", "2025", 27]
    assert values(document(("(25%)", "（5.0％）"))) == [[Decimal("-0.25"), Decimal("-0.05")]]


def test_copy_paths(qapp):
    rows = (("科目代码", "金额", "数量", "备注"), ("1001", "(1,234.50)", "00123", "=1+1"),
            ("100201", "12%", "123456789012345678", "+USD1"))
    dialog = merged_dialog(qapp, rows, ())
    try:
        doc = dialog._review.document
        with patch("table.dialog.show_toast"):
            dialog._copy()
        clipboard = qapp.clipboard()
        whole = clipboard.mimeData().html(), clipboard.text()
        copy_capture_table(doc)
        assert (clipboard.mimeData().html(), clipboard.text()) == whole
        dialog._table.selectAll()
        QTest.keySequence(dialog._table, QKeySequence(QKeySequence.Copy))
        assert (clipboard.mimeData().html(), clipboard.text()) == whole
        pin = CellSelection(SimpleNamespace(document=doc))
        pin.selected = {(r, c) for r in (1, 2) for c in range(4)}
        pin.copy()
        html = clipboard.mimeData().html()
        assert html.split("</tr>")[0].endswith(whole[0].split("</tr>")[1])
        assert clipboard.text().splitlines() == ["1001\t(1,234.50)\t00123\t'=1+1",
                                                  "100201\t12%\t123456789012345678\t'+USD1"]
        for text in ("1001", "100201", "00123", "123456789012345678", "=1+1", "+USD1"):
            assert rf"""<td style="mso-number-format:'\@'">{text}</td>""" in html
        assert 'x:num="-1234.50"' in html and 'x:num="0.12"' in html
    finally:
        qapp.clipboard().clear()
        dialog.close()


def choose(widget, point, label):
    with patch.object(QMenu, "popup"):
        widget.customContextMenuRequested.emit(point)
    menu = widget.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1]
    submenu = next(action.menu() for action in menu.actions() if action.menu())
    next(action for action in submenu.actions() if action.text() == label).trigger()


def test_override_menu_history_and_copy(qapp, tmp_path):
    dialog = merged_dialog(qapp, (("科目代码", "金额"), ("1001", "200"), ("100201", "300")), ())
    table, review = dialog._table, dialog._review
    try:
        original = review.document
        table.selectColumn(0)
        header = table.horizontalHeader()
        choose(header, QPoint(5, 5), "强制按数值")
        assert values(review.document)[1:] == [[1001, 200], [100201, 300]]
        table.clearSelection()
        table.setCurrentCell(1, 1)
        point = table.visualItemRect(table.item(1, 1)).center()
        choose(table, point, "强制按文本")
        assert values(review.document)[1:] == [[1001, "200"], [100201, 300]]
        assert review.document.rows == original.rows and not review.document.pending_count
        table.copy_selection()
        assert r"""<td style="mso-number-format:'\@'">200</td>""" in qapp.clipboard().mimeData().html()
        path = tmp_path / "types.xlsx"
        export.save(review.document, str(path))
        with ZipFile(path) as book:
            sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
            assert sheet.find(".//{*}c[@r='A2']/{*}v").text == "1001"
            assert sheet.find(".//{*}c[@r='B2']").get("t") == "s"
        choose(table, point, "自动")
        assert values(review.document)[1] == [1001, 200]
        for _ in range(3):
            QTest.keySequence(table, QKeySequence(QKeySequence.Undo))
        assert review.document == original
        QTest.keySequence(table, QKeySequence("Ctrl+Y"))
        assert values(review.document)[2] == [100201, 300]
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_audit_switch_and_warning(tmp_path):
    first = document(("项目", "金额"), ("甲", "100"))
    page = document(("项目", "金额"), ("乙", "200"), ("合计", "310"))
    review = TableReview((), page.grid)
    review.document = page
    review.edit(2, 1, "320")
    combined = export.stack([first, review.document], True)
    path = tmp_path / "audit.xlsx"
    for enabled in (False, True):
        export.save(combined, str(path), audit=enabled)
        with ZipFile(path) as book:
            comments = ET.fromstring(book.read("xl/comments1.xml"))
            notes = {cell.get("ref"): "".join(cell.itertext()) for cell in comments.findall(".//{*}comment")}
            assert "合计不符" in notes["B4"]
            if enabled:
                assert notes["A2"] == "来源：第 1 页" and notes["A3"] == "来源：第 2 页"
                assert notes["B4"].endswith("\n来源：第 2 页｜识别原值：310 → 修改为：320")
            else:
                assert list(notes) == ["B4"] and "来源" not in notes["B4"] and "识别原值" not in notes["B4"]


def test_openpyxl_roundtrip(tmp_path):
    # 只在装有独立读表工具的验证环境中交叉回读，应用与 CI 不增加依赖。
    openpyxl = pytest.importorskip("openpyxl")
    doc = document(("科目代码", "金额", "比例", "单价", "编号", "数量"),
                   ("100201", "(1,234.50)", "12.50%", "¥20.60", "00123", "1,234"),
                   ("1001", "-2.00", "5%", "1,234,567", "=1+1", "7"))
    review = TableReview((), doc.grid)
    review.document = doc
    review.edit(2, 1, "-8.00")
    path = tmp_path / "read.xlsx"
    export.save(review.document, str(path), audit=True)
    sheet = openpyxl.load_workbook(path).active
    for ref, expected, pattern in (
        ("A2", "100201", "@"), ("B2", -1234.5, "#,##0.00"), ("C2", 0.125, "0.00%"),
        ("D2", 20.6, '"¥"0.00'), ("E2", "00123", "@"), ("F2", "1,234", "@"),
        ("B3", -8, "0.00"), ("C3", 0.05, "0%"), ("D3", 1234567, "#,##0"),
        ("E3", "=1+1", "@"), ("F3", 7, "0"),
    ):
        cell = sheet[ref]
        assert cell.value == expected and cell.number_format == pattern
        assert cell.data_type == ("s" if isinstance(expected, str) else "n")
        assert isinstance(cell.value, str if pattern == "@" else (float, int))
    assert sheet["B3"].comment.text == "来源：第 1 页｜识别原值：-2.00 → 修改为：-8.00"
    assert sheet["B2"].comment.text == "来源：第 1 页"
    export.save(export.stack([doc, review.document], True), str(path), audit=True)
    sheet = openpyxl.load_workbook(path).active
    assert sheet["B5"].comment.text == "来源：第 2 页｜识别原值：-2.00 → 修改为：-8.00"


def test_save_filter_and_separate_pages(qapp, tmp_path):
    from PySide6.QtGui import QImage
    from table.dialog import TableDialog
    from table.pages import ImagePage
    from tools.check_table_workbench import sample

    image = QImage(440, 260, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog([ImagePage(image), ImagePage(image)], initial_mode="table")
    result = sample((("科目代码", "数量", "金额"), ("1001", "12O", "100"), ("合计", "1", "110")))
    for page in range(2):
        dialog.apply_analysis(result.tokens, (result,), page=page)
    dialog._states[1].table.review.edit(2, 2, "120")
    path = tmp_path / "result.xlsx"
    try:
        for selected in ("Excel 工作簿 (*.xlsx)", AUDIT_FILTER):
            with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), selected)) as chooser, \
                    patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
                settings.return_value.value.return_value = str(tmp_path)
                dialog._export_file()
            assert chooser.call_args.args[3].split(";;")[:2] == ["Excel 工作簿 (*.xlsx)", AUDIT_FILTER]
            with ZipFile(path) as book:
                comments = ET.fromstring(book.read("xl/comments2.xml"))
                note = "".join(comments.find(".//{*}comment[@ref='C3']").itertext())
                assert "合计不符" in note
                warning = "".join(comments.find(".//{*}comment[@ref='B2']").itertext())
                assert "识别把握较低" in warning
                assert ("来源：第 2 页" in warning) == (selected == AUDIT_FILTER)
                assert ("来源：第 2 页｜识别原值：110 → 修改为：120" in note) == (selected == AUDIT_FILTER)
    finally:
        dialog.close()


def test_forced_numbers_preserve_uncertain_cells(qapp):
    rows = (("编号",), ("1001",), ("00123",), ("1234567890123456",), ("1,234",), ("=1+1",))
    dialog = merged_dialog(qapp, rows, ())
    table = dialog._table
    try:
        table.selectAll()
        with patch("table.dialog.show_toast") as toast:
            choose(table, table.visualItemRect(table.item(1, 0)).center(), "强制按数值")
            toast.assert_called_once_with("4 格无法安全转为数值，已保留原文")
        assert values(dialog._review.document) == [["编号"], [1001], *map(list, rows[2:])]
        table.copy_selection()
        mime = qapp.clipboard().mimeData()
        assert mime.text().splitlines()[-1] == "'=1+1"
        assert "<td>1001</td>" in mime.html()
        for (text,) in rows[2:]:
            assert rf"""<td style="mso-number-format:'\@'">{text}</td>""" in mime.html()
    finally:
        qapp.clipboard().clear()
        dialog.close()
