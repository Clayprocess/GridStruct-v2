"""Issue #204 回归：自动识别跨页续表、两道硬否决阀、页眉页脚过滤与三态记忆。"""

from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from table import TableDialog, export
from table.analysis import TableResult
from table.continuation import PageContext, ends_with_grand_total, should_auto_join
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import GridSpec, Rect, TableCell, TableDocument, Token
from table.pages import ImagePage


def _doc(*rows):
    grid = GridSpec(tuple(range(len(rows) + 1)), tuple(range(len(rows[0]) + 1)))
    return TableDocument(grid, tuple(tuple(TableCell(v) for v in row) for row in rows))


def _tok(text, left, top, right=None, bottom=None, score=1.0):
    return Token(text, score, Rect(left, top, left + 180 if right is None else right, top + 20 if bottom is None else bottom))


def _ctx(rows, tokens=(), rect=Rect(40, 200, 440, 600), page_height=1000):
    return PageContext(_doc(*rows), tuple(tokens), rect, page_height)


def _apply(dialog, page, rows, *, rect=None, extra_tokens=(), page_height=1000, low_cells=()):
    rect = rect or QRect(40, 200, 400, 40 * len(rows))
    cols = len(rows[0])
    col_w = rect.width() // cols
    grid = GridSpec(
        tuple(range(0, 40 * len(rows) + 1, 40)),
        tuple(c * col_w for c in range(cols)) + (rect.width(),),
    )
    table_tokens = tuple(
        Token(
            value,
            0.5 if (r, c) in low_cells else 1.0,
            Rect(c * col_w + 5, r * 40 + 5, (c + 1) * col_w - 5, r * 40 + 25),
        )
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    page_tokens = tuple(
        Token(
            value,
            0.5 if (r, c) in low_cells else 1.0,
            Rect(rect.x() + c * col_w + 5, rect.y() + r * 40 + 5,
                 rect.x() + (c + 1) * col_w - 5, rect.y() + r * 40 + 25),
        )
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
    dialog.apply_analysis(tuple(extra_tokens) + page_tokens, [TableResult(rect, table_tokens, suggestion)],
                          page=page, page_height=page_height)


def _dialog(page_count=2):
    image = QImage(500, 1000, QImage.Format_RGB32)
    image.fill(0)
    return TableDialog([ImagePage(image.copy(), label=f"第 {i + 1} 页") for i in range(page_count)],
                       initial_mode="table")


# ---- 纯函数：硬否决阀 A（表尾总计/合计 vs 分页过渡行） ----

@pytest.mark.parametrize("tail", ["合计", "总计", "合  计", "合计：", "本月合计", "Total", "Grand Total:"])
def test_veto_valve_a_blocks_grand_total(tail):
    first = _ctx((("项目", "金额"), ("甲", "100"), (tail, "100")))
    second = _ctx((("项目", "金额"), ("乙", "200")))
    assert ends_with_grand_total(first.document)
    assert not should_auto_join(first.document, first, second)


@pytest.mark.parametrize("tail", ["小计", "本页小计", "当页小计", "承前页", "过次页", "接上页", "转下页", "Subtotal"])
def test_veto_valve_a_allows_transition_rows(tail):
    first = _ctx((("项目", "金额"), ("甲", "100"), (tail, "100")))
    second = _ctx((("项目", "金额"), ("乙", "200")))
    assert not ends_with_grand_total(first.document)
    assert should_auto_join(first.document, first, second)


def test_veto_valve_a_ignores_non_trailing_total():
    first = _ctx((("项目", "金额"), ("合计", "100"), ("丙", "50")))
    second = _ctx((("项目", "金额"), ("丁", "60")))
    assert not ends_with_grand_total(first.document)
    assert should_auto_join(first.document, first, second)


# ---- 纯函数：硬否决阀 B（新独立表标题 + 页眉页脚过滤） ----

@pytest.mark.parametrize("prev_title, cur_title, expected", [
    ("附注五、应收账款", "附注六、其他应收款", False),
    ("附注五、应收账款", "附注六、其他应收款（续）", False),
    ("", "B公司明细表", False),
    ("附注五、应收账款", "附注五、应收账款", True),
    ("附注五、应收账款", "附注五、应收账款（续）", True),
    ("附注五、应收账款", "附注五、应收账款 续表", True),
    ("附注五、应收账款", "续表", True),
    ("", "（续）", True),
    ("", "承前页", True),
    ("", "单位：元", True),
    ("", "币种：人民币", True),
    ("", "2025-12-21", True),
    ("", "打印时间：2025-12-21 14:30", True),
    ("", "第 2 页 / 共 10 页", True),
])
def test_veto_valve_b_title_and_metadata(prev_title, cur_title, expected):
    p1_tokens = [_tok(prev_title, 40, 160, 300, 180)] if prev_title else []
    p2_tokens = [_tok(cur_title, 40, 160, 300, 180)] if cur_title else []
    rows1 = (("项目", "金额"), ("甲", "100"))
    rows2 = (("项目", "金额"), ("乙", "200"))
    first = _ctx(rows1, p1_tokens)
    second = _ctx(rows2, p2_tokens)
    assert should_auto_join(first.document, first, second) is expected


def test_veto_valve_b_filters_cross_page_header_and_footer():
    rows1 = (("项目", "金额"), ("甲", "100"))
    rows2 = (("项目", "金额"), ("乙", "200"))
    # 页眉（上 12%）和页脚（下 12%）位置接近、文字相同或数字归一化后相同，应全部忽略。
    p1_tokens = [
        _tok("示例公司财务报表", 40, 40, 300, 60),
        _tok("第 1 页", 200, 80, 280, 100),
        _tok("Page 1 of 10", 200, 920, 340, 940),
    ]
    p2_tokens = [
        _tok("示例公司财务报表", 40, 42, 300, 62),
        _tok("第 2 页", 200, 82, 280, 102),
        _tok("Page 2 of 10", 200, 922, 340, 942),
        _tok("单位：元", 40, 170, 160, 190),
    ]
    first = _ctx(rows1, p1_tokens, rect=Rect(40, 200, 440, 600), page_height=1000)
    second = _ctx(rows2, p2_tokens, rect=Rect(40, 200, 440, 600), page_height=1000)
    assert should_auto_join(first.document, first, second)


def test_veto_valve_b_ignores_far_above_paragraph():
    rows1 = (("项目", "金额"), ("甲", "100"))
    rows2 = (("项目", "金额"), ("乙", "200"))
    # 距离表上沿超过 4 行高，不属于紧邻表标题。
    far = [_tok("另一段正文说明", 40, 50, 300, 70)]
    first = _ctx(rows1, (), rect=Rect(40, 260, 440, 600))
    second = _ctx(rows2, far, rect=Rect(40, 260, 440, 600))
    assert should_auto_join(first.document, first, second)


def test_veto_valve_b_still_catches_new_title_with_metadata_line():
    rows1 = (("项目", "金额"), ("甲", "100"))
    rows2 = (("项目", "金额"), ("乙", "200"))
    p2_tokens = [
        _tok("附注六、其他应收款", 40, 145, 320, 165),
        _tok("单位：元", 40, 172, 160, 192),
    ]
    first = _ctx(rows1, [_tok("附注五、应收账款", 40, 145, 320, 165)])
    second = _ctx(rows2, p2_tokens)
    assert not should_auto_join(first.document, first, second)


def test_insufficient_evidence_does_not_auto_join():
    # 纯文本无表头证据、无续表标记 -> 不自动合并。
    first = _ctx((("上海", "张三"), ("苏州", "王五")))
    second = _ctx((("北京", "李四"), ("深圳", "赵六")))
    assert not should_auto_join(first.document, first, second)


def test_headerless_numeric_continuation_auto_joins_with_matching_columns():
    first = _ctx((("项目", "金额"), ("甲", "100.00"), ("乙", "200.00")))
    second = _ctx((("丙", "300.00"), ("丁", "400.00")))
    assert should_auto_join(first.document, first, second)


# ---- 工作台集成：按钮真值同步、复制/XLSX、异常批注与三态记忆 ----

def test_workbench_auto_join_copy_and_export(qapp, tmp_path):
    dialog = _dialog(2)
    try:
        rows1 = (("项目", "金额"), ("甲", "100"), ("本页小计", "100"))
        rows2 = (("项目", "金额"), ("乙", "200"), ("总计", "350"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, rows2, low_cells={(1, 0)})
        dialog.show_page(1)
        assert dialog._current.joined and dialog._current.auto_joined
        assert dialog._current.join_mode == "auto"
        assert dialog._join.isChecked()
        assert "已自动接第 1 页" in dialog._status.text()
        assert "已自动接第 1 页" in dialog._join.toolTip()

        # 合并后验算应发现总计 350 != 100 + 200（差额 +50）。
        assert "差额 +50" in dialog._table.item(2, 1).toolTip()
        sheets = dialog._sheets()
        assert len(sheets) == 1
        assert sheets[0][1].rows == rows1 + rows2[1:]

        with patch("table.dialog.show_toast"):
            dialog._copy()
        assert qapp.clipboard().text().count("项目") == 1
        assert "乙\t200" in qapp.clipboard().text()

        path = tmp_path / "auto.xlsx"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()
        with ZipFile(path) as book:
            workbook_xml = book.read("xl/workbook.xml").decode()
            assert workbook_xml.count("<sheet ") == 1
            comments = ET.fromstring(book.read("xl/comments1.xml"))
            comment_text = "".join(comments.itertext())
            assert "差额 +50" in comment_text
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_workbench_conflicting_header_and_veto_stay_separate():
    dialog = _dialog(3)
    try:
        rows1 = (("项目", "金额"), ("甲", "100"))
        conflict_rows = (("部门", "金额"), ("销售", "200"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, conflict_rows)
        dialog.show_page(1)
        assert not dialog._current.joined and not dialog._join.isChecked()
        assert len(dialog._sheets()) == 2

        # 第 2 页末尾为总计：第 3 页表头完全一致也不自动合并，但手动点击仍可接上。
        _apply(dialog, 1, (("项目", "金额"), ("乙", "200"), ("合计", "300")))
        _apply(dialog, 2, (("项目", "金额"), ("丙", "400")))
        dialog.show_page(2)
        assert not dialog._current.joined and not dialog._join.isChecked()
        assert len(dialog._sheets()) == 2
        dialog._join.click()
        assert dialog._current.join_mode == "manual_on"
        assert dialog._current.joined and dialog._join.isChecked()
        assert len(dialog._sheets()) == 1
    finally:
        dialog.close()


def test_workbench_waiting_or_failed_previous_page_blocks_auto_join():
    dialog = _dialog(2)
    try:
        rows2 = (("项目", "金额"), ("乙", "200"))
        _apply(dialog, 1, rows2)
        dialog.show_page(1)
        assert not dialog._current.joined and not dialog._join.isChecked()

        dialog.show_error("识别失败", page=0)
        assert not dialog._current.joined and not dialog._join.isChecked()
        assert len(dialog._sheets()) == 1
    finally:
        dialog.close()


def test_workbench_manual_off_persists_across_flip_and_late_results(qapp, tmp_path):
    dialog = _dialog(2)
    try:
        rows1 = (("项目", "金额"), ("甲", "100"))
        rows2 = (("项目", "金额"), ("乙", "200"), ("总计", "300"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, rows2)
        dialog.show_page(1)
        assert dialog._current.joined and dialog._join.isChecked()

        # 手动断开 -> 立即恢复分表，按钮取消选中，并记录 manual_off。
        dialog._join.click()
        assert dialog._current.join_mode == "manual_off"
        assert not dialog._current.joined and not dialog._join.isChecked()
        assert len(dialog._sheets()) == 2
        # 断开后第 2 页独立验算：300 != 200（差额 +100）。
        assert "差额 +100" in dialog._table.item(2, 1).toolTip()

        # 翻页切换视图后再回来，仍保持断开。
        dialog.show_page(0)
        dialog.set_mode("text")
        dialog.set_mode("table")
        dialog.show_page(1)
        assert dialog._current.join_mode == "manual_off"
        assert not dialog._current.joined and not dialog._join.isChecked()

        # 后台迟到识别结果（上一页重新完成），仍绝不自动接回。
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100"), ("乙0", "0")))
        assert dialog._current.join_mode == "manual_off"
        assert not dialog._current.joined and not dialog._join.isChecked()
        assert len(dialog._sheets()) == 2

        with patch("table.dialog.show_toast"):
            dialog._copy()
        assert "甲\t100" not in qapp.clipboard().text()
        assert "乙\t200" in qapp.clipboard().text()

        path = tmp_path / "split.xlsx"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch("settings.get_settings") as settings, patch("table.dialog.show_toast"):
            settings.return_value.value.return_value = str(tmp_path)
            dialog._export_file()
        with ZipFile(path) as book:
            assert book.read("xl/workbook.xml").decode().count("<sheet ") == 2
    finally:
        qapp.clipboard().clear()
        dialog.close()


def test_three_page_auto_continuation_keeps_first_schema():
    dialog = _dialog(3)
    try:
        rows1 = (("项目", "期初", "期末"), ("A", "100", "200"))
        rows2 = (("项目", "期末"), ("B", "300"))
        rows3 = (("项目", "期初"), ("C", "400"))
        _apply(dialog, 0, rows1)
        _apply(dialog, 1, rows2)
        _apply(dialog, 2, rows3)
        (_, combined, members), = dialog._sheets()
        assert members == [(0, 0), (1, 0), (2, 0)]
        assert combined.rows == (*rows1, ("B", "", "300"), ("C", "400", ""))
        dialog.show_page(1)
        assert dialog._join.isChecked()
        dialog.show_page(2)
        assert dialog._join.isChecked()
        assert export.stack([dialog._states[0].table.review.document,
                             dialog._states[1].table.review.document,
                             dialog._states[2].table.review.document], True).rows == combined.rows
    finally:
        dialog.close()
