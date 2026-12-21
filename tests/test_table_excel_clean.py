"""Excel 清洗只改选区，并沿用表格校对的历史和投影。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QMenu

from table import build_page_layout
from table.amounts import clean_excel_amount
from table.document import page_text
from tools.check_table_clipboard import merged_dialog


@pytest.mark.parametrize("raw, expected", [
    ("(1,234.50)", "-1234.50"), ("（1,234.50）", "-1234.50"),
    ("(¥ 1,234.50)", "-1234.50"), ("1 234.50", "1234.50"), ("1, 234.50", "1234.50"),
    ("  ￥ 1\u202f234\xa0567.00 ", "1234567.00"), ("$-0.50", "-0.50"),
    ("1, 234, 567.89", "1234567.89"), ("(¥2026.12)", "-2026.12"),
    ("（2026.01 USD）", "-2026.01"), ("(2026.13)", "-2026.13"),
    ("− EUR 123", "-123"), ("（ 1 234 HKD ）", "-1234"),
])
def test_excel_amount(raw, expected):
    assert clean_excel_amount(raw) == expected
    assert clean_excel_amount(expected) == expected


@pytest.mark.parametrize("currency", ["¥", "￥", "$", "€", "£", "RMB", "CNY", "USD", "HKD", "EUR"])
def test_currency(currency):
    assert clean_excel_amount(currency + " 1,234") == "1234"
    assert clean_excel_amount("1 234 " + currency) == "1234"


@pytest.mark.parametrize("raw", [
    "", "  ", "001234", "USD 001234", "(0 123)", "2026-12-16", "2026/12/16", "2026 12 16",
    "123 456 789 012", "编号 1 234", "预算 (1,234.50)", "=SUM(A1)", "10%", "12 34", "1,23",
    "1,234", "(1.234)", "（12,345）", "1 234,567", "1,234 567", "€ 1\u202f234,567", "(1 234,567.89)", "1 234,56",
    "（2026.12）", "(1900.01)", "(2099.12)", "（ 2026.5 ）", "(2026.12.16)",
    "(-123)", "(123）", "USD 1 EUR", "1.234,50", "1\n234", "USD +−2", "1 234 元",
])
def test_preserve_original(raw):
    assert clean_excel_amount(raw) == raw


def menu_action(table, column):
    point = table.visualItemRect(table.item(0, column)).center()
    with patch.object(QMenu, "popup"):
        table.customContextMenuRequested.emit(point)
    return table.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)[-1].actions()[0]


def test_clean_selection_history_and_copy(qapp):
    rows = (("USD 1 234.50", "（34.50）"), ("$20", "001234"))
    dialog = merged_dialog(qapp, rows, ())
    table = dialog._table
    try:
        # 这里验证可见选区的一步撤销，不依赖离屏平台的默认窗口和字体宽度。
        dialog.resize(1200, 720)
        for c in range(2):
            table.setColumnWidth(c, 180)
        qapp.processEvents()
        assert all(table.viewport().rect().contains(table.visualItemRect(table.item(0, c))) for c in range(2))
        table.selectRow(0)
        review = dialog._review
        original = review.document
        with patch("table.dialog.show_toast") as toast:
            menu_action(table, 1).trigger()
            toast.assert_called_once_with("已清洗 2 处可计算数值")
            menu_action(table, 0).trigger()
            toast.assert_called_with("选区无需清洗")
        assert dialog._summary.total.text() == "求和 1,200.00"
        assert review.document.rows[1] == rows[1]
        layout = build_page_layout(dialog.pages[0], (180, 180), (), (review,))
        assert page_text(layout).startswith("1234.50\t-34.50")
        table.copy_selection()
        assert qapp.clipboard().text().strip() == "1234.50\t-34.50"
        assert "mso-number-format" not in qapp.clipboard().mimeData().html()
        QTest.keySequence(table, QKeySequence(QKeySequence.Undo))
        assert review.document == original and not review.can_undo
        # 清洗前这两格按 Excel 规则本身就可计算（USD 1 234.50 / （34.50）），撤销后仍保持同一口径。
        assert dialog._summary.isVisible() and dialog._summary.total.text() == "求和 1,200.00"
        QTest.keySequence(table, QKeySequence("Ctrl+Y"))
        assert dialog._summary.isVisible() and dialog._summary.total.text() == "求和 1,200.00"
        assert table.item(0, 1).text() == "-34.50"
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_single_cell_and_locks(qapp):
    dialog = merged_dialog(qapp, (("$10", "$20"),), ())
    table = dialog._table
    try:
        table.setCurrentCell(0, 0)
        with patch("table.dialog.show_toast"):
            menu_action(table, 1).trigger()
        assert dialog._review.document.rows[0] == ("$10", "20")
        table.selectAll()
        dialog._preview_amounts()
        assert not menu_action(table, 0).isEnabled()
        dialog._cancel_amounts()
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        assert not menu_action(table, 0).isEnabled()
    finally:
        dialog.close()
