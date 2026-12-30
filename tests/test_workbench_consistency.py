"""工作台跨入口的真实选区、剪贴板与异常定位。"""

from dataclasses import replace
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu, QStyledItemDelegate, QStyleOptionViewItem, QTableWidgetSelectionRange

from table.model import CellMerge
from table.validation import Finding, Kind, Severity
from table.reference import TableReference
from tools.check_table_clipboard import merged_dialog


@pytest.fixture
def desk(qapp):
    opened = []

    def create(rows, merges=()):
        dialog = merged_dialog(qapp, rows, merges)
        opened.append(dialog)
        return dialog

    yield create
    for dialog in opened:
        dialog.close()
    qapp.clipboard().clear()


def select(table, top, bottom, right):
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(top, 0, bottom, right), True)


def action(table, row, label):
    with patch.object(QMenu, "popup"):
        table.customContextMenuRequested.emit(table.visualItemRect(table.item(row, 0)).center())
    menu = table.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1]
    return next(a for a in menu.actions() if a.text() == label)


def test_translated_range_and_whole_table(qapp, desk):
    dialog = desk((("编号", "金额"), ("123", "=1+1"), ("001234567890123456", "10"), ("合并", "")),
                  (CellMerge(3, 0, 4, 2),))
    with patch.object(TableReference, "_start"):
        dialog._translate_table()
    panel = dialog.space.panel
    output = panel.output
    for item, text in zip(output.entries, ("Key", "Value", "123", "=1+1", "001234567890123456", "10", "Merged"), strict=True):
        item.setText(text)
    panel.copy.setEnabled(True)
    output.setFocus()
    select(output, 1, 2, 1)
    QTest.keySequence(output, QKeySequence(QKeySequence.Copy))
    expected = ["123\t'=1+1", "001234567890123456\t10"]
    for whole in (False, True):
        if whole:
            panel.copy.click()
        mime = qapp.clipboard().mimeData()
        assert mime.hasText() and mime.hasHtml()
        assert mime.text().splitlines() == (["Key\tValue", *expected, "Merged\t"] if whole else expected)
        for value in ("123", "=1+1", "001234567890123456"):
            assert rf'''mso-number-format:'\@'">{value}</td>''' in mime.html()
        assert ('colspan="2"' in mime.html()) == whole
    select(output, 3, 3, 1)
    with patch.object(QMenu, "popup"):
        output.customContextMenuRequested.emit(output.visualItemRect(output.item(3, 0)).center())
    menu = output.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1]
    menu.actions()[0].trigger()
    assert qapp.clipboard().text() == "Merged\t\r\n"
    assert 'colspan="2"' in qapp.clipboard().mimeData().html()
    assert dialog._review.document.rows[0] == ("编号", "金额")


@pytest.mark.parametrize("column", [True, False], ids=["column-header", "covered-cell-menu"])
def test_translated_merge_from_covered_range(qapp, desk, column):
    number = "001234567890123456"
    merge = CellMerge(1, 1, 2 if column else 3, 3)
    dialog = desk((("甲", "乙", "丙"), ("丁", number, ""), ("庚", "辛" if column else "", "壬" if column else "")),
                  (merge,))
    with patch.object(TableReference, "_start"):
        dialog._translate_table()
    output = dialog.space.panel.output
    values = ("A", "B", "C", "D", number, "G", "H", "I") if column else ("A", "B", "C", "D", number, "G")
    for item, value in zip(output.entries, values, strict=True):
        item.setText(value)
    output.setFocus()
    output.clearSelection()
    if column:
        output.selectColumn(2)
        QTest.keySequence(output, QKeySequence(QKeySequence.Copy))
    else:
        output.setRangeSelected(QTableWidgetSelectionRange(2, 2, 2, 2), True)
        with patch.object(QMenu, "popup"):
            output.customContextMenuRequested.emit(output.visualItemRect(output.item(1, 1)).center())
        menu = output.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1]
        copy, = menu.actions()
        assert copy.isEnabled()
        copy.trigger()
    mime = qapp.clipboard().mimeData()
    assert mime.text().splitlines() == (["\tC", number + "\t", "\tI"] if column else [number + "\t", "\t"])
    assert 'colspan="2"' in mime.html()
    assert ('rowspan="2"' in mime.html()) == (not column)
    assert rf'''mso-number-format:'\@'">{number}</td>''' in mime.html()


def test_clean_and_fill_use_real_menu(desk):
    dialog = desk((("字段", "金额", "编号"), ("1 200", "(1,200.50)", "1 200"), ("甲", "50", "123456789012345678")))
    table = dialog._table
    dialog._set_export_type([(1, 0)], "text")
    select(table, 1, 2, 2)
    before = dialog._review.document
    action(table, 1, "清洗选区为 Excel 可计算数值").trigger()
    assert dialog._review.document.rows[1:] == (("1 200", "-1200.50", "1 200"), before.rows[2])
    dialog._undo()
    assert dialog._review.document == before
    assert table.horizontalHeader().toolTip() == "双击边线适宽 · 右键管理列"
    select(table, 1, 2, 2)
    next(a for a in dialog._amount_caret.menu().actions() if a.text() == "清洗为 Excel 数值").trigger()
    assert dialog._review.document.rows[1] == ("1 200", "-1200.50", "1 200")
    dialog._undo()
    assert dialog._review.document == before
    select(table, 1, 2, 2)
    action(table, 1, "向下填充\tCtrl+D").trigger()
    assert dialog._review.document.rows[2] == before.rows[1]
    dialog._undo()
    assert dialog._review.document == before


