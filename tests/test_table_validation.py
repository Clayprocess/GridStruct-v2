"""用真实识别格和 XLSX 单元格验证复核状态、底色和批注。"""

from xml.etree import ElementTree as ET
from zipfile import ZipFile
from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest

from styles import tokens as T
from table import export
from table.model import CellMerge, GridSpec, Rect, Token
from table.review import TableReview
from table.validation import Kind, Severity, Status
from table.workbench import SEVERITY_ROLE
from tools.check_table_clipboard import merged_dialog

ROWS = (("甲", "100"), ("乙", "200"), ("合计", "310"))


def review_for(rows=ROWS, low=()):
    grid = GridSpec(tuple(range(0, 40 * len(rows) + 1, 40)), tuple(range(0, 100 * len(rows[0]) + 1, 100)))
    tokens = [Token(value, .5 if (r, c) in low else 1,
                    Rect(c * 100 + 5, r * 40 + 5, c * 100 + 65, r * 40 + 25))
              for r, row in enumerate(rows) for c, value in enumerate(row) if value]
    return TableReview(tokens, grid)


def exported(document, path, ref, color):
    export.save(document, str(path))
    with ZipFile(path) as book:
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
        cell = sheet.find(f".//{{*}}c[@r='{ref}']")
        assert cell.get("t", "n") == "n" and cell.find("{*}f") is None
        value = cell.findtext("{*}v")
        styles = ET.fromstring(book.read("xl/styles.xml"))
        style = styles.find("{*}cellXfs")[int(cell.get("s"))]
        fill = styles.find("{*}fills")[int(style.get("fillId"))]
        assert fill.find(".//{*}fgColor").get("rgb") == "FF" + T.LIGHT[color][1:].upper()
        comments = ET.fromstring(book.read("xl/comments1.xml"))
        comment, = comments.findall(f".//{{*}}comment[@ref='{ref}']")
        return value, "".join(comment.itertext())


def test_long_identifier_outliers_keep_text_and_follow_review_changes():
    rows = (("标签", "序列"), ("甲", "001122334455"), ("乙", "001122334456"),
            ("丙", "001122334457"), ("丁", "0011甲2233445"), ("戊", "00112233"),
            ("己", "0011223344589"), ("庚", "0011!2233445"))
    review = review_for(rows)
    assert review.document.rows == rows
    assert review.findings == review.document.findings
    assert review.pending_cells() == [(4, 1), (5, 1), (7, 1)]
    assert all(item.kind == Kind.COLUMN_PATTERN and item.severity == Severity.WARNING
               for items in review.findings.values() for item in items)
    assert review.confirm(4, 1) and not review.confirm(4, 1)
    assert review.document.rows == rows
    assert review.findings[4, 1][0].status == Status.CONFIRMED
    review.edit(5, 1, "001122334459")
    assert review.pending_cells() == [(7, 1)]
    review.edit_many([(r, 1, "不适用") for r in (1, 2, 3)], manual=True)
    assert not review.pending_cells()
    review.undo()
    assert review.pending_cells() == [(7, 1)]
    assert review.findings == review.document.findings


@pytest.mark.parametrize("label,short", [
    ("金额", "-7"), ("数量", "7"), ("Price", "7"), ("X", "-7"), ("X", "7.25"), ("X", "(7)"),
])
def test_numeric_columns_are_not_long_identifier_outliers(label, short):
    rows = (("项目", label),) + (("甲", "1234567890"),) * 51 + (("乙", short),) * 49
    review = review_for(rows)
    assert review.pending_cells() == []
    assert not review.document.findings
    assert review.document.rows == rows


@pytest.mark.parametrize("header", [(), (("编号",),)])
def test_decimal_noise_does_not_silence_other_identifier_outliers(header):
    rows = header + tuple((str(123456789010 + i),) for i in range(6))
    rows += (("12345678",), ("123甲45678901",), ("123456.789012",))
    review = review_for(rows)
    assert review.pending_cells() == [(r, 0) for r in range(len(rows) - 3, len(rows))]
    assert review.findings == review.document.findings
    assert review.document.rows == rows


