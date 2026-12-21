"""Issue #206 回归：续表冲突结构化诊断、按需轻提示条与左右同页同步定位。"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage

from table import TableDialog, export
from table.analysis import TableResult
from table.continuation import ColumnMismatch, assess, format_conflict_summary
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import CellMerge, GridSpec, Rect, TableCell, TableDocument, Token
from table.pages import ImagePage


def _doc(*rows, merges=()):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)), merges)
    return TableDocument(grid, tuple(tuple(TableCell(v) for v in row) for row in rows))


def _apply(dialog, page, rows, *, rect=None):
    cols = len(rows[0])
    col_w = 150
    row_h = 40
    rect = rect or QRect(40, 120, col_w * cols, row_h * len(rows))
    grid = GridSpec(
        tuple(range(0, row_h * len(rows) + 1, row_h)),
        tuple(c * col_w for c in range(cols)) + (rect.width(),),
    )
    table_tokens = tuple(
        Token(
            value,
            1.0,
            Rect(c * col_w + 5, r * row_h + 5, (c + 1) * col_w - 5, r * row_h + 25),
        )
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    page_tokens = tuple(
        Token(
            value,
            1.0,
            Rect(rect.x() + c * col_w + 5, rect.y() + r * row_h + 5,
                 rect.x() + (c + 1) * col_w - 5, rect.y() + r * row_h + 25),
        )
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
    dialog.apply_analysis(page_tokens, [TableResult(rect, table_tokens, suggestion)], page=page, page_height=1000)


def _dialog(page_count=2):
    image = QImage(800, 1000, QImage.Format_RGB32)
    image.fill(0)
    return TableDialog([ImagePage(image.copy(), label=f"第 {i + 1} 页") for i in range(page_count)],
                       initial_mode="table")


# ---- 纯逻辑：结构化冲突详情与防错列红线 ----

def test_equal_width_single_column_mismatch():
    first = _doc(("项目", "期初", "调整", "期末余额"), ("A", "10", "0", "10"))
    page = _doc(("项目", "期初", "调整", "本期发生额"), ("B", "20", "0", "20"))
    alignment = assess(first, page)
    assert not alignment.columns
    assert not alignment.ambiguous
    assert alignment.mismatches == (ColumnMismatch(3, 3, "期末余额", "本期发生额"),)
    summary, detail = format_conflict_summary(alignment)
    assert "第 4 列" in summary and "期末余额" in summary and "本期发生额" in summary
    assert "上一页第 4 列：期末余额；本页第 4 列：本期发生额" == detail
    with pytest.raises(ValueError, match="第 4 列"):
        export.stack([first, page], True)


def test_equal_width_period_reorder_mismatches():
    first = _doc(("项目", "2024", "2025"), ("A", "100", "200"))
    page = _doc(("项目", "2025", "2024"), ("B", "300", "400"))
    alignment = assess(first, page)
    assert not alignment.ambiguous
    assert alignment.mismatches == (
        ColumnMismatch(1, 1, "2024", "2025"),
        ColumnMismatch(2, 2, "2025", "2024"),
    )
    summary, detail = format_conflict_summary(alignment)
    assert "第 2 列" in summary and "第 3 列" in summary
    assert "上一页第 2 列：2024；本页第 2 列：2025" in detail
    assert "上一页第 3 列：2025；本页第 3 列：2024" in detail
    with pytest.raises(ValueError, match="第 2、3 列表头"):
        export.stack([first, page], True)


@pytest.mark.parametrize("first, page, keyword", [
    (
        _doc(("项目", "期初", "期末"), ("A", "100", "200")),
        _doc(("项目", "期末", ""), ("B", "300", "400"), merges=(CellMerge(0, 1, 1, 3),)),
        "表头缺失",
    ),
    (
        _doc(("项目", "金额", ""), ("A", "100", "200"), merges=(CellMerge(0, 1, 1, 3),)),
        _doc(("项目", "期初", "期末"), ("B", "300", "400")),
        "表头缺失",
    ),
    (
        _doc(("项目", "期初", "期末"), ("A", "100", "200")),
        _doc(("项目", "期末", "期末"), ("B", "300", "400")),
        "重复",
    ),
    (
        _doc(("项目", "金额", "金额"), ("A", "100", "200")),
        _doc(("项目", "金额", "金额"), ("B", "300", "400")),
        "重复",
    ),
    (
        _doc(("项目", "期初", "期末"), ("A", "100", "200")),
        _doc(("项目", "期初", "期末", "备注"), ("B", "300", "400", "x")),
        "无法唯一匹配",
    ),
    (
        _doc(("项目", "期初", "期末"), ("A", "100", "200")),
        _doc(("项目", ""), ("B", "300")),
        "表头缺失",
    ),
    (
        _doc(("项目", "金额", ""), ("A", "100", "200"), merges=(CellMerge(0, 1, 1, 3),)),
        _doc(("项目", "金额"), ("B", "300")),
        "合并",
    ),
])
def test_ambiguous_conflict_never_fabricates_column_mapping(first, page, keyword):
    alignment = assess(first, page)
    assert alignment.conflict
    assert alignment.ambiguous
    assert alignment.mismatches == ()
    assert keyword in alignment.conflict
    summary, _ = format_conflict_summary(alignment)
    assert keyword in summary
    with pytest.raises(ValueError):
        export.stack([first, page], True)


def test_continuation_module_does_not_import_qtwidgets():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "table/continuation.py").read_text(encoding="utf-8")
    assert "QtWidgets" not in source


# ---- 工作台集成：轻提示条、精确列定位、左右同页同步翻页 ----

def test_workbench_conflict_banner_and_synced_location(qapp):
    dialog = _dialog(2)
    dialog.show()
    try:
        rows1 = (("项目", "期初", "调整", "期末余额"), ("A", "100", "0", "100"))
        rows2 = (("项目", "期初", "调整", "本期发生额"), ("B", "200", "0", "200"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, rows2)

        # 第 1 页无冲突：零占位隐藏。
        assert dialog._conflict_bar.isHidden()

        dialog.show_page(1)
        assert not dialog._current.joined
        assert dialog._conflict_bar.isHidden()
        assert len(dialog._sheets()) == 2

        # 用户主动点击“接上一页”被冲突拦截：按需展示轻提示条与两个精确列按钮。
        with patch("table.dialog.show_toast"):
            dialog._join.click()
        assert len(dialog._sheets()) == 2
        assert not dialog._conflict_bar.isHidden()
        assert "第 4 列" in dialog._conflict_text.text()
        assert "期末余额" in dialog._conflict_text.text()
        assert "本期发生额" in dialog._conflict_text.text()
        assert not dialog._locate_current_btn.isHidden()
        assert not dialog._locate_prev_btn.isHidden()
        assert dialog._locate_current_btn.text() == "定位本页第 4 列"
        assert dialog._locate_prev_btn.text() == "查看上一页第 4 列"

        # 放大左图并滚到最左侧，点击“定位本页第 4 列”应同步高亮表头并滚出原图第 4 列。
        dialog.space.set_scale(3.0, QPoint(0, 0))
        dialog._area.horizontalScrollBar().setValue(0)
        qapp.processEvents()
        dialog._locate_current_btn.click()
        assert dialog._index == 1
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (0, 3)
        assert dialog._canvas._selected == {(0, 3)}
        assert dialog._area.horizontalScrollBar().value() > 0

        # 点击“查看上一页第 4 列”：左右原图与表格同步翻回第 1 页并定位第 4 列，不制造错页状态。
        dialog._locate_prev_btn.click()
        assert dialog._index == 0
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (0, 3)
        assert dialog._canvas._selected == {(0, 3)}
        assert dialog._conflict_bar.isHidden()
        assert dialog._table.item(0, 3).text() == "期末余额"

        # 翻回第 2 页轻提示条自动恢复；点击关闭后不打扰，重新勾选“接上一页”再提示。
        dialog.show_page(1)
        assert not dialog._conflict_bar.isHidden()
        dialog._conflict_close.click()
        assert dialog._conflict_bar.isHidden()
        dialog.show_page(0)
        dialog.show_page(1)
        assert dialog._conflict_bar.isHidden()
        with patch("table.dialog.show_toast"):
            dialog._join.click()  # off
            dialog._join.click()  # on again
        assert not dialog._conflict_bar.isHidden()

        # 修正本页表头使其一致后，轻提示条自动消失且接续生效。
        dialog._table.item(0, 3).setText("期末余额")
        assert dialog._conflict_bar.isHidden()
        assert len(dialog._sheets()) == 1
    finally:
        dialog.close()


def test_workbench_ambiguous_conflict_hides_column_buttons(qapp):
    dialog = _dialog(2)
    dialog.show()
    try:
        rows1 = (("项目", "期初", "期末"), ("A", "100", "200"))
        rows2 = (("项目", "期末", "期末"), ("B", "300", "400"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, rows2)
        dialog.show_page(1)
        with patch("table.dialog.show_toast"):
            dialog._join.click()
        assert not dialog._conflict_bar.isHidden()
        assert "无法唯一匹配" in dialog._conflict_text.text()
        assert dialog._locate_current_btn.isHidden()
        assert dialog._locate_prev_btn.isHidden()
        assert len(dialog._sheets()) == 2
    finally:
        dialog.close()


def test_workbench_three_page_conflict_jumps_to_anchor_page(qapp):
    dialog = _dialog(3)
    dialog.show()
    try:
        rows1 = (("项目", "期初", "期末余额"), ("A", "100", "200"))
        rows2 = (("项目", "期初", "期末余额"), ("B", "200", "300"))
        rows3 = (("项目", "期初", "本期发生额"), ("C", "300", "400"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, rows2)
        _apply(dialog, 2, rows3)
        dialog.show_page(2)
        with patch("table.dialog.show_toast"):
            dialog._join.click()
        assert not dialog._conflict_bar.isHidden()
        assert "第 1 页" in dialog._locate_prev_btn.text()
        dialog._locate_prev_btn.click()
        assert dialog._index == 0
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (0, 2)
        assert dialog._canvas._selected == {(0, 2)}
    finally:
        dialog.close()
