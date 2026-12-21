"""#70：离屏核对复制表格的 HTML 和 TSV，不代替 Excel / WPS 实机粘贴。"""

import os
import sys
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QKeySequence, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTableWidgetSelectionRange

from table import export
from table.dialog import TableDialog
from table.session import TableState as _TableState
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import CellMerge, GridSpec, TableCell, TableDocument
from table.pages import ImagePage
from table.review import TableReview


def focus_table(app, dialog):
    dialog.show()
    dialog.activateWindow()
    app.processEvents()
    dialog._table.focus_table()
    app.processEvents()


def copy(view):
    assert QApplication.focusWidget() is view
    QTest.keySequence(view, QKeySequence(QKeySequence.Copy))
    return QApplication.clipboard().mimeData()


def merged_dialog(app, rows, merges):
    grid = GridSpec(tuple(60 * i for i in range(len(rows) + 1)),
                    tuple(60 * i for i in range(len(rows[0]) + 1)), merges)
    image = QImage(180, 180, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog(image, initial_mode="table")
    review = TableReview((), grid)
    review.document = TableDocument(grid, tuple(tuple(TableCell(value) for value in row) for row in rows))
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1.0), (), "")
    dialog._state.tables = [_TableState(review=review, suggestion=suggestion, cell=(0, 0))]
    dialog._show_table()
    focus_table(app, dialog)
    return dialog


def check_header_deselect(app, horizontal):
    rows = (("普通", "已取消的编号", ""), ("只留此格", "普通2", "普通3"))
    merge = CellMerge(0, 1, 1, 3)
    keep = (1, 0)
    if not horizontal:
        rows = tuple(zip(*rows))
        merge = CellMerge(1, 0, 3, 1)
        keep = (0, 1)
    dialog = merged_dialog(app, rows, (merge,))
    table = dialog._table
    header = table.horizontalHeader() if horizontal else table.verticalHeader()

    def click(point, modifiers=Qt.NoModifier):
        target = table.childAt(point)
        QTest.mouseClick(target, Qt.LeftButton, modifiers, target.mapFrom(table, point))
        app.processEvents()

    def click_header(section, modifiers=Qt.NoModifier):
        offset = header.sectionViewportPosition(section) + header.sectionSize(section) // 2
        point = QPoint(offset, header.height() // 2) if horizontal else QPoint(header.width() // 2, offset)
        click(header.pos() + point, modifiers)

    for keep_one in (True, False):
        click_header(1)
        if keep_one:
            click(table.visualItemRect(table.item(*keep)).center() + table.viewport().pos(), Qt.ControlModifier)
        assert "已取消的编号" in copy(table).text()
        click_header(1, Qt.ControlModifier)
        expected = "已选 1 格" if keep_one else ""
        assert dialog._selected_count.text() == expected
        areas = table.selectedRanges()
        assert [(a.topRow(), a.leftColumn(), a.rowCount(), a.columnCount()) for a in areas] == (
            [(*keep, 1, 1)] if keep_one else []
        )
        app.clipboard().setText("keep")
        mime = copy(table)
        assert mime.text() == ("只留此格\r\n" if keep_one else "keep"), repr(mime.text())
        assert mime.html() == ("<table><tr><td>只留此格</td></tr></table>" if keep_one else "")
        assert dialog._selected_count.text() == expected
        assert not table.item(merge.top, merge.left).isSelected()

    # 从全选直接换到覆盖格所在的行列，仍然是主动半选。再次取消时也要撤掉补选的锚点。
    table.selectAll()
    copy(table)
    click_header(2)
    assert not table.item(merge.top, merge.left).isSelected()
    for _ in range(2):
        assert "已取消的编号" in copy(table).text()
    click_header(2, Qt.ControlModifier)
    assert not table.selectedRanges() and not dialog._selected_count.text()
    dialog.close()


def check_multiple_merges(app):
    dialog = merged_dialog(app, (("甲", "", "未选"), ("未选", "乙", "")),
                           (CellMerge(0, 0, 1, 2), CellMerge(1, 1, 2, 3)))
    table = dialog._table
    table.clearSelection()
    for row, column in ((0, 1), (1, 2)):
        table.setRangeSelected(QTableWidgetSelectionRange(row, column, row, column), True)
    assert not table.selectedItems()
    for _ in range(2):
        mime = copy(dialog._table)
        assert mime.text() == "甲\t\t\r\n\t乙\t\r\n"
        assert mime.html() == (
            '<table><tr><td colspan="2">甲</td><td></td></tr>'
            '<tr><td></td><td colspan="2">乙</td></tr></table>'
        )
    table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 0, 0), False)
    assert copy(dialog._table).text() == "乙\t\r\n"
    dialog.close()