def test_repeated_decimals_suggest_amounts_only_without_identifier_header():
    rows = (("123456789012",),) * 6 + (("123456.789012",), ("123456.789013",))
    assert not review_for(rows).pending_cells()
    assert review_for((("编号",),) + rows).pending_cells() == [(7, 0), (8, 0)]


def test_numeric_header_edit_updates_identifier_review_scope():
    rows = (("项目", "编号"),) + (("甲", "1234567890"),) * 4 + (("乙", "3"),)
    review = review_for(rows)
    assert review.pending_cells() == [(5, 1)]
    review.edit(0, 1, "金额")
    assert not review.pending_cells() and not review.document.findings
    review.undo()
    assert review.pending_cells() == [(5, 1)]


def test_long_identifier_inference_requires_a_dominant_pattern():
    for values in (("0000000000", "0000000000", "123甲"),
                   ("0000000000", "0000000000000", "0000000000000000", "123甲"),
                   ("123", "456", "789", "12甲")):
        assert not review_for(tuple((value,) for value in values)).findings


def test_confirm_original_total(tmp_path):
    review = review_for()
    original = review.document
    item, = original.findings[2, 1]
    assert item.kind == Kind.TOTAL_MISMATCH and item.severity == Severity.ERROR
    assert item.location == (2, 1) and item.pending
    assert review.pending_cells() == [(2, 1)] and original.pending_count == 1
    message = "合计不符：上方明细合计 300，当前值 310，差额 +10"
    path = tmp_path / "result.xlsx"
    assert exported(original, path, "B3", "table_error") == ("310", message)
    assert review.confirm(2, 1) and not review.confirm(2, 1)
    confirmed = review.document
    assert confirmed.rows == ROWS and confirmed.cell(2, 1).original_text == "310"
    assert confirmed.pending_count == 0 and not review.pending_cells()
    assert confirmed.findings[2, 1][0].status == Status.CONFIRMED
    assert exported(confirmed, path, "B3", "table_error") == ("310", "已确认原凭证" + message)
    review.undo()
    assert review.document == original
    review.redo()
    assert review.document == confirmed
    # 合计未动、明细之和也未动，但参与验算的两笔金额已变。
    review.edit_many([(0, 1, "110"), (1, 1, "190")], manual=True)
    assert review.pending_cells() == [(2, 1)]
    review.edit(2, 1, "300")
    assert not review.document.findings
    export.save(review.document, str(path))
    with ZipFile(path) as book:
        assert "xl/comments1.xml" not in book.namelist()


@pytest.mark.parametrize("amounts", [("", "100", "200"), ("100", "", "200"), ("100", "200", ""),
                                     ("100", "  ", "210"), ("", "", "")])
def test_missing_amount_is_not_a_mismatch(tmp_path, amounts):
    rows = tuple(zip("甲乙丙", amounts)) + (("合计", "310"),)
    review = review_for(rows)
    item, = review.document.findings[3, 1]
    assert item.kind == Kind.INCOMPLETE and item.severity == Severity.WARNING
    assert review.pending_cells() == [(3, 1)]
    value, note = exported(review.document, tmp_path / "incomplete.xlsx", "B4", "table_pending")
    assert value == "310" and "无法完整验算" in note and "合计不符" not in note and "差额" not in note
    assert review.confirm(3, 1) and review.document.rows == tuple((a, b.strip()) for a, b in rows)
    assert not review.pending_cells()


def test_confirmation_survives_regrid_only_for_same_amounts():
    review = review_for()
    review.confirm(2, 1)
    grid = GridSpec((0, 40, 80, 120), (0, 95, 200))
    review.set_grid(grid, final=False)
    assert not review.pending_cells()
    review.replace_source(review._tokens, grid, (1, 1))
    assert review.document.findings[2, 1][0].status == Status.CONFIRMED
    changed = (Token("120", 1, Rect(105, 5, 165, 25)),)
    review.replace_source(tuple(t for t in review._tokens if t.text != "100") + changed, grid, (1, 1))
    assert review.pending_cells() == [(2, 1)]
    review.undo()
    assert not review.pending_cells()


