"""从工作台实际菜单和按键验证网格、文档与校对历史共用同一份结果。"""

from unittest.mock import patch
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QMenu, QTableWidgetSelectionRange

from table import build_page_layout, docx_export, export
from table.amounts import total_warnings
from table.document import page_text
from table.model import CellMerge, GridSpec, Rect, SourceSpan, Token
from table.review import TableReview
from table.workbench import SEVERITY_ROLE
from tools.check_table_clipboard import merged_dialog


@pytest.fixture
def desk(qapp):
    dialog = merged_dialog(qapp, (("A", "10", "1"), ("B", "20", "2"), ("合计", "31", "3")), ())
    yield dialog
    dialog.close()


def menu_action(widget, point, label):
    with patch.object(QMenu, "popup"):
        widget.customContextMenuRequested.emit(point)
    return next(a for a in widget.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1].actions() if a.text() == label)


def cell_action(table, label):
    return menu_action(table, table.visualItemRect(table.item(0, 0)).center(), label)


def select(table, bottom, right, left=0):
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(0, left, bottom, right), True)


def undo(table):
    QTest.keySequence(table, QKeySequence(QKeySequence.Undo))


def redo(table):
    QTest.keySequence(table, QKeySequence("Ctrl+Y"))


def projection(desk):
    return build_page_layout(desk.pages[0], (180, 180), (), (desk._review,))


def test_merge_split_and_exports(desk, tmp_path):
    table, review, canvas = desk._table, desk._review, desk._canvas
    table.item(1, 0).setText("改")
    before = review.document
    select(table, 1, 1)
    table.item(1, 1).setSelected(False)
    assert not cell_action(table, "合并单元格").isEnabled()
    table.item(1, 1).setSelected(True)
    cell_action(table, "合并单元格").trigger()
    merged = review.document
    assert merged.rows[:2] == (("A 10 改 20", "", "1"), ("", "", "2"))
    assert canvas.grid == merged.grid
    assert table.rowSpan(0, 0) == table.columnSpan(0, 0) == 2
    assert canvas._line_at(60, 30) is None and canvas._line_at(30, 60) is None
    assert canvas._line_at(60, 150) == ("v", 1)
    layout = projection(desk)
    assert 'rowspan="2" colspan="2">A 10 改 20' in page_text(layout, markdown=True)
    export.save(merged, str(tmp_path / "result.xlsx"))
    with ZipFile(tmp_path / "result.xlsx") as workbook:
        assert b'mergeCell ref="A1:B2"' in workbook.read("xl/worksheets/sheet1.xml")
    docx_export.save([layout], tmp_path / "result.docx")
    with ZipFile(tmp_path / "result.docx") as document:
        xml = document.read("word/document.xml")
        assert b'gridSpan w:val="2"' in xml and b'vMerge w:val="restart"' in xml
    undo(table)
    assert review.document == before and canvas._line_at(60, 30) == ("v", 1)
    redo(table)
    assert review.document == merged and canvas._line_at(60, 30) is None
    cell_action(table, "拆分单元格").trigger()
    assert review.document == before and canvas._line_at(30, 60) == ("h", 1)
    undo(table)
    assert review.document == merged and canvas._line_at(30, 60) is None
    redo(table)
    assert review.document == before and canvas.grid == before.grid
    canvas._select_range((0, 0), (0, 1))
    canvas.merge_selected()
    assert table.columnSpan(0, 0) == 2 and table.item(0, 0).text() == "A 10"
    cell_action(table, "拆分单元格").trigger()
    assert review.document == before


@pytest.mark.parametrize("rows", [True, False])
def test_delete_headers(desk, rows):
    table, review = desk._table, desk._review
    header = table.verticalHeader() if rows else table.horizontalHeader()
    name = "行" if rows else "列"

    def action(index, label):
        offset = header.sectionViewportPosition(index) + 3
        point = QPoint(3, offset) if rows else QPoint(offset, 3)
        return menu_action(header, point, label + name)

    before = review.document
    action(1, "删除该").trigger()
    after = review.document
    assert after.rows == ((before.rows[0], before.rows[2]) if rows else
                          tuple((r[0], r[2]) for r in before.rows))
    assert desk._canvas.grid == after.grid and after.grid.lines("h" if rows else "v") == (0, 120, 180)
    assert next(projection(desk).reading_order()).document == after
    undo(table)
    assert review.document == before and desk._canvas.grid == before.grid
    redo(table)
    assert review.document == after
    undo(table)
    select(table, 1 if rows else 2, 2 if rows else 1)
    action(0, "删除选中").trigger()
    assert review.document.rows == ((before.rows[-1],) if rows else (("1",), ("2",), ("3",)))
    assert not action(0, "删除该").isEnabled()
    undo(table)
    assert review.document == before and not review.can_undo


