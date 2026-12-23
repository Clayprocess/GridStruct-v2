"""从真实表格的左上角拖动，验证冻结视图、校对和工作簿使用同一组边界。"""

from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu, QPushButton, QTableWidgetSelectionRange

from table.session import TableState as _TableState
from table.review import TableReview
from tools.preview_table_workbench import create_preview

from tools.check_table_clipboard import merged_dialog
from ui import MessageDialog


@pytest.fixture
def desk(qapp):
    rows = tuple(tuple(str(row * 100 + column) for column in range(16)) for row in range(40))
    dialog = merged_dialog(qapp, rows, ())
    dialog.resize(1200, 720)
    qapp.processEvents()
    yield dialog
    dialog.close()


def drag(table, rows, count, *, cancel=False):
    header = table.verticalHeader() if rows else table.horizontalHeader()
    at = table.frozen[0 if rows else 1]
    start = header.sectionPosition(at)
    end = header.sectionPosition(count)
    corner = table.viewport().pos()
    point = QPoint(corner.x() // 2, corner.y() + start) if rows else QPoint(corner.x() + start, corner.y() // 2)
    target = table.childAt(point)
    p = target.mapFrom(table, point)
    dest = p + (QPoint(0, end - start) if rows else QPoint(end - start, 0))
    QTest.mousePress(target, Qt.LeftButton, pos=p)
    QTest.mouseMove(target, dest)
    if cancel:
        QTest.keyClick(table, Qt.Key_Escape)
    QTest.mouseRelease(target, Qt.LeftButton, pos=dest)


def test_near_corner_highlight(desk):
    table = desk._table
    dividers = table.row_divider, table.column_divider
    QTest.mouseMove(table.viewport(), QPoint(80, 60))
    idle = [d.grab().toImage() for d in dividers]
    QTest.mouseMove(table.viewport(), QPoint(6, 6))
    assert all(d.grab().toImage() != before for d, before in zip(dividers, idle))
    QTest.mouseMove(table.viewport(), QPoint(80, 60))
    assert [d.grab().toImage() for d in dividers] == idle
    assert table.frozen == (0, 0)


def test_drag_adjust_cancel(desk):
    table = desk._table
    drag(table, True, 1)
    drag(table, False, 1)
    assert table.frozen == (1, 1)
    drag(table, True, 2, cancel=True)
    assert table.frozen == (1, 1)
    drag(table, False, 2)
    drag(table, True, 3)
    assert table.frozen == (3, 2)
    drag(table, False, 0)
    drag(table, True, 0)
    assert table.frozen == (0, 0)


def scroll(table, qapp):
    table.set_frozen(1, 1)
    qapp.processEvents()
    x = table.horizontalHeader().sectionPosition(3)
    y = table.verticalHeader().sectionPosition(5)
    table.horizontalScrollBar().setValue(x)
    table.verticalScrollBar().setValue(y)
    qapp.processEvents()
    return x, y


def test_shared_view_scroll_selection(desk, qapp):
    table = desk._table
    x, y = scroll(table, qapp)
    panes = table.panes
    for view in panes.views:
        assert view.model() is table.model()
        assert view.selectionModel() is table.selectionModel()
        assert view.pos() == QPoint()
    assert panes.left.verticalScrollBar().value() == y
    assert panes.top.horizontalScrollBar().value() == x
    assert panes.corner.horizontalScrollBar().value() == panes.corner.verticalScrollBar().value() == 0
    table.setColumnWidth(0, 86)
    table.setRowHeight(0, 44)
    qapp.processEvents()
    assert panes.left.width() == panes.column_header.width() == 86
    assert panes.top.height() == panes.row_header.height() == 44
    start = table.visualItemRect(table.item(0, 0)).center()
    end = table.visualItemRect(table.item(7, 5)).center()
    for position, row, column in ((QPoint(start.x(), end.y()), 7, 0), (QPoint(end.x(), start.y()), 0, 5)):
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=position)
        qapp.processEvents()
        assert (table.currentRow(), table.currentColumn()) == (row, column)
        assert (table.horizontalScrollBar().value(), table.verticalScrollBar().value()) == (x, y)
    QTest.mousePress(table.viewport(), Qt.LeftButton, pos=start)
    QTest.mouseMove(table.viewport(), end)
    QTest.mouseRelease(table.viewport(), Qt.LeftButton, pos=end)
    assert len(table.selectedItems()) == 48
    assert desk._summary.total.text() == "求和 16,920"
    assert all(view.currentIndex() == table.currentIndex() for view in panes.views)