def test_overlap_and_correction(tmp_path):
    review = review_for(low={(2, 1)})
    assert review.document.pending_count == 1
    assert {f.kind for f in review.document.findings[2, 1]} == {Kind.LOW_CONFIDENCE, Kind.TOTAL_MISMATCH}
    path = tmp_path / "overlap.xlsx"
    _, note = exported(review.document, path, "B3", "table_error")
    assert "合计不符" in note and "识别把握较低" in note and "置信度" not in note
    review.confirm(2, 1)
    assert not review.pending_cells()
    _, note = exported(review.document, path, "B3", "table_error")
    assert "已确认原凭证合计不符" in note and "识别" not in note
    review.edit(2, 1, "309")
    mismatch, ocr = review.document.findings[2, 1]
    assert mismatch.pending and ocr.status == Status.CORRECTED
    assert review.pending_cells() == [(2, 1)]


def test_workbench_navigation(qapp):
    dialog = merged_dialog(qapp, (("甲", "100", "10"), ("乙", "200", ""), ("合计", "310", "12")), ())
    table = dialog._table
    try:
        assert dialog._pending.text() == "待核对 2 处"
        assert table.item(2, 1).data(SEVERITY_ROLE) == Severity.ERROR
        assert table.item(2, 2).data(SEVERITY_ROLE) == Severity.WARNING
        QTest.keyClick(table, Qt.Key_F8)
        assert table.currentItem() is table.item(2, 1)
        table.editItem(table.currentItem())
        qapp.processEvents()
        editor = dialog.cell_editor()
        editor.setPlainText("311")
        QTest.keyClick(editor, Qt.Key_Return, Qt.ControlModifier)
        assert dialog._review.document.pending_count == 2
        assert table.currentItem() is table.item(2, 2)
        QTest.keyClick(table, Qt.Key_F8)
        assert table.currentItem() is table.item(2, 1)
        QTest.keyClick(table, Qt.Key_Return, Qt.ControlModifier)
        assert table.item(2, 1).text() == "311" and "已确认" in table.item(2, 1).toolTip()
        assert not table.item(2, 1).data(SEVERITY_ROLE)
        assert table.currentItem() is table.item(2, 2)
        assert table.selectedItems() == [table.item(2, 2)]
        dialog._confirm_button.click()
        assert dialog._pending.isHidden() and dialog._next.isHidden() and dialog._confirm_button.isHidden()
        assert not dialog._next_shortcut.isEnabled()
    finally:
        dialog.close()


@pytest.mark.parametrize("raw", ["1,234", "1.234", "1O34", "待补", "—"])
def test_unreadable_amount_is_not_a_boundary(tmp_path, raw):
    rows = (("项目", "金额"), ("甲", raw), ("乙", "200"), ("合计", "1434"))
    review = review_for(rows)
    item, = review.document.findings[3, 1]
    assert item.kind == Kind.INCOMPLETE and item.severity == Severity.WARNING
    assert item.evidence == (raw, "200", "1434")
    value, note = exported(review.document, tmp_path / "dirty.xlsx", "B4", "table_pending")
    assert value == "1434" and "无法完整验算" in note and "空白" not in note and "差额" not in note
    review.confirm(3, 1)
    review.edit(1, 1, "1234")
    assert not review.document.findings


@pytest.mark.parametrize("periods", [("2024", "2025"), ("2024.12", "2025.12"), ("FY24", "FY25")])
def test_period_headers_are_not_amounts(tmp_path, periods):
    doc = review_for((("项目", *periods), ("甲", "100", "200"), ("乙", "50", "60"), ("合计", "150", "260"))).document
    assert not doc.findings
    path = tmp_path / "periods.xlsx"
    export.save(doc, str(path))
    with ZipFile(path) as book:
        assert "xl/comments1.xml" not in book.namelist()
    review = review_for((("上海", "2024"), ("北京", "200"), ("合计", "2224")))
    assert not review.document.findings