def check_selection(app, dialog, text_style):
    table = dialog._table
    clipboard = app.clipboard()
    focus_table(app, dialog)

    def center(row, column):
        return table.visualItemRect(table.item(row, column)).center()

    # 从 B4 反向拉到 A3，让旧版只复制当前格 000123 的问题可复现。
    QTest.mousePress(table.viewport(), Qt.LeftButton, pos=center(3, 1))
    QTest.mouseMove(table.viewport(), center(2, 0))
    QTest.mouseRelease(table.viewport(), Qt.LeftButton, pos=center(2, 0))
    assert len(table.selectedIndexes()) == 4 and table.currentItem().text() == "000123"
    mime = copy(table)
    assert mime.text() == "000123\t123456789012\r\n0\t12,34,567,890,123\r\n", repr(mime.text())
    assert set(mime.formats()) == {"text/plain", "text/html"}
    assert mime.html() == (
        f"<table><tr><td{text_style}>000123</td><td{text_style}>123456789012</td></tr>"
        f"<tr><td{text_style}>0</td><td{text_style}>12,34,567,890,123</td></tr></table>"
    )

    dialog._review.edit(3, 2, '核对\n"备注"')
    dialog._review.edit(3, 3, "=SUM(A1:B2)")
    dialog._refresh()
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(2, 1, 2, 1), True)
    table.setRangeSelected(QTableWidgetSelectionRange(3, 3, 3, 3), True)
    mime = copy(table)
    assert mime.text() == "123456789012\t\t\r\n\t\t'=SUM(A1:B2)\r\n"
    assert mime.html() == (
        f"<table><tr><td{text_style}>123456789012</td><td></td><td></td></tr>"
        f"<tr><td></td><td></td><td{text_style}>=SUM(A1:B2)</td></tr></table>"
    )

    # B2 是不可单独编辑的覆盖格，原选区没有 A1 锚点。
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(1, 1, 2, 1), True)
    assert not table.item(0, 0).isSelected()
    mime = copy(table)
    assert table.item(0, 0).isSelected() and not table.item(2, 0).isSelected()
    assert mime.text() == "1234567890123456\t\r\n\t\r\n\t123456789012\r\n"
    assert mime.html() == (
        f'<table><tr><td rowspan="2" colspan="2"{text_style}>1234567890123456</td></tr>'
        f"<tr></tr><tr><td></td><td{text_style}>123456789012</td></tr></table>"
    )

    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(2, 2, 3, 3), True)
    mime = copy(table)
    assert mime.text() == '\'=备注：<核对>\tA&B\r\n"核对\n""备注"""\t\'=SUM(A1:B2)\r\n'
    assert f"<td{text_style}>=备注：&lt;核对&gt;</td><td>A&amp;B</td>" in mime.html()
    assert f"<td>核对<br>&quot;备注&quot;</td><td{text_style}>=SUM(A1:B2)</td>" in mime.html()

    clipboard.setText("保留剪贴板")
    dialog._preview_amounts()
    copy(table)
    assert clipboard.text() == "保留剪贴板"
    dialog._cancel_amounts()
    table.clearSelection()
    copy(table)
    assert clipboard.text() == "保留剪贴板"

    table.setCurrentCell(2, 0)
    table.editItem(table.currentItem())
    app.processEvents()
    editor = table.focusWidget()
    assert isinstance(editor, QPlainTextEdit)
    cursor = editor.textCursor()
    cursor.setPosition(3)
    cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert copy(editor).text() == "123" and table.focusWidget() is editor
    editor.insertPlainText("456")
    assert table.currentItem().text() == "000123"


