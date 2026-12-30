"""每一步都和独立重算的异常、完整重绘的工作台及 XLSX 内容核对。"""

from dataclasses import replace
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QTableWidgetSelectionRange

from table import TableDialog, export
from table.analysis import TableResult
from table.continuation import last_page_findings
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import CellMerge, GridSpec, Rect, Token
from table.pages import ImagePage
from table.validation import Status, findings, pending_cells
from table.workbench import SEVERITY_ROLE
from tools.check_table_clipboard import focus_table


def workbench(app, joined):
    header = ("项目", "备注", "金额", "数量")
    first = (header, ("甲", "", "10", "5"), ("本页小计", "", "10", "5"))
    current = (header, ("乙", "", "20", "3"), ("丙", "", "", "1,234"),
               ("本页小计", "", "24", "6"), ("总计", "", "35", "10"),
               ("丁", "", "8", "1"), ("小计", "", "9", "1"))
    image = QImage(400, 280, QImage.Format_RGB32)
    image.fill(0)
    pages = [first, current] if joined else [current]
    dialog = TableDialog([ImagePage(image) for _ in pages], initial_mode="table")
    for page, rows in enumerate(pages):
        grid = GridSpec(tuple(range(0, 40 * len(rows) + 1, 40)), (0, 100, 200, 300, 400),
                        (CellMerge(1, 0, 2, 2),))
        tokens = tuple(Token(v, .5 if (r, c) in {(1, 0), (6, 2)} else 1,
                             Rect(c * 100 + 5, r * 40 + 5, c * 100 + 70, r * 40 + 25))
                       for r, row in enumerate(rows) for c, v in enumerate(row) if v)
        suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
        dialog.apply_analysis(tokens, [TableResult(None, tokens, suggestion)], page=page)
    if joined:
        dialog.show_page(1)
        assert dialog._join.isChecked()
    focus_table(app, dialog)
    return dialog


def snapshot(dialog, path):
    table = dialog._table
    items = [(item.text(), item.toolTip(), item.data(SEVERITY_ROLE))
             for r in range(table.rowCount()) for c in range(table.columnCount())
             for item in [table.item(r, c)]]
    summary = dialog._summary
    sheets = [(name, doc) for name, doc, _ in dialog._sheets()]
    export.save(sheets, str(path), audit=True)
    with ZipFile(path) as book:
        # docProps/core.xml 含保存时间。xl/ 包括工作表、格式、共享文本、合并范围和批注。
        workbook = {name: book.read(name) for name in book.namelist() if name.startswith("xl/")}
    # 单选时容器整体隐藏，Qt 仍保留上一次多选的文字。
    labels = tuple(label.text() for label in (summary.count, summary.total, summary.average)
                   if not summary.isHidden() and not label.isHidden())
    return (items, dialog._pending.text(), dialog._selected_count.text(), summary.isHidden(),
            summary._summary, labels, workbook)


