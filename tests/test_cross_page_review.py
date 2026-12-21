"""Issue #207 回归：Ctrl+Enter 跨页连续跳转到下一处待核对（含折返与未完成/失败页保护）。"""

from unittest.mock import patch

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from table import TableDialog
from table.analysis import TableResult
from table.export_plan import next_pending_target, review_completion_note
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import GridSpec, Rect, Token
from table.pages import ImagePage


def _apply(dialog, page, rows, *, low_cells=()):
    cols = len(rows[0])
    col_w, row_h = 150, 40
    rect = QRect(40, 120, col_w * cols, row_h * len(rows))
    grid = GridSpec(
        tuple(range(0, row_h * len(rows) + 1, row_h)),
        tuple(c * col_w for c in range(cols)) + (rect.width(),),
    )
    table_tokens = tuple(
        Token(
            value,
            0.5 if (r, c) in low_cells else 1.0,
            Rect(c * col_w + 5, r * row_h + 5, (c + 1) * col_w - 5, r * row_h + 25),
        )
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    page_tokens = tuple(
        Token(
            value,
            0.5 if (r, c) in low_cells else 1.0,
            Rect(rect.x() + c * col_w + 5, rect.y() + r * row_h + 5,
                 rect.x() + (c + 1) * col_w - 5, rect.y() + r * row_h + 25),
        )
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
    dialog.apply_analysis(page_tokens, [TableResult(rect, table_tokens, suggestion)], page=page, page_height=1000)


def _dialog(page_count):
    image = QImage(600, 1000, QImage.Format_RGB32)
    image.fill(0)
    return TableDialog([ImagePage(image.copy(), label=f"第 {i + 1} 页") for i in range(page_count)],
                       initial_mode="table")


def test_cross_page_skip_clean_page_and_no_batch_confirm(qapp):
    dialog = _dialog(4)
    dialog.show()
    try:
        # 第 1 页无待核对；第 2 页有 2 处；第 3 页无待核对；第 4 页有 2 处。
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100")))
        _apply(dialog, 1, (("项目", "金额"), ("乙", "200"), ("丙", "300")), low_cells={(1, 1), (2, 1)})
        _apply(dialog, 2, (("项目", "金额"), ("丁", "400")))
        _apply(dialog, 3, (("项目", "金额"), ("戊", "500"), ("己", "600")), low_cells={(1, 1), (2, 1)})

        dialog.show_page(1)
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (1, 1)
        assert dialog._review.pending_count == 2

        # 第一次 Ctrl+Enter：只确认当前 1 处，同页跳到第 2 处（绝不批量确认）。
        with patch("table.dialog.show_toast") as toast:
            dialog._confirm()
        assert dialog._index == 1
        assert dialog._review.pending_count == 1
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (2, 1)
        assert dialog._canvas._selected == {(2, 1)}
        toast.assert_not_called()

        # 第 2 页最后一处确认：跳过干净第 3 页，直接跳至第 4 页第 1 处并同步原图与页码提示。
        with patch("table.dialog.show_toast") as toast:
            dialog._confirm()
        assert dialog._states[1].table.review.pending_count == 0
        assert dialog._index == 3
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (1, 1)
        assert dialog._canvas._selected == {(1, 1)}
        assert dialog._states[3].table.review.pending_count == 2
        message = toast.call_args.args[0]
        assert "第 4 页" in message and "2 处待核对" in message
        assert "第 4 页" in dialog._status.text()

        # 逐项确认完第 4 页后（所有页已识别且无待核对）：才提示全部核对完成。
        with patch("table.dialog.show_toast"):
            dialog._confirm()
        assert dialog._states[3].table.review.pending_count == 1
        with patch("table.dialog.show_toast") as toast:
            dialog._confirm()
        assert dialog._states[3].table.review.pending_count == 0
        assert toast.call_args.args[0] == "全部核对完成"
        assert "全部核对完成" in dialog._status.text()
    finally:
        dialog.close()


def test_cross_page_wraps_back_to_earlier_pending_page(qapp):
    dialog = _dialog(3)
    dialog.show()
    try:
        # 从第 2 页开始复核，第 3 页干净，第 1 页仍有 1 处待核对。
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100")), low_cells={(1, 1)})
        _apply(dialog, 1, (("项目", "金额"), ("乙", "200")), low_cells={(1, 1)})
        _apply(dialog, 2, (("项目", "金额"), ("丙", "300")))

        dialog.show_page(1)
        with patch("table.dialog.show_toast") as toast:
            dialog._confirm()
        assert dialog._index == 0
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (1, 1)
        assert dialog._canvas._selected == {(1, 1)}
        assert "已回到第 1 页继续复核" in toast.call_args.args[0]
        assert "已回到第 1 页继续复核" in dialog._status.text()
        assert dialog._states[0].table.review.pending_count == 1
    finally:
        dialog.close()


def test_waiting_and_failed_pages_never_report_all_complete(qapp):
    dialog = _dialog(7)
    dialog.show()
    try:
        # 第 1 页有 1 处待核对；第 2、3、4、5 页干净；第 6 页识别中（未分析）；第 7 页失败。
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100")), low_cells={(1, 1)})
        for page in (1, 2, 3, 4):
            _apply(dialog, page, (("项目", "金额"), (f"P{page + 1}", "100")))
        dialog.show_error("模型超时", page=6)

        dialog.show_page(0)
        with patch("table.dialog.show_toast") as toast:
            dialog._confirm()
        message = toast.call_args.args[0]
        assert "全部核对完成" not in message
        assert "1 页识别中" in message
        assert "1 页失败" in message
        assert "第 7 页" in message
        assert "1 页识别中" in dialog._status.text()
        assert "第 7 页" in dialog._status.text()

        # 纯函数同样严格区分未完成与完成。
        assert review_completion_note(dialog._states) == message
        assert next_pending_target(dialog._states, 0, 0) is None
    finally:
        dialog.close()


def test_cross_page_syncs_continuation_mismatch_before_jumping(qapp):
    dialog = _dialog(2)
    dialog.show()
    try:
        # 第 1 页 1 处低置信度；第 2 页无低置信度，但接续后总计 350 != 100 + 200（差额 +50）。
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100")), low_cells={(1, 0)})
        _apply(dialog, 1, (("项目", "金额"), ("乙", "200"), ("总计", "350")))
        dialog.show_page(0)
        with patch("table.dialog.show_toast") as toast:
            dialog._confirm()
        assert dialog._index == 1
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (2, 1)
        assert "第 2 页" in toast.call_args.args[0]
    finally:
        dialog.close()


def test_edit_still_mismatched_stays_on_page_without_advancing(qapp):
    dialog = _dialog(2)
    dialog.show()
    try:
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100"), ("合计", "150")))
        _apply(dialog, 1, (("项目", "金额"), ("乙", "200")), low_cells={(1, 1)})
        dialog.show_page(0)
        assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (2, 1)

        # 改字后仍不平（150 -> 160 != 100），必须停留在当前页让用户先看过新差额。
        dialog._table.edit(dialog._table.currentIndex())
        editor = dialog.cell_editor()
        assert editor is not None
        editor.setPlainText("160")
        with patch("table.dialog.show_toast") as toast:
            dialog._confirm()
        assert dialog._index == 0
        assert dialog._review.pending_count == 1
        toast.assert_not_called()
    finally:
        dialog.close()


def test_review_toolbar_adds_no_new_buttons(qapp):
    dialog = _dialog(2)
    dialog.show()
    try:
        _apply(dialog, 0, (("项目", "金额"), ("甲", "100")), low_cells={(1, 1)})
        dialog.show_page(0)
        buttons = [dialog._review_group.layout().itemAt(i).widget()
                   for i in range(dialog._review_group.layout().count())]
        # 既有顺序：位置标签、待核对计数、下一处、确认并下一处（零新增按钮）。
        assert buttons == [dialog._position, dialog._pending, dialog._next, dialog._confirm_button]
    finally:
        dialog.close()
