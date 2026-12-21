"""离屏验收：表格校对被打断或失败时不丢改字、提示不误导。

- 拖网格线时被打断（切工具、翻页、改字），下一次改网格不会从拖动前的旧状态算起、盖掉中间的改字。
- 导出时选保存位置期间后台刚好分析完一页：提示和导出内容按同一时刻算。
- 改了表格外框、重新分析失败：恢复改框前的表格（连同改字），不让这张表消失。

用法：python -X utf8 tools/check_table_interrupt.py。只用合成图和手写分析结果，不跑模型。
"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from styles import tokens as T


def result(rect, text):
    from table.analysis import TableResult
    from table.grid import Candidate, Suggestion
    from table.model import GridSpec, Rect, Token
    grid = GridSpec((0, 40), (0, 100))
    token = Token(text, .99, Rect(5, 5, 60, 30))
    return TableResult(rect, (token,), Suggestion(Candidate(grid, "structure", 1), (), "probe"))


def blank():
    image = QImage(400, 200, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    return image


def check_drag_interrupted():
    from table.model import GridSpec, Rect, Token
    from table.review import TableReview
    tokens = (Token("甲", 0.99, Rect(5, 5, 25, 15)), Token("乙", 0.99, Rect(45, 5, 65, 15)),
              Token("丙", 0.99, Rect(5, 25, 25, 35)), Token("丁", 0.99, Rect(45, 25, 65, 35)))
    review = TableReview(tokens, GridSpec((0, 20, 40), (0, 40, 80)))
    # 拖线拖到一半被打断（没有收到松开），接着改字，再拖一次线。
    review.set_grid(GridSpec((0, 20, 40), (0, 38, 80)), final=False)
    review.edit(1, 1, "丁改")
    review.set_grid(GridSpec((0, 20, 40), (0, 36, 80)), final=False)
    review.set_grid(GridSpec((0, 20, 40), (0, 36, 80)))
    assert review.document.rows[1][1] == "丁改", f"打断后的改字被下一次拖线盖掉：{review.document.rows}"
    # 撤销一步只撤掉第二次拖线，改字还在。
    review.undo()
    assert review.document.rows[1][1] == "丁改" and review.document.grid.vertical_lines == (0, 38, 80)


def check_redo_while_dragging(app):
    from table.dialog import TableDialog
    from table.model import GridSpec
    from table.pages import ImagePage
    pages = [ImagePage(blank(), label=f"第 {index + 1} 页") for index in range(2)]
    dialog = TableDialog(pages, initial_mode="table")
    dialog.show()
    for page in range(2):
        dialog.apply_analysis((), (result(QRect(0, 0, 100, 40), f"p{page + 1}"),), page=page)
    app.processEvents()
    review = dialog._review
    before = review.document
    review.edit(0, 0, "改过")
    dialog._undo()
    assert dialog._redo_button.isEnabled()
    # 拖线没松开就翻页，回来再按重做：拖线按松开记下，它是新改动，重做随之失效。
    dialog._grid_changed(GridSpec((0, 40), (0, 80)), False)
    dialog.show_page(1)
    dialog.show_page(0)
    assert dialog._review is review
    dialog._redo()
    assert review.document.grid.vertical_lines == (0, 80), "被打断的拖线应保留"
    assert not dialog._redo_button.isEnabled() and dialog._undo_button.isEnabled()
    # 撤销一次正好回到拖线前，撤销栈里没有多出来的记录。
    dialog._undo()
    assert review.document == before and not review.can_undo, review.document
    dialog.close()
    app.processEvents()


def check_canvas_tool_switch(app):
    from table.editor import GridCanvas, SELECT, ADD_VERTICAL
    from table.model import GridSpec
    canvas = GridCanvas(blank(), None)
    canvas.set_grid(GridSpec((0, 100, 200), (0, 200, 400)))
    changes = []
    canvas.gridChanged.connect(lambda grid, final: changes.append(final))
    canvas.set_tool(SELECT)
    canvas._dragging = ("v", 1)
    canvas.set_tool(ADD_VERTICAL)
    assert changes == [True], "拖线时切工具应按松开提交这次拖动"
    assert canvas._dragging is None
    canvas.set_tool(SELECT)
    assert changes == [True], "没在拖线时切工具不发提交"


def check_previous_page_during_edit(app):
    from table.analysis import TableResult
    from table.dialog import TableDialog
    from table.grid import Candidate, Suggestion
    from table.model import GridSpec, Rect, Token
    from table.pages import ImagePage

    def analyze(page, rows):
        grid = GridSpec((0, 40, 80, 120), (0, 100, 200))
        tokens = tuple(Token(value, .99, Rect(c * 100 + 5, r * 40 + 5, c * 100 + 75, r * 40 + 25))
                       for r, row in enumerate(rows) for c, value in enumerate(row))
        suggestion = Suggestion(Candidate(grid, "structure", 1), (), "续表")
        dialog.apply_analysis(tokens, (TableResult(None, tokens, suggestion),), page=page)

    dialog = TableDialog([ImagePage(blank()), ImagePage(blank())], initial_mode="table")
    dialog.show()
    dialog.show_page(1)
    analyze(1, (("项目", "金额"), ("丙", "200"), ("总计", "300")))
    dialog._join.click()
    app.processEvents()
    table = dialog._table
    item = table.item(2, 1)
    assert "差额 +100" in item.toolTip()
    table.setCurrentCell(2, 1)
    table.editItem(item)
    app.processEvents()
    editor = dialog.cell_editor()
    editor.setPlainText("310")
    analyze(0, (("项目", "金额"), ("甲", "60"), ("乙", "40")))
    app.processEvents()
    assert not item.toolTip() and not dialog._review.pending_cells()
    assert editor.toPlainText() == "310" and dialog._review.document.cell(2, 1).text == "300"
    dialog._commit_editor()
    assert "差额 +10" in item.toolTip()
    dialog.close()
    app.processEvents()


def check_export_note_snapshot(app):
    from table.dialog import TableDialog
    from table.pages import ImagePage
    pages = [ImagePage(blank(), label=f"第 {index + 1} 页") for index in range(2)]
    dialog = TableDialog(pages, initial_mode="table")
    dialog.show()
    dialog.apply_analysis((), (result(QRect(0, 0, 100, 40), "p1"),), page=0)
    app.processEvents()
    with TemporaryDirectory() as folder:
        destination = str(Path(folder) / "out.xlsx")

        def choose(*_args):
            # 用户在选保存位置时，后台把第 2 页分析完了；导出内容已在打开对话框前定下。
            dialog.apply_analysis((), (result(QRect(0, 0, 100, 40), "p2"),), page=1)
            return destination, "Excel 工作簿 (*.xlsx)"

        sizes = []

        def click_choice(label):
            modal = app.activeModalWidget()
            button = next((b for b in modal.findChildren(QPushButton) if b.text() == label), None)
            if button:
                sizes.append((button.height(), button.width(), button.fontMetrics().horizontalAdvance(label)))
                button.click()
            else:
                modal.reject()

        with patch("table.dialog.QFileDialog.getSaveFileName") as save:
            for cancel in ("escape", "page"):
                QTimer.singleShot(0, lambda: click_choice("导出全部（等待识别完成）"))
                dialog._export_file()
                assert dialog._pending_export
                height, width, text_width = sizes[-1]
                assert height == T.GEMINI_METRICS["control"] and width >= text_width
                if cancel == "escape":
                    QTest.keyClick(dialog, Qt.Key_Escape)
                else:
                    dialog.show_page(1)
                    dialog.show_page(0)
                assert not dialog._pending_export
            save.assert_not_called()

        QTimer.singleShot(0, lambda: click_choice("导出已完成部分（1/2 页）"))
        with patch("table.dialog.QFileDialog.getSaveFileName", side_effect=choose), \
                patch("table.dialog.show_toast") as toast:
            dialog._export_file()
        message = toast.call_args.args[0]
        assert "1 页还在分析" in message, f"导出的是旧快照（不含第 2 页），提示却没说：{message}"
    dialog.close()
    app.processEvents()


def check_resize_during_reanalysis(app):
    from table.dialog import TableDialog
    dialog = TableDialog(blank(), initial_mode="table")
    first, second = QRect(20, 20, 100, 40), QRect(200, 100, 100, 40)
    dialog.apply_analysis((), (result(first, "first"), result(second, "second")))
    dialog.show()
    app.processEvents()
    original = dialog._review
    original.edit(0, 0, "人工校对")
    dialog._select_table(1)
    moved = second.translated(10, 0)
    dialog._resize_table_bounds(moved)
    dialog._select_table(0)
    pending, restore = dialog._state.regions, dialog._state.restore
    canvas = dialog._canvas
    from table.model import Rect
    assert pending == [Rect(moved.x(), moved.y(), moved.x() + moved.width(), moved.y() + moved.height())] and not dialog._regions_button.isEnabled()
    assert canvas.isEnabled() and canvas._corner_at(100, 40) is None
    start = QPoint(round(120 * canvas.scale), round(60 * canvas.scale))
    end = start + QPoint(15, 10)
    QTest.mousePress(canvas, Qt.LeftButton, pos=start)
    QTest.mouseMove(canvas, end)
    assert canvas._bounds_drag is None
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=end)
    # 即使直接收到改框信号，也不能覆盖表 2 的队列或恢复快照。
    canvas.boundsChanged.emit(first.adjusted(0, 0, 15, 10))
    assert dialog._state.regions is pending and dialog._state.restore is restore
    dialog.apply_analysis((), (result(moved, "new"),))
    assert dialog._review is original and original.document.rows == (("人工校对",),)
    assert dialog._state.tables[1].review.document.rows == (("new",),)
    assert dialog._regions_button.isEnabled() and canvas._corner_at(100, 40) == "rb"
    dialog.close()
    app.processEvents()


def check_regions_failure_restores(app):
    from table.dialog import TableDialog
    dialog = TableDialog(blank(), initial_mode="table")
    dialog.show()
    dialog.apply_analysis((), (result(QRect(0, 0, 100, 40), "original"),))
    app.processEvents()
    dialog._review.edit(0, 0, "人工改过")
    # 把外框挪一下：这张表要按新框重新分析。
    dialog._regions_button.click()
    dialog._canvas.regions[0] = QRect(0, 0, 120, 50)
    dialog._regions_button.click()
    assert dialog._state.regions is not None
    with patch("table.dialog.show_message"):
        dialog.show_error("结构模型出错")
    app.processEvents()
    assert dialog._review is not None, "重新分析失败后这张表直接消失了"
    assert dialog._review.document.rows[0][0] == "人工改过", dialog._review.document.rows
    from table.model import Rect
    assert dialog._state.table.rect == Rect(0, 0, 100, 40), "恢复的是改框前的表格和外框"
    assert "重新分析失败" in dialog._status.text()
    # 恢复后可以再改框重试。
    assert dialog._regions_button.isEnabled() and dialog._canvas._corner_at(0, 0) == "lt"
    dialog.close()
    app.processEvents()


def main():
    app = QApplication.instance() or QApplication([])
    from styles import apply_theme
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, \
            patch("settings.storage.data_directory", return_value=Path(folder)):
        try:
            check_drag_interrupted()
            check_redo_while_dragging(app)
            check_canvas_tool_switch(app)
            check_previous_page_during_edit(app)
            check_export_note_snapshot(app)
            check_resize_during_reanalysis(app)
            check_regions_failure_restores(app)
        finally:
            app.aboutToQuit.emit()
    print("PASS: an interrupted line drag never resurrects the pre-drag state over later edits")
    print("PASS: redo while a line drag is unfinished commits the drag, no error, no extra undo step")
    print("PASS: late results from the previous page update joined totals without resetting the editor")
    print("PASS: export note is computed from the same snapshot as the exported content")
    print("PASS: resizing cannot replace a pending re-analysis or overwrite another table's edits")
    print("PASS: failed re-analysis after editing a frame restores the previous table and its edits")


if __name__ == "__main__":
    main()