def test_delete_ocr_does_not_restore_as_prose_or_on_drag(desk):
    tokens = tuple(Token(ch, .99, Rect(c * 60 + 2, 3, c * 60 + 30, 20), source=SourceSpan(ch, 0, 1))
                   for c, ch in enumerate("甲乙丙"))
    review = TableReview(tokens, GridSpec((0, 60), (0, 60, 120, 180)))
    review.edit(0, 2, "丁")
    review.set_grid(review.document.grid.with_merge(CellMerge(0, 0, 1, 3)))
    review.delete_sections("v", {1})
    assert review.document.rows == (("甲 丁", ""),)
    review.set_grid(review.document.grid.without_merges({(0, 0)}))
    review.set_grid(review.document.grid.with_moved_line("v", 1, 115))
    layout = build_page_layout(desk.pages[0], (180, 180), tokens, (review,))
    assert page_text(layout) == "甲\t丁"
    for _ in range(3):
        review.undo()
    assert review.document.rows == (("甲 乙 丁", "", ""),)


@pytest.mark.parametrize("key", [Qt.Key_Delete, Qt.Key_Backspace])
def test_batch_history_and_locks(desk, key):
    table, review = desk._table, desk._review
    before = review.document
    select(table, 2, 2, 1)
    QTest.keyClick(table, Qt.Key_D, Qt.ControlModifier)
    filled = review.document
    assert filled.rows == (("A", "10", "1"), ("B", "10", "1"), ("合计", "10", "1"))
    assert desk._summary.total.text() == "求和 33"
    assert "合计\t10\t1" in page_text(projection(desk))
    QTest.keyClick(table, key)
    assert review.document.rows == (("A", "", ""), ("B", "", ""), ("合计", "", ""))
    assert not desk._summary.isVisible()
    undo(table)
    assert review.document == filled
    undo(table)
    assert review.document == before and not review.can_undo
    redo(table)
    assert review.document == filled
    undo(table)
    desk._preview_amounts()
    for preview in (True, False):
        if not preview:
            desk._cancel_amounts()
            table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        QTest.keyClick(table, key)
        QTest.keyClick(table, Qt.Key_D, Qt.ControlModifier)
        assert review.document == before and not review.can_undo