def test_frozen_edit_and_navigation(desk, qapp):
    table = desk._table
    x, y = scroll(table, qapp)
    point = table.visualItemRect(table.item(0, 0)).center()
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=point)
    QTest.mouseDClick(table.viewport(), Qt.LeftButton, pos=point)
    qapp.processEvents()
    editor = desk.cell_editor()
    assert editor.geometry().contains(point)
    assert (table.horizontalScrollBar().value(), table.verticalScrollBar().value()) == (x, y)
    editor.setPlainText("首格")
    QTest.keyClick(editor, Qt.Key_Return)
    qapp.processEvents()
    assert desk._review.document.rows[0][0] == "首格"
    assert (table.currentRow(), table.currentColumn()) == (0, 1)
    assert table.verticalScrollBar().value() == y and table.horizontalScrollBar().value() == 0
    QTest.keyClick(desk.cell_editor(), Qt.Key_Escape)
    QTest.keyClick(table, Qt.Key_Down)
    assert (table.currentRow(), table.currentColumn()) == (1, 1)
    assert table.verticalScrollBar().value() == 0
    QTest.keyClick(table, Qt.Key_Left)
    assert table.currentColumn() == 0
    QTest.keyClick(table, Qt.Key_Tab)
    assert table.currentColumn() == 1
    QTest.keySequence(table, QKeySequence(QKeySequence.Undo))
    assert table.item(0, 0).text() == "0"


def test_covered_cell_requires_reveal_before_write(desk, qapp):
    table = desk._table
    table.set_frozen(1, 1)
    table.setCurrentCell(3, 1)
    qapp.processEvents()
    table.verticalScrollBar().setValue(table.verticalHeader().sectionPosition(3))
    QTest.keyClick(table, Qt.Key_Delete)
    assert table.item(3, 1).text() == "301"
    assert table.visualItemRect(table.item(3, 1)).top() == table.rowHeight(0)
    QTest.keyClick(table, Qt.Key_Delete)
    assert table.item(3, 1).text() == ""


def menu(widget, point, label):
    with patch.object(QMenu, "popup"):
        widget.customContextMenuRequested.emit(point)
    return next(action for action in widget.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1].actions() if action.text() == label)


@pytest.mark.parametrize("rows", [True, False])
def test_merge_delete_history(desk, rows, qapp):
    table = desk._table
    scroll(table, qapp)
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 1, 1), True)
    menu(table, QPoint(10, 10), "合并单元格").trigger()
    assert table.frozen == (2, 2)
    assert table.panes.corner.rowSpan(0, 0) == table.panes.corner.columnSpan(0, 0) == 2
    QTest.keySequence(table, QKeySequence(QKeySequence.Undo))
    assert table.frozen == (1, 1)
    QTest.keySequence(table, QKeySequence("Ctrl+Y"))
    assert table.frozen == (2, 2)
    header = table.panes.row_header if rows else table.panes.column_header
    menu(header, QPoint(10, 10), "删除该行" if rows else "删除该列").trigger()
    assert table.frozen == ((1, 2) if rows else (2, 1))
    shape = table.rowCount(), table.columnCount()
    assert shape == ((39, 16) if rows else (40, 15))
    QTest.keySequence(table, QKeySequence(QKeySequence.Undo))
    assert table.frozen == (2, 2)
    QTest.keySequence(table, QKeySequence("Ctrl+Y"))
    assert (table.rowCount(), table.columnCount()) == shape


def test_tabs_pages_and_xlsx(qapp, tmp_path):
    dialog = create_preview()
    dialog.show()
    qapp.processEvents()
    table = dialog._table
    first = dialog._current
    second = _TableState(first.rect, TableReview((), first.review.document.grid), first.suggestion, cell=(0, 0))
    dialog._state.tables.append(second)
    dialog._sync_tabs()
    drag(table, True, 1)
    drag(table, False, 1)
    dialog._select_table(1)
    assert table.frozen == (0, 0) and all(view.isHidden() for view in table.panes.views)
    drag(table, True, 2)
    dialog.show_page(1)
    assert table.frozen == (0, 0)
    dialog.show_page(0)
    assert table.frozen == (2, 0)
    dialog._select_table(0)
    assert table.frozen == (1, 1)
    path = tmp_path / "freeze.xlsx"
    with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
            patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
        settings.return_value.value.return_value = str(tmp_path)
        dialog._export_file()
    with ZipFile(path) as workbook:
        def pane(index):
            xml = ElementTree.fromstring(workbook.read(f"xl/worksheets/sheet{index}.xml"))
            return xml.find(".//{*}pane")
        assert pane(1).attrib == dict(xSplit="1", ySplit="1", topLeftCell="B2",
                                      activePane="bottomRight", state="frozen")
        assert pane(2).get("ySplit") == "2" and pane(2).get("xSplit") is None
        assert pane(3) is None
    dialog.close()