def test_large_font_narrow_summary_with_mismatches(qapp, desk):
    dialog = desk((("A", "10", "1"), ("B", "20", "2"), ("合计", "31", "3")))
    dialog.resize(738, 550)
    for widget in (dialog, dialog._summary.total, dialog._copy_button, dialog._export, dialog._mismatch):
        font = widget.font()
        font.setPixelSize(18)
        widget.setFont(font)
    qapp.processEvents()
    dialog.space.arrange()
    qapp.processEvents()
    assert dialog._mismatch.isVisible()
    table = dialog._table
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(0, 1, 2, 2), True)
    QTest.keyClick(table, Qt.Key_D, Qt.ControlModifier)
    bar = dialog._summary
    assert bar.total.text() == "求和 33"
    qapp.processEvents()
    assert bar.total.isVisible() and bar.total.text() == "求和 33"
    assert bar.rect().contains(bar.total.geometry()) and bar.total.width() >= bar.total.sizeHint().width()
    QTest.mouseClick(bar.total, Qt.LeftButton)
    assert qapp.clipboard().text() == "33"
    table.clearSelection()
    qapp.processEvents()
    assert dialog._mismatch.isVisible() and dialog._mismatch.text() == "合计不符 2 · F8"


def test_document_status_and_narrow_cell(desk):
    dialog = desk((("项目", "金额"), ("合计", "31")))
    dialog.pages[0].results = ()
    dialog._state.tokens = ()
    dialog.set_mode("text")
    pane = dialog.text_pane
    page = pane.layout_page
    pane.refresh(replace(page, pending_regions=("pending",)))
    status = pane.status
    assert status.minimumWidth() == status.fontMetrics().horizontalAdvance("待核")
    assert "未纳入文档" in status.toolTip() == status.text()
    pane.refresh(page)
    assert not status.toolTip() and status.minimumWidth() == 0

    view, = pane.body.views
    index = view.model().index(0, 0)
    option = QStyleOptionViewItem()
    for width in (0, 1):
        option.rect.setWidth(width)
        if width:
            option.widget = view
        assert view.itemDelegate().sizeHint(option, index) == QStyledItemDelegate().sizeHint(option, index)


def test_document_warning_copy_and_jump(qapp, desk):
    dialog = desk((("项目", "金额"), ("=1+1", "10"), ("001234567890123456", "20"), ("合计", "31")))
    dialog.pages[0].results = ()
    dialog._state.tokens = ()
    dialog.set_mode("text")
    pane = dialog.text_pane
    view, = pane.body.views
    assert view.warning.isVisible() and view.warning.text() == "合计不符 1"
    assert "差额 +1" in view.warning.toolTip()
    pane._copy.click()
    mime = qapp.clipboard().mimeData()
    assert "'=1+1\t10" in mime.text() and r"mso-number-format:'\@'" in mime.html()
    view.warning.click()
    qapp.processEvents()
    assert dialog.mode == "table" and dialog._table.currentItem() is dialog._table.item(3, 1)
    assert dialog._mismatch.isVisible() and dialog._mismatch.text() == "合计不符 1 · F8"
    assert "差额 +1" in dialog._mismatch.toolTip() and dialog._pending.isHidden()
    for width in (800, 1400):
        dialog.resize(width, 650)
        qapp.processEvents()
        dialog.space.arrange()
        qapp.processEvents()
        assert dialog._mismatch.isVisible() and dialog._mismatch.width() >= dialog._mismatch.sizeHint().width()
    dialog._table.item(3, 1).setText("30")
    assert dialog._mismatch.isHidden()
    dialog.set_mode("text")
    assert dialog.text_pane.body.views[0].warning.isHidden()


@pytest.mark.parametrize("width", [738, 1400])
def test_click_mismatch_cycles_only_incorrect_totals(qapp, desk, width):
    dialog = desk((("甲", "10", "20", "30"), ("乙", "", "2", "3"), ("合计", "11", "25", "34")))
    dialog.resize(width, 560)
    qapp.processEvents()
    table = dialog._table
    table.setCurrentCell(0, 0)
    assert "无法完整验算" in table.item(2, 1).toolTip()
    assert dialog._mismatch.isVisible() and dialog._mismatch.text() == "合计不符 2 · F8"
    for column in (2, 3, 2):
        QTest.mouseClick(dialog._mismatch, Qt.LeftButton)
        assert table.currentItem() is table.item(2, column)
        assert table.selectedItems() == [table.item(2, column)]
        assert dialog._canvas._selected == {(2, column)}
    table.item(2, 2).setText("22")
    QTest.mouseClick(dialog._mismatch, Qt.LeftButton)
    assert table.currentItem() is table.item(2, 3)
    table.item(2, 3).setText("33")
    assert dialog._mismatch.isHidden() and dialog._pending.text() == "待核对 1 处"
    QTest.keyClick(table, Qt.Key_F8)
    assert table.currentItem() is table.item(2, 1)


def test_finance_tip_follows_findings(desk):
    dialog = desk((("项目", "金额"), ("VAT", "250 bps"), ("普通项", "10")))
    table = dialog._table
    assert "增值税" in table.item(1, 0).toolTip()
    assert not table.item(2, 0).toolTip()
    assert "2.50%" in table.item(1, 1).toolTip()
    finding = Finding(Kind.LOW_CONFIDENCE, Severity.WARNING, (1, 1), "低置信度")
    table.set_review_cell(1, 1, dialog._review.document.cell(1, 1), False, (finding,))
    tip = table.item(1, 1).toolTip()
    assert tip.index("低置信度") < tip.index("2.50%")
