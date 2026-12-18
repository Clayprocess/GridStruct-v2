"""用实际模型通知、单元格写入和验算范围约束工作量。耗时仅作宽松的第二道门禁。"""

from unittest.mock import patch

import pytest
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest

from table import validation
from table.model import TableDocument
from tools.check_table_clipboard import focus_table
from tools.table_latency import edit_p95, large_workbench


@pytest.fixture
def desk(qapp):
    dialog = large_workbench()
    yield dialog
    dialog.close()


def test_local_work(desk, qapp):
    table, review = desk._table, desk._review
    assert table.rowCount() == 500 and table.columnCount() == 10
    assert not review.findings
    notified = set()

    def changed(first, last, roles):
        notified.update((r, c) for r in range(first.row(), last.row() + 1)
                        for c in range(first.column(), last.column() + 1))

    table.model().dataChanged.connect(changed)

    def check(action, writes, totals):
        notified.clear()
        rows = review.document.cells
        with (patch.object(table, "_set_findings", wraps=table._set_findings) as paint,
              patch.object(table, "setItem", wraps=table.setItem) as create,
              patch.object(table, "measure", wraps=table.measure) as measure,
              patch.object(validation, "_total", wraps=validation._total) as validate,
              patch.object(validation, "_cell_findings", wraps=validation._cell_findings) as cells,
              patch.object(TableDocument, "rows", property(lambda _: pytest.fail("重新取了整表文字")))):
            action()
        assert not create.called and not measure.called
        assert len(paint.call_args_list) == len(writes)
        assert {(call.args[0].row(), call.args[0].column()) for call in paint.call_args_list} == writes
        assert notified == writes
        assert sorted(call.args[1:3] for call in validate.call_args_list) == sorted(totals)
        assert cells.call_count <= len(writes | totals)
        assert all(row is review.document.cells[i] for i, row in enumerate(rows) if i not in {r for r, _ in writes})

    check(lambda: table.item(250, 0).setText("更新"), {(250, 0)}, {(499, 0)})
    for action in (lambda: table.item(250, 1).setText("2"), desk._undo, desk._redo):
        check(action, {(250, 1), (499, 1)}, {(499, 1)})
    for mode in ("number", "text", "auto"):
        check(lambda: desk._set_export_type([(250, 1)], mode), {(250, 1)}, set())
    # 键盘粘贴须经过真实可见区域检查，滚动与聚焦不计入局部写入量。
    focus_table(qapp, desk)
    table.scrollToItem(table.currentItem(), table.ScrollHint.PositionAtCenter)
    qapp.processEvents()
    qapp.clipboard().setText("3\t4\r\n5\t6\r\n")
    check(lambda: QTest.keySequence(table, QKeySequence(QKeySequence.Paste)),
          {(r, c) for r in (250, 251, 499) for c in (1, 2)}, {(499, 1), (499, 2)})
    assert review.document.rows[251][1:3] == ("5", "6")
    desk._undo()
    assert review.document.rows[250][1:3] == ("2", "1.00")
    qapp.clipboard().clear()


def test_edit_latency(desk):
    # 40 次取最近秩，允许两次调度长尾。Windows 共享 runner 的绝对上限不承担判定工作量的职责。
    latency = edit_p95(desk)
    assert desk._review.document.cell(250, 1).text == "44.00"
    assert latency < 100, f"500 × 10 单格同步刷新 P95 达 {latency} ms"