def test_resize_and_interrupted_drag(desk, qapp):
    table = desk._table
    table.set_frozen(1, 2)
    width = table.columnWidth(0)
    table.setColumnWidth(0, table.viewport().width() + 10)
    qapp.processEvents()
    assert table.frozen == (1, 0)
    assert table.panes.left.isHidden() and table.panes.corner.isHidden()
    table.setColumnWidth(0, width)
    qapp.processEvents()
    assert table.frozen == (1, 2)
    divider = table.row_divider
    point = divider.rect().center()
    QTest.mousePress(divider, Qt.LeftButton, pos=point)
    QTest.mouseMove(divider, point + QPoint(0, 64))
    assert divider.preview == 3
    desk._settle_table()
    QTest.mouseRelease(divider, Qt.LeftButton, pos=point)
    assert divider.preview is None and table.frozen == (1, 2)


def test_drag_cannot_split_merge(desk):
    table = desk._table
    table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 1, 1), True)
    desk._merge_selection()
    drag(table, True, 1)
    drag(table, False, 1)
    assert table.frozen == (2, 2)
    drag(table, True, 0)
    assert table.frozen == (0, 2)
    assert table.panes.left.isVisible()
    assert table.panes.top.isHidden() and table.panes.corner.isHidden()


@pytest.mark.parametrize("rows", [True, False])
def test_double_click_frozen_cell_over_editor(desk, qapp, rows):
    table = desk._table
    drag(table, rows, 1)
    body = table.item(3, 1) if rows else table.item(1, 3)
    frozen = table.item(0, 1) if rows else table.item(1, 0)

    def double_click(item):
        # 由窗口命中实际子控件。直接发给 viewport 会绕开被遮住的编辑器。
        point = table.viewport().mapTo(desk, table.visualItemRect(item).center())
        QTest.mouseDClick(desk.windowHandle(), Qt.LeftButton, pos=point)
        qapp.processEvents()

    double_click(body)
    editor = desk.cell_editor()
    assert editor.toPlainText() == body.text()
    if rows:
        table.verticalScrollBar().setValue(table.verticalHeader().sectionPosition(body.row()))
    else:
        table.horizontalScrollBar().setValue(table.horizontalHeader().sectionPosition(body.column()))
    qapp.processEvents()
    assert editor.geometry().contains(table.visualItemRect(frozen).center())
    double_click(frozen)
    qapp.clipboard().clear()
    QTest.keySequence(qapp.focusWidget(), QKeySequence(QKeySequence.Copy))
    assert qapp.clipboard().text() == frozen.text()
    assert table.currentItem() is frozen
    assert desk.cell_editor().toPlainText() == frozen.text()


