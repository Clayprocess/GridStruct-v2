"""选中即汇总：数值口径、真实选区与剪贴板。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest

from styles import tokens as T
from table.model import CellMerge
from table.summary import Summary, summarize
from tools.check_table_clipboard import merged_dialog


@pytest.mark.parametrize(("values", "expected"), [
    (["0.1", "0.2"], Summary(2, "0.3", "0.15")),
    (["123456789012345678901234567890.01", "-123456789012345678901234567890"], Summary(2, "0.01", "0.01")),
    (["(1,234.50)", "¥1,230.00", "+￥ 4", "$-2", "€3", "£ 5.50"], Summary(6, "6.00", "1.00")),
    (["金额", "001234", "2026-12-16", "", "1,23", "0,123", "(-2)", "3元", "¥2%", "0", "−.50"],
     Summary(2, "-0.50", "-0.25")),
    (["12.5%", "12%", "12%", "12%"], Summary(4, "48.5%", "12.13%")),
    (["12.5%", "12", "日期"], Summary(2)),
    (["00123", "12", "日期"], None),
    ([], None),
])
def test_summary(values, expected):
    assert summarize(values) == expected


def test_selection_summary(qapp, light_theme):
    dialog = merged_dialog(qapp, (("18,400.00", "", "50"), ("", "", "日期")), (CellMerge(0, 0, 2, 2),))
    table = dialog._table
    bar = dialog._summary
    try:
        assert not bar.isVisible()
        table.setCurrentCell(0, 2)
        table.selectAll()
        qapp.processEvents()
        assert bar.isVisible() and bar.count.text() == "计数 2 ·"
        assert bar.total.text() == "求和 18,450.00" and bar.average.text() == "· 均值 9,225.00"
        assert bar.total.toolTip().startswith("点击复制求和结果")
        assert bar.average.isVisible() or bar.average.text() in bar.total.toolTip()
        with patch("table.workbench.show_toast") as toast:
            QTest.mouseClick(bar.total, Qt.LeftButton)
            assert qapp.clipboard().text() == "18450.00"
            toast.assert_called_once_with("已复制求和：18,450.00")
        table.editItem(table.item(0, 2))
        qapp.processEvents()
        dialog.cell_editor().setPlainText("60")
        dialog._commit_editor()
        assert bar.isVisible() and bar.total.text() == "求和 18,460.00"
        dialog._undo()
        assert bar.isVisible() and bar.total.text() == "求和 18,450.00"
        dialog._redo()
        assert bar.isVisible() and bar.total.text() == "求和 18,460.00"
        table.item(0, 2).setText("60%")
        assert bar.count.text() == "计数 2" and not bar.total.isVisible() and not bar.average.isVisible()
        table.item(0, 2).setText("备注")
        assert not bar.isVisible()
        dialog._undo()
        assert bar.isVisible()
        table.setCurrentCell(0, 0)
        assert not bar.isVisible()
        table.selectAll()
        assert bar.isVisible()
        table.clearSelection()
        assert not bar.isVisible()
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_column_crossing_merged_cell(qapp):
    dialog = merged_dialog(qapp, (("100", ""), ("", ""), ("日期", "20")), (CellMerge(0, 0, 2, 2),))
    try:
        # 第 3 行「日期」被 table/excel.py 判为表头，第 1 列按文本导出，合并格 100 不参与求和。
        dialog._table.selectColumn(1)
        qapp.processEvents()
        assert not dialog._summary.isVisible()
    finally:
        dialog.close()
    dialog = merged_dialog(qapp, (("100", ""), ("", ""), ("备注", "20")), (CellMerge(0, 0, 2, 2),))
    try:
        dialog._table.selectColumn(1)
        qapp.processEvents()
        assert dialog._summary.isVisible() and dialog._summary.total.text() == "求和 120"
    finally:
        dialog.close()


def test_copy_percent_and_long_amount(qapp):
    dialog = merged_dialog(qapp, (("12.5%", "36%"),), ())
    bar = dialog._summary
    try:
        dialog.resize(760, 500)
        dialog._table.selectAll()
        qapp.processEvents()
        with patch("table.workbench.show_toast"):
            QTest.mouseClick(bar.total, Qt.LeftButton)
            assert qapp.clipboard().text() == "48.5%"
            # 超过 Excel 15 位精度上限的长整数按文本排除，不与数值混算。
            dialog._table.item(0, 0).setText("1" + "0" * 40)
            dialog._table.item(0, 1).setText("1")
            qapp.processEvents()
            assert not bar.isVisible()
            # 15 位以内的合法长金额仍可汇总、省略并复制准确值。
            dialog.resize(420, 500)
            # 主题和平台会改变窗口最小宽度。直接限定汇总栏，确保长金额确实放不下。
            bar.setMaximumWidth(bar.total.fontMetrics().horizontalAdvance("求和 1,000,000"))
            dialog._table.item(0, 0).setText("1" + "0" * 12 + ".00")
            dialog._table.item(0, 1).setText("1")
            qapp.processEvents()
            assert "…" in bar.total.text() and bar.average.text() in bar.total.toolTip()
            assert "1,000,000,000,001.00" in bar.total.toolTip()
            QTest.mouseClick(bar.total, Qt.LeftButton)
            assert qapp.clipboard().text() == "1" + "0" * 11 + "1.00"
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_summary_wide_glyphs(qapp):
    dialog = merged_dialog(qapp, (("18,400.00", "50"),), ())
    bar = dialog._summary
    try:
        dialog.resize(760, 500)
        qapp.processEvents()
        for widget in (bar.count, bar.total, bar.average):
            font = widget.font()
            font.setPixelSize(T.FONT_SM)
            font.setLetterSpacing(QFont.AbsoluteSpacing, 4)
            widget.setFont(font)
        dialog._table.selectAll()
        qapp.processEvents()
        # 相同字距在不同平台占宽不同，窄窗只在求和单独放不下时才允许省略。
        total = "求和 18,450.00"
        if bar.total.fontMetrics().horizontalAdvance(total) + 2 * T.SPACE_1 <= bar.width():
            assert bar.total.text() == total
        else:
            assert "…" in bar.total.text() and total in bar.total.toolTip()
        assert bar.average.text() == "· 均值 9,225.00"
        assert not bar.average.isVisible() and bar.average.text() in bar.total.toolTip()
        assert bar.total.isVisible() and bar.rect().contains(bar.total.geometry())
        assert bar.count.text() in bar.total.toolTip()
        assert bar.height() == T.WORKBENCH_PILL_HEIGHT and bar.y() == dialog._copy_button.y()
        with patch("table.workbench.show_toast"):
            QTest.mouseClick(bar.total, Qt.LeftButton)
            assert qapp.clipboard().text() == "18450.00"
        dialog.resize(1600, 900)
        qapp.processEvents()
        assert bar.total.text() == total
        for widget in (bar.count, bar.total, bar.average):
            assert widget.isVisible() and bar.rect().contains(widget.geometry())
            assert widget.width() >= widget.sizeHint().width()
        assert bar.total.toolTip() == "点击复制求和结果"
        assert bar.average.y() == bar.total.y()
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_amount_preview_locks_summary_until_cancel_or_apply(qapp):
    dialog = merged_dialog(qapp, (("10", "20", "1.234,50"),), ())
    bar = dialog._summary
    clipboard = qapp.clipboard()
    try:
        dialog.resize(dialog.minimumSize())
        dialog._table.selectAll()
        qapp.processEvents()
        assert bar.isVisible() and bar.total.text() == "求和 30"
        with patch("table.workbench.show_toast") as toast:
            for action, count, total in ((dialog._amount_cancel, 2, "30"),
                                         (dialog._amount_apply, 3, "1,264.50")):
                clipboard.setText("保留原剪贴板")
                QTest.mouseClick(dialog._amount_button, Qt.LeftButton)
                qapp.processEvents()
                assert action.isVisible() and action.isEnabled()
                assert not dialog._mode_bar.isVisible()
                assert dialog._amount_summary.geometry().right() < dialog._amount_apply.x()
                assert dialog._amount_apply.geometry().right() < dialog._amount_cancel.x()
                assert dialog._amount_cancel.geometry().right() < dialog._amount_preview_group.width()
                bar.total.click()
                assert clipboard.text() == "保留原剪贴板"
                assert not bar.isVisible() and not bar.isEnabled() and not bar.total.isEnabled()
                toast.assert_not_called()
                QTest.mouseClick(action, Qt.LeftButton)
                qapp.processEvents()
                assert bar.isVisible() and bar.total.isEnabled()
                assert bar.count.text() == f"计数 {count} ·" and bar.total.text() == f"求和 {total}"
                QTest.mouseClick(bar.total, Qt.LeftButton)
                assert clipboard.text() == total.replace(",", "")
                toast.reset_mock()
    finally:
        clipboard.clear()
        dialog.close()