@pytest.mark.parametrize("joined", [False, True])
def test_full_equivalence(qapp, tmp_path, joined):
    oracle = workbench(qapp, joined)
    dialog = workbench(qapp, joined)
    table, review = dialog._table, dialog._review
    try:
        for view in (table, oracle._table):
            view.set_frozen(1, 1)
            view.setRangeSelected(QTableWidgetSelectionRange(1, 2, 5, 3), True)
        assert dialog._summary._summary
        previous = [dialog._states[0].table.review.document] if joined else []
        actions = [
            lambda: table.item(2, 2).setText("4"),
            lambda: table.item(2, 3).setText("3"),
            lambda: table.item(1, 0).setText("改后"),
            lambda: dialog._set_export_type([(1, 2)], "text"),
            lambda: dialog._set_export_type([(1, 2)], "number"),
            lambda: dialog._set_export_type([(1, 2)], "auto"),
            lambda: dialog._edit_cells([(1, 2, "21"), (2, 2, "3")], manual=True),
            lambda: table.item(3, 0).setText("小计"),
            lambda: table.item(3, 0).setText("明细"),
            lambda: table.item(3, 0).setText("本页小计"),
            lambda: table.item(2, 3).setText("1.234"),
        ]
        for action in actions + [dialog._undo] * len(actions) + [dialog._redo] * len(actions):
            action()
            doc = review.document
            expected = last_page_findings([*previous, doc]) if joined else findings(doc)
            assert review.findings == expected
            assert review.pending_cells() == list(pending_cells(expected))
            local = snapshot(dialog, tmp_path / "local.xlsx")
            # 参照窗口逐步全量重算，被测窗口连续执行，不能在中途重建索引。
            oracle._review.document = replace(doc)
            oracle._refresh()
            assert local == snapshot(oracle, tmp_path / "full.xlsx")

        table.setCurrentCell(4, 2)
        dialog._confirm()
        assert review.findings[4, 2][0].status == Status.CONFIRMED
        table.item(1, 2).setText("23")
        assert review.findings[4, 2][0].pending
        dialog._undo()
        assert review.findings[4, 2][0].status == Status.CONFIRMED
        dialog._redo()
        doc = review.document
        expected = last_page_findings([*previous, doc]) if joined else findings(doc)
        assert review.findings == expected
        table.setCurrentCell(0, 0)
        for pos in (*pending_cells(expected), pending_cells(expected)[0]):
            QTest.keyClick(table, Qt.Key_F8)
            assert table.currentItem() is table.item(*pos)
        local = snapshot(dialog, tmp_path / "local.xlsx")
        oracle._review.document = replace(doc)
        oracle._table.setCurrentCell(table.currentRow(), table.currentColumn())
        oracle._refresh()
        assert local == snapshot(oracle, tmp_path / "full.xlsx")
    finally:
        dialog.close()
        oracle.close()


def test_editor_follows_resized_rows_and_discards_draft_on_rebuild(qapp):
    dialog = workbench(qapp, False)
    table = dialog._table
    try:
        item = table.item(2, 2)
        table.setCurrentItem(item)
        table.editItem(item)
        qapp.processEvents()
        editor = dialog.cell_editor()
        editor.setPlainText("未提交")
        before = editor.y()
        dialog._edit_cells([(1, 2, "金额\n" * 4)], manual=True)
        assert editor.y() > before and editor.geometry() == table.visualItemRect(item)
        assert editor.toPlainText() == "未提交"
        original = dialog._review.document
        dialog._refresh()
        qapp.processEvents()
        assert dialog.cell_editor() is None and dialog._review.document is original
    finally:
        dialog.close()


def test_paste_rejects_partial_writes(qapp):
    dialog = workbench(qapp, False)
    try:
        original = dialog._review.document
        for r, c, text in [(1, 0, "甲\t乙"), (6, 3, "4\t5"), (1, 2, "1\t2\n3")]:
            dialog._table.setCurrentCell(r, c)
            qapp.clipboard().setText(text)
            with patch("table.dialog.show_toast") as toast:
                dialog._paste_cells()
                toast.assert_called_once()
            assert dialog._review.document is original and not dialog._review.can_undo
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_join_realignment_and_previous_edits(qapp):
    dialog = workbench(qapp, True)
    try:
        review, table = dialog._review, dialog._table
        first = dialog._states[0].table.review
        assert len(dialog._sheets()) == 1
        table.item(0, 2).setText("期末")
        assert len(dialog._sheets()) == 2 and review.findings == findings(review.document)
        dialog._undo()
        assert len(dialog._sheets()) == 1
        first.edit(1, 2, "20")
        dialog._refresh_findings()
        for value in ("2", "4", "1,234", ""):
            with patch("table.review.stack", wraps=export.stack) as stack:
                table.item(2, 2).setText(value)
            stack.assert_not_called()
            assert review.findings == last_page_findings([first.document, review.document])
            assert review.findings[4, 2][0].evidence[0] == "20"
    finally:
        dialog.close()