def test_partly_covered_editor_hit_area(desk, qapp):
    table = desk._table
    table.set_frozen(1, 1)
    body = table.item(3, 3)
    table.setCurrentItem(body)
    table.editItem(body)
    qapp.processEvents()
    editor = desk.cell_editor()
    editor.setPlainText("保留草稿")
    width, height = table.columnWidth(0), table.rowHeight(0)
    table.horizontalScrollBar().setValue(table.horizontalHeader().sectionPosition(3) - width // 2)
    table.verticalScrollBar().setValue(table.verticalHeader().sectionPosition(3) - height // 2)
    qapp.processEvents()
    for dx, dy in ((-8, -8), (-8, 8), (8, -8), (8, 8)):
        point = QPoint(width + dx, height + dy)
        assert editor.geometry().contains(point)
        hit = desk.childAt(table.viewport().mapTo(desk, point))
        assert hit is (editor.viewport() if dx > 0 and dy > 0 else table.viewport())
    table.horizontalScrollBar().setValue(0)
    table.verticalScrollBar().setValue(0)
    qapp.processEvents()
    assert desk.cell_editor() is editor and editor.toPlainText() == "保留草稿"
    assert desk.childAt(editor.mapTo(desk, QPoint(8, 8))) is editor.viewport()


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("buttons", [False, True])
def test_paste_history_reveals_all_frozen_targets(desk, qapp, partial, buttons):
    table, review = desk._table, desk._review
    table.setCurrentCell(0, 0)
    table.set_frozen(1, 1)
    qapp.processEvents()
    original = review.document
    qapp.clipboard().setText("甲\t乙\n丙\t丁")

    def trigger(command):
        if buttons and command != QKeySequence.Paste:
            button = desk._undo_button if command == QKeySequence.Undo else desk._redo_button
            with patch.object(QMenu, "exec") as blocking:
                QTest.mouseClick(desk._grid_button, Qt.LeftButton)
                blocking.assert_not_called()
            qapp.processEvents()
            assert button.isVisible()
            QTest.mouseClick(button, Qt.LeftButton)
            desk.activateWindow()
            qapp.processEvents()
        else:
            QTest.keySequence(table, QKeySequence(command))

    try:
        for command in (QKeySequence.Paste, QKeySequence.Undo, "Ctrl+Y"):
            # 半格滚动时四个目标都在视口内，但 B1、A2 和 B2 与冻结层重叠。
            x = table.columnWidth(0) // 2 if partial else table.horizontalHeader().sectionPosition(3)
            y = table.rowHeight(0) // 2 if partial else table.verticalHeader().sectionPosition(5)
            table.horizontalScrollBar().setValue(x)
            table.verticalScrollBar().setValue(y)
            qapp.processEvents()
            assert table.horizontalScrollBar().value() and table.verticalScrollBar().value()
            before = review.document, len(review._undo), len(review._redo)
            trigger(command)
            qapp.processEvents()
            assert (review.document, len(review._undo), len(review._redo)) == before
            for r in range(2):
                for c in range(2):
                    rect = table.visualItemRect(table.item(r, c))
                    assert table.viewport().rect().contains(rect)
                    assert table.indexAt(rect.topLeft()) == table.model().index(r, c)
            trigger(command)
            if command == QKeySequence.Undo:
                assert review.document is original
            else:
                assert tuple(row[:2] for row in review.document.rows[:2]) == (("甲", "乙"), ("丙", "丁"))
    finally:
        qapp.clipboard().clear()


def test_paste_reveals_bottom_right_before_writing(desk, qapp):
    table, review = desk._table, desk._review
    last = table.indexAt(table.viewport().rect().bottomRight())
    r, c = last.row() - 1, last.column() - 1
    table.setCurrentCell(r, c)
    qapp.processEvents()
    assert table.viewport().rect().contains(table.visualItemRect(table.item(r, c)))
    assert not table.viewport().rect().contains(table.visualItemRect(table.item(r + 2, c + 2)))
    original = review.document
    qapp.clipboard().setText("1\t2\t3\n4\t5\t6\n7\t8\t9")
    try:
        QTest.keySequence(table, QKeySequence(QKeySequence.Paste))
        assert review.document is original and not review.can_undo
        assert table.viewport().rect().contains(table.visualItemRect(table.item(r + 2, c + 2)))
        QTest.keySequence(table, QKeySequence(QKeySequence.Paste))
        assert review.document.cell(r + 2, c + 2).text == "9"
    finally:
        qapp.clipboard().clear()


def history_prompt(desk, qapp, command):
    desk.activateWindow()
    desk._table.setFocus()
    qapp.processEvents()
    # 若退回同步弹窗，直接失败，不让离屏 CI 永久等待点击。
    with patch.object(MessageDialog, "exec", return_value=MessageDialog.Rejected) as blocking:
        QTest.keySequence(desk._table, QKeySequence(command))
        blocking.assert_not_called()
    prompt = qapp.activeModalWidget()
    assert isinstance(prompt, MessageDialog) and prompt.isVisible()
    return prompt


def test_oversized_paste_and_history_after_resize(desk, qapp):
    table, review = desk._table, desk._review
    original = review.document
    table.setCurrentCell(0, 0)
    qapp.clipboard().setText("\n".join(["甲\t乙"] * table.rowCount()))
    try:
        with patch("table.spatial.show_toast") as toast:
            QTest.keySequence(table, QKeySequence(QKeySequence.Paste))
            toast.assert_called_once()
        assert review.document is original and not review.can_undo
        qapp.clipboard().setText("甲\t乙")
        QTest.keySequence(table, QKeySequence(QKeySequence.Paste))
        edited = review.document
        assert edited.rows[0][:2] == ("甲", "乙")
        table.setColumnWidth(1, table.viewport().width())
        qapp.processEvents()
        prompt = history_prompt(desk, qapp, QKeySequence.Undo)
        assert review.document is edited
        QTest.keyClick(prompt, Qt.Key_Escape)
        assert review.document is edited and not review.can_redo
        for command, label, before, after in (
            (QKeySequence.Undo, "撤销", edited, original),
            ("Ctrl+Y", "重做", original, edited),
        ):
            prompt = history_prompt(desk, qapp, command)
            assert review.document is before
            button = next(b for b in prompt.findChildren(QPushButton) if b.text() == label)
            QTest.mouseClick(button, Qt.LeftButton)
            assert review.document is after
    finally:
        qapp.clipboard().clear()


def test_whole_column_history_confirmation_expires_on_edit(desk, qapp):
    table, review = desk._table, desk._review
    table.selectColumn(0)
    QTest.keyClick(table, Qt.Key_Delete)
    assert all(row[0] == "" for row in review.document.rows)
    prompt = history_prompt(desk, qapp, QKeySequence.Undo)
    desk._edit_cells([(0, 1, "新值")], manual=True)
    latest = review.document
    prompt.accept()
    assert review.document is latest and not review.can_redo
    assert review.document.rows[0][:2] == ("", "新值")