def test_double_click_boundary(desk):
    table = desk._table
    table.item(0, 0).setText("Long description for the first column")
    table.setColumnWidth(0, 70)
    header = table.horizontalHeader()

    def double_click():
        point = QPoint(header.sectionViewportPosition(0) + header.sectionSize(0) - 1, header.height() // 2)
        QTest.mouseDClick(header.viewport(), Qt.LeftButton, pos=point)

    double_click()
    assert 160 < table.columnWidth(0) <= 640
    table.item(0, 0).setText("W" * 300)
    double_click()
    assert table.columnWidth(0) == 640 and table.rowHeight(0) > 32
    table.item(0, 0).setText("A")
    double_click()
    assert table.columnWidth(0) == 64


def test_total_badge(desk):
    table = desk._table
    warning = table.item(2, 1)

    def corner():
        point = table.visualItemRect(warning).topRight() + QPoint(-4, 4)
        image = table.viewport().grab().toImage()
        return image.pixelColor(point * image.devicePixelRatio())

    flagged = corner()
    balanced = table.item(2, 2)
    assert warning.data(SEVERITY_ROLE) and warning.toolTip() == "合计不符：上方明细合计 30，当前值 31，差额 +1"
    assert not balanced.data(SEVERITY_ROLE) and not balanced.toolTip()
    table.item(1, 1).setText("21")
    assert not warning.data(SEVERITY_ROLE) and not warning.toolTip()
    assert corner() != flagged
    undo(table)
    assert warning.data(SEVERITY_ROLE)
    redo(table)
    assert not warning.data(SEVERITY_ROLE)


@pytest.mark.parametrize("label", ["本月合计", "总计", "小 计", "Total", "Subtotal", "Grand TOTAL:"])
def test_contiguous_decimal_totals(label):
    rows = (("项目", "300", "123", "5"), ("小计", "300", "123", "5"),
            ("甲", "￥1,234.50", "0.1", "1,234"), ("乙", "(34.50)", "0.2", ""),
            (label, "1 199.99", "0.3", "99"))
    assert total_warnings(rows) == {
        (4, 1): "合计不符：上方明细合计 1,200.00，当前值 1,199.99，差额 -0.01",
        (4, 3): "无法完整验算：上方明细有空白金额，请对照原凭证核对。",
    }


def test_clear_fill_single_column_and_editor(desk, qapp):
    table = desk._table
    table.setCurrentCell(0, 1)
    select(table, 1, 1, 1)
    QTest.keyClick(table, Qt.Key_D, Qt.ControlModifier)
    assert desk._review.document.rows == (("A", "10", "1"), ("B", "10", "2"), ("合计", "31", "3"))
    undo(table)
    table.editItem(table.item(0, 1))
    qapp.processEvents()
    editor = desk.cell_editor()
    QTest.keyClick(editor, Qt.Key_Backspace)
    assert not editor.toPlainText()
    assert not desk._review.can_undo and desk._review.document.rows[1][1] == "20"
    QTest.keyClick(editor, Qt.Key_Escape)


def test_unaffected_merge_is_preserved_and_empty_cells_skipped(desk):
    table = desk._table
    table.item(0, 1).setText("")
    select(table, 0, 2)
    cell_action(table, "合并单元格").trigger()
    assert desk._review.document.rows[0] == ("A 1", "", "")
    cell = desk._review.document.cell(0, 0)
    desk._review.delete_sections("h", {1})
    assert desk._review.document.cell(0, 0) == cell
    desk._review.set_grid(desk._review.document.grid.without_merges({(0, 0)}))
    assert desk._review.document.rows[0] == ("A", "", "1")


def test_column_through_covered_cell_cannot_merge_only_the_remainder(desk):
    table = desk._table
    select(table, 0, 1)
    cell_action(table, "合并单元格").trigger()
    table.selectColumn(1)
    assert desk._merge_range() is None


@pytest.mark.parametrize("axis", ["v", "h"])
@pytest.mark.parametrize("removed", [1, 0])
@pytest.mark.parametrize("drag_first", [False, True])
def test_partial_delete_keeps_whole_merge_edit(axis, removed, drag_first, tmp_path):
    lines = (0, 60, 120, 180)
    vertical = axis == "v"
    grid = GridSpec((0, 60), lines) if vertical else GridSpec(lines, (0, 60))
    span = CellMerge(0, 0, 1, 2) if vertical else CellMerge(0, 0, 2, 1)
    tokens = tuple(Token(text, .99, Rect(i + 5, 5, i + 35, 30) if vertical else Rect(5, i + 5, 35, i + 30))
                   for i, text in zip(lines, ("甲", "乙", "丙")))
    review = TableReview(tokens, grid)
    review.set_grid(grid.with_merge(span))
    review.edit(0, 0, "校正值")
    if drag_first:
        review.set_grid(review.document.grid.with_moved_line(axis, 2, 125))
    before = review.document
    review.delete_sections(axis, {removed})
    after = review.document
    expected = (("校正值", "丙"),) if vertical else (("校正值",), ("丙",))
    assert after.rows == expected and not after.grid.merges
    assert after.cell(0, 0).original_text == ("甲" if removed == 1 else "乙")
    review.undo()
    assert review.document == before
    review.redo()
    assert review.document == after
    export.save(after, str(tmp_path / "edited.xlsx"))
    with ZipFile(tmp_path / "edited.xlsx") as workbook:
        strings = workbook.read("xl/sharedStrings.xml").decode()
        assert "校正值" in strings and "甲" not in strings and "乙" not in strings
    review.set_grid(after.grid.with_moved_line(axis, 1, 115))
    assert review.document.rows == expected


def test_delete_discards_edit_made_before_merge():
    grid = GridSpec((0, 60), (0, 60, 120, 180))
    review = TableReview((), grid)
    review.edit(0, 1, "只改了第二列")
    review.set_grid(grid.with_merge(CellMerge(0, 0, 1, 2)))
    review.set_grid(review.document.grid.with_moved_line("v", 2, 125))
    review.delete_sections("v", {1})
    assert review.document.rows == (("", ""),)


def test_partial_delete_keeps_edit_when_merge_survives():
    grid = GridSpec((0, 60, 120), (0, 60, 120))
    tokens = (Token("甲", .99, Rect(5, 5, 35, 30)), Token("乙", .99, Rect(65, 65, 95, 90)))
    review = TableReview(tokens, grid)
    review.set_grid(grid.with_merge(CellMerge(0, 0, 2, 2)))
    review.edit(0, 0, "整格改写")
    review.delete_sections("v", {1})
    assert review.document.grid.merges == (CellMerge(0, 0, 2, 1),)
    assert review.document.rows == (("整格改写",), ("",))
    review.delete_sections("h", {1})
    assert review.document.rows == (("整格改写",),)
    review.set_grid(review.document.grid.with_line("v", 60))
    assert "".join(review.document.rows[0]) == "整格改写"


@pytest.mark.parametrize("label", ["综合计划", "合作计划", "综合 计 划", "总计划", "小计时器", "Total cost"])
def test_detail_labels_do_not_interrupt_totals(label):
    rows = (("甲", "10"), (label, "20"), ("本月合计：", "31"))
    assert total_warnings(rows) == {(2, 1): "合计不符：上方明细合计 30，当前值 31，差额 +1"}