@pytest.mark.parametrize("remove", [False, True])
def test_subtotals_are_not_details_in_cross_page_total(remove, tmp_path):
    header = ("项目", "金额")
    first = review_for((header, ("甲", "100"), ("本页小计", "100")))
    second = review_for((header, ("乙", "200"), ("本页小计", "200"), ("跨页总计", "310")))
    combined = export.stack([first.document, second.document], remove)
    item, = combined.findings[len(combined.cells) - 1, 1]
    assert item.evidence == ("100", "200", "310")
    ref = f"B{len(combined.cells)}"
    value, note = exported(combined, tmp_path / "joined.xlsx", ref, "table_error")
    assert value == "310" and "差额 +10" in note


def test_first_detail_after_header_removal_is_not_a_second_header():
    header = ("摘要", "金额（元）")
    first = review_for((header, ("甲", "100")))
    second = review_for((header, ("项目", "2024"), ("乙", "200"), ("本页小计", "2224")))
    assert not second.document.findings
    combined = export.stack([first.document, second.document], True)
    assert combined.rows == first.document.rows + second.document.rows[1:]
    assert not combined.findings


def test_first_unreadable_amount_is_not_a_header():
    page = review_for((("甲", "错误金额"), ("乙", "200"), ("合计", "1434")))
    item, = page.document.findings[2, 1]
    assert item.kind == Kind.INCOMPLETE and item.evidence[0] == "错误金额"


def test_paste_into_merged_header_keeps_total_warning(qapp, tmp_path):
    rows = (("部门", "", "备注"), ("乙", "2", "3"), ("合计", "4", "5"))
    dialog = merged_dialog(qapp, rows, (CellMerge(0, 0, 1, 2),))
    table, review = dialog._table, dialog._review
    path = tmp_path / "header.xlsx"

    def paste(text):
        qapp.clipboard().setText(text)
        QTest.keySequence(table, QKeySequence(QKeySequence.Paste))

    def check_total():
        assert review.document.rows[0] == rows[0]
        assert review.findings[2, 1][0].evidence == ("2", "4")
        assert table.item(2, 1).data(SEVERITY_ROLE) == Severity.ERROR
        value, note = exported(review.document, path, "B3", "table_error")
        assert value == "4" and "差额 +2" in note
        with ZipFile(path) as book:
            sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
            assert sheet.find(".//{*}c[@r='B1']/{*}v") is None
            assert sheet.findtext(".//{*}c[@r='B2']/{*}v") == "2"

    try:
        check_total()
        table.setCurrentCell(1, 0)
        paste("丙")
        edited = review.document
        assert edited.cell(1, 0).text == "丙"
        # 点击列头时 Qt 会把 currentIndex 放在已禁用的覆盖格，选区却只含可见锚点。
        header = table.horizontalHeader()
        x = header.sectionViewportPosition(1) + header.sectionSize(1) // 2
        QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=QPoint(x, header.height() // 2))
        assert (table.currentRow(), table.currentColumn()) == (0, 1)
        with patch("table.dialog.show_toast") as toast:
            paste("2")
            assert review.document is edited
            toast.assert_called_once()
            table.setCurrentCell(0, 0)
            paste("部门\t2\n甲\t9")
            assert review.document is edited
            assert toast.call_count == 2
        check_total()
        QTest.keySequence(table, QKeySequence(QKeySequence.Undo))
        assert review.document.rows == rows and not review.can_undo
        check_total()
        QTest.keySequence(table, QKeySequence("Ctrl+Y"))
        assert review.document is edited and not review.can_redo
        check_total()
    finally:
        qapp.clipboard().clear()
        dialog.close()