def main():
    app = QApplication([])
    marked = ("1234567890123456", "+123456789012", "  -123,456,789,012  ",
              "000123", "123456789012", "=备注：<核对>")
    unmarked = ("12345678901", "1,200.50", "A&B", "0", "12,34,567,890,123", "1,200")
    rows = (
        (marked[0], "", marked[1], unmarked[0]),
        ("", "", marked[2], unmarked[1]),
        (marked[3], marked[4], marked[5], unmarked[2]),
        (unmarked[3], unmarked[4], unmarked[5], ""),
    )
    axis = tuple(range(0, 201, 50))
    grid = GridSpec(axis, axis, (CellMerge(0, 0, 2, 2),))
    document = TableDocument(grid, tuple(tuple(TableCell(value) for value in row) for row in rows))
    image = QImage(200, 200, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog([ImagePage(image), ImagePage(image)], initial_mode="table")
    review = TableReview((), grid)
    review.document = document
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1.0), (), "")
    dialog._state.tokens = ()
    dialog._state.tables = [_TableState(review=review, suggestion=suggestion, cell=(0, 0))]
    dialog._show_table()

    clipboard = app.clipboard()
    clipboard.clear()
    assert dialog._copy_button.isEnabled()
    with patch("table.dialog.show_toast"):
        dialog._copy_button.click()
    mime = clipboard.mimeData()
    assert set(mime.formats()) == {"text/plain", "text/html"}
    assert mime.text() == "".join("\t".join(row) + "\r\n" for row in rows).replace("=备注", "'=备注")

    markup = mime.html()
    text_style = r''' style="mso-number-format:'\@'"'''
    # A 列有前导零和长账号，单独的 0 也随整列保护。两种歧义分组均不交给 Excel 猜测。
    protected = (*marked, "0", "12,34,567,890,123", "1,200")
    assert markup.count(text_style) == len(protected)
    for value in protected:
        assert f"{text_style}>{escape(value)}</td>" in markup, value
    for value in ("12345678901", "A&B"):
        assert f"<td>{escape(value)}</td>" in markup, value
    assert f'<td rowspan="2" colspan="2"{text_style}>{marked[0]}</td>' in markup

    assert 'x:num="1200.50"' in markup
    normal_markup = export.to_html(document)
    assert "mso-number-format" not in normal_markup and "x:num" not in normal_markup
    with TemporaryDirectory() as folder:
        for name, tables, expected in (
            ("single", document, normal_markup),
            ("multi", [("甲", document), ("乙", document)], f"<h2>甲</h2>{normal_markup}<h2>乙</h2>{normal_markup}"),
        ):
            path = Path(folder) / f"{name}.html"
            export.save(tables, str(path))
            assert path.read_text(encoding="utf-8").split("<body>", 1)[1] == expected + "</body></html>"

    continuation = TableReview((), GridSpec((0, 50), axis))
    continuation.edit(0, 0, "续表")
    dialog._states[1].tables = [_TableState(review=continuation, joined=True)]
    check_selection(app, dialog, text_style)
    with patch("table.dialog.show_toast"):
        QTest.keySequence(dialog._table, QKeySequence("Ctrl+Shift+C"))
        assert review.document.cell(2, 0).text == "000456"
        joined = export.stack([review.document, continuation.document], True)
        assert clipboard.text() == export.to_tsv(joined)
        clipboard.clear()
        dialog._copy_button.click()
        assert clipboard.text() == export.to_tsv(joined)
        assert clipboard.mimeData().html() == export.to_html(joined, excel_clipboard=True)
    dialog.close()
    for horizontal in (True, False):
        check_header_deselect(app, horizontal)
    check_multiple_merges(app)
    clipboard.clear()
    print("PASS: 选区、取消行列、跨合并格重复复制、格内选字、预览锁定、整表及续表复制，HTML 文件导出不变")


if __name__ == "__main__":
    main()
