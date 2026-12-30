"""合成数据验收：金额预览中断、批量撤销、工具切换和工作台明暗渲染。"""
import os
from dataclasses import replace
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QFocusEvent, QImage, QPainter, QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableWidgetSelectionRange
from styles import apply_theme, tokens as T
from table.dialog import TableDialog
from table.pages import ImagePage
from table.regions import RegionCanvas
from table.analysis import TableResult
from table.grid import Candidate, Suggestion
from table.model import CONFIRMED, PENDING, GridSpec, Rect, Token


def sample(data=(('项目', '数量', '金额'), ('纸张', '12O', '1.234,56'), ('签字笔', '2', '1,234'))):
    grid = GridSpec((0, 40, 80, 120), (0, 120, 240, 360))
    tokens = tuple(Token(value, .6 if value == '12O' else .99,
                         Rect(c * 120 + 8, r * 40 + 8, c * 120 + 110, r * 40 + 32))
                   for r, row in enumerate(data) for c, value in enumerate(row))
    return TableResult(QRect(40, 60, 360, 120), tokens,
                       Suggestion(Candidate(grid, 'structure', 1), (), '合成样本'))


def make_dialog(result=None):
    result = result or sample()
    image = QImage(440, 260, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    painter = QPainter(image)
    painter.setPen(QColor(T.LIGHT['foreground']))
    painter.setFont(QFont('Arial', 12))
    for token in result.tokens:
        b = token.box
        painter.drawText(QRect(b.left + 40, b.top + 60, b.width, b.height), Qt.AlignVCenter, token.text.replace('12O', '120'))
    painter.end()
    dialog = TableDialog([ImagePage(image), ImagePage(image)], initial_mode="table")
    for page in range(2):
        dialog.apply_analysis(result.tokens, (result,), page=page)
    dialog.resize(1600, 900)
    dialog.show()
    app.processEvents()
    return dialog


def check_continuation():
    dialog = make_dialog()
    dialog.show_page(1)
    dialog._table.item(0, 1).setText("期末")
    with patch("table.dialog.show_toast") as toast:
        dialog._join.click()
        message = toast.call_args.args[0]
        assert "未接续" in message and "第 2 列" in message and "列线" in message
        assert "未接续" in dialog._join.toolTip()
        assert len(dialog._sheets()) == 2
        dialog._copy()
        assert "未接续" in toast.call_args.args[0]
        assert app.clipboard().text().count("项目") == 1
        dialog._table.item(0, 1).setText("数量")
        assert len(dialog._sheets()) == 1 and "未接续" not in dialog._join.toolTip()
        # 已经接上后再次改坏表头，复制和导出必须按最新结构重新判断。
        dialog._table.item(0, 1).setText("期初")
        dialog.show_page(0)
        dialog._copy()
        assert "未接续" in toast.call_args.args[0] and "期初" not in app.clipboard().text()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "separate.xlsx"
            with (patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "")),
                  patch("settings.get_settings") as settings):
                settings.return_value.value.return_value = folder
                dialog._export_file()
            assert "未接续" in toast.call_args.args[0]
            with ZipFile(path) as book:
                assert "xl/worksheets/sheet2.xml" in book.namelist()
                assert "期初" in book.read("xl/sharedStrings.xml").decode()
    dialog.close()
    app.processEvents()


def check_sheet(mode):
    apply_theme(app, mode)
    dialog = make_dialog()
    dialog.apply_analysis(sample().tokens, (sample(), sample()), page=0)
    table = dialog._table
    table.setCurrentCell(1, 2)
    table.setRangeSelected(QTableWidgetSelectionRange(1, 1, 2, 2), True)
    app.processEvents()
    colors = T.THEMES[mode]
    green = QColor(colors["table_green"])

    def pixel(widget, point):
        image = widget.grab().toImage()
        return image.pixelColor(point * image.devicePixelRatio())

    for header in (table.horizontalHeader(), table.verticalHeader()):
        for section in range(3):
            offset = header.sectionViewportPosition(section) + T.SPACE_1
            point = QPoint(offset, 4) if header.orientation() == Qt.Horizontal else QPoint(4, offset)
            assert pixel(header.viewport(), point) == QColor(colors["table_header" if section else "table_control"])
            for inset in ((1, 2) if section else (1,)):
                edge = (QPoint(offset, header.height() - inset) if header.orientation() == Qt.Horizontal
                        else QPoint(header.width() - inset, offset))
                assert pixel(header.viewport(), edge) == (green if section else QColor(colors["table_header_edge"]))
    first = table.visualRect(table.model().index(0, 0))
    for point in (QPoint(first.right() + 1, 4), QPoint(4, first.bottom() + 1)):
        assert pixel(table.viewport(), point) == QColor(colors["table_grid"])
    cell = table.visualRect(table.currentIndex())
    for x in (0, 1):
        assert pixel(table.viewport(), QPoint(cell.left() + x, cell.center().y())) == green
    assert pixel(table.viewport(), cell.topLeft() + QPoint(4, 4)) == QColor(colors["table_selection"])
    tab = dialog._tabs.tabRect(0)
    for y in (0, 1, 2):
        assert pixel(dialog._tabs, QPoint(tab.center().x(), tab.bottom() - y)) == green
    assert pixel(dialog._area, QPoint(5, 5)) == QColor(T.GEMINI[mode]["secondarySheet"])
    for action in (dialog.showNormal, dialog.showMaximized, dialog.showNormal):
        action()
        app.processEvents()
        image = dialog.grab().toImage()
        for x in (0, image.width() - 1):
            for y in (0, image.height() - 1):
                assert image.pixelColor(x, y).alpha() == (255 if dialog.isMaximized() else 0)
    dialog.close()


def check_edit_history():
    dialog = make_dialog()
    table = dialog._table
    dialog.activateWindow()
    table.setCurrentCell(1, 1)
    table.setFocus()
    app.processEvents()
    QTest.keyClick(table, Qt.Key_9)
    QTest.keyClick(app.focusWidget(), Qt.Key_Return)
    app.processEvents()
    assert table.currentColumn() == 2 and table.item(1, 1).text() == "9"
    QTest.keyClick(app.focusWidget(), Qt.Key_Z, Qt.ControlModifier)
    assert table.item(1, 1).text() == dialog._review.document.rows[1][1] == "12O"
    QTest.keyClick(app.focusWidget(), Qt.Key_Y, Qt.ControlModifier)
    assert table.item(1, 1).text() == dialog._review.document.rows[1][1] == "9"
    # 下一格开始输入后，撤销与重做只改格内草稿。
    editor = dialog.cell_editor()
    QTest.keyClick(editor, Qt.Key_8)
    QTest.keyClick(editor, Qt.Key_Z, Qt.ControlModifier)
    assert editor.toPlainText() == "1.234,56" and table.item(1, 1).text() == "9"
    QTest.keyClick(editor, Qt.Key_Y, Qt.ControlModifier)
    assert editor.toPlainText() == "8" and table.item(1, 2).text() == "1.234,56"
    dialog.close()
    app.processEvents()


def check_findings(mode):
    apply_theme(app, mode)
    rows = (("甲", "100", "12"), ("乙", "200", ""), ("合计", "310", "15"))
    dialog = make_dialog(sample(rows))
    review, table = dialog._review, dialog._table
    table.clearSelection()
    table.setCurrentCell(0, 0)
    app.processEvents()
    assert dialog._pending.text() == "待核对 2 处"
    for column, role in ((1, "table_error"), (2, "table_pending")):
        rect = table.visualItemRect(table.item(2, column))
        image = table.viewport().grab(rect).toImage()
        assert image.pixelColor(4, 4) == QColor(T.THEMES[mode][role]), (mode, role)
    output = ROOT / ".scratch" / "workbench-preview"
    output.mkdir(parents=True, exist_ok=True)
    assert dialog.grab().save(str(output / f"{mode}-findings-{table.devicePixelRatioF()}.png"))
    review.edit_many([(2, 1, "300"), (1, 2, "3")], manual=True)
    dialog._refresh()
    app.processEvents()
    assert not review.document.findings
    assert all(widget.isHidden() for widget in (dialog._pending, dialog._next, dialog._confirm_button))
    dialog.close()
    app.processEvents()


def check_summary(mode):
    apply_theme(app, mode)
    dialog = make_dialog()
    dialog.apply_analysis(sample().tokens, (sample(), sample()), page=0)
    table = dialog._table
    bar = dialog._summary
    table.item(1, 2).setText("¥17,216.00")
    table.setCurrentCell(1, 2)
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(1, 2, 2, 2), True)
    app.processEvents()
    # 歧义文本 1,234 按 Excel 导出规则排除，不参与求和。
    assert not bar.isVisible()
    table.item(2, 2).setText("1234.00")
    dialog.resize(760, 500)
    app.processEvents()
    # 折叠工作表标签后，页脚需等待下一轮布局才能取得剩余宽度。
    app.processEvents()
    assert bar.isVisible() and bar.total.text() == "求和 18,450.00"
    assert bar.average.text() == "· 均值 9,225.00"
    assert bar.total.isVisible()
    for widget in (bar.count, bar.total, bar.average):
        if widget.isVisible():
            assert bar.rect().contains(widget.geometry())
        else:
            assert widget.text() in bar.total.toolTip()
    assert table.geometry().bottom() < dialog._table_picker.y() == bar.y() == dialog._copy_button.y()
    output = ROOT / ".scratch" / "workbench"
    output.mkdir(parents=True, exist_ok=True)
    assert dialog.grab().save(str(output / f"{mode}-summary-{dialog.devicePixelRatioF():g}.png"))
    dialog.set_mode("text")
    assert not bar.isVisible()
    dialog.set_mode("table")
    table.selectAll()
    assert bar.isVisible()

    def check_switched():
        # Qt 切换当前格时会按键盘修饰键保留或清空多选，汇总应始终与新表实际选区一致。
        selected = set(dialog._selected_cells())
        assert bar.isVisible() == ({(2, 1), (2, 2)} <= selected)
        if bar.isVisible():
            assert bar.total.text() == "求和 1,236.00"

    # 先验证原始样本的歧义 1,234 不会被纳入汇总。
    dialog._tabs.setCurrentIndex(1)
    table.selectAll()
    assert not bar.isVisible()
    dialog.show_page(1)
    table.selectAll()
    assert not bar.isVisible()

    # 换成明确金额后验证切表、切页时的选区同步与重算。
    dialog.close()
    app.processEvents()
    clean = sample((('项目', '数量', '金额'), ('纸张', '12O', '1.234,56'), ('签字笔', '2', '1234.00')))
    dialog = make_dialog(clean)
    dialog.apply_analysis(clean.tokens, (clean, clean), page=0)
    table = dialog._table
    bar = dialog._summary
    dialog._tabs.setCurrentIndex(1)
    app.processEvents()
    check_switched()
    table.selectAll()
    app.processEvents()
    assert bar.isVisible() and bar.total.text() == "求和 1,236.00"
    table.item(2, 1).setText("9")
    assert bar.total.text() == "求和 1,243.00"
    dialog.show_page(1)
    check_switched()
    table.selectAll()
    assert bar.isVisible() and bar.total.text() == "求和 1,236.00"
    dialog.close()
    app.processEvents()


def check(mode):
    apply_theme(app, mode)
    dialog = make_dialog()
    document = dialog._review.document
    copy, export = dialog._copy_button, dialog._export
    assert copy.text() == "复制表格" and copy.kind == "primary"
    assert export.text() == "导出" and export.kind == "secondary"
    assert 0 < copy.x() - export.geometry().right() <= T.SPACE_2 + 1
    assert copy.grab().toImage().pixelColor(8, 8) == QColor(T.GEMINI[mode]["copy"])
    active = copy.grab().toImage()
    assert any(active.pixelColor(x, y) == QColor(T.GEMINI_METRICS["white"])
               for x in range(active.width()) for y in range(active.height()))
    copy.setDown(True)
    assert copy.grab().toImage().pixelColor(8, 8) == QColor(T.GEMINI[mode]["copyHover"])
    copy.setDown(False)
    dialog.resize(760, 500)
    app.processEvents()
    assert dialog.space.panes["source"].header.geometry().contains(dialog._grid_button.geometry())
    assert dialog.space.panes["result"].header.geometry().contains(dialog._review_tools.geometry())
    assert dialog._page_tools.geometry().right() < dialog._regions_button.x() < dialog._grid_button.x()
    assert dialog._area.geometry() == dialog._source_pane.rect()
    dialog.resize(1600, 900)
    app.processEvents()
    assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (1, 1)
    fit = dialog._canvas.fit_scale(dialog._area.viewport().size())
    dialog.space.set_scale(1.25)
    dialog._table.focus_table()
    QTest.keyClick(app.focusWidget(), Qt.Key_0, Qt.ControlModifier)
    assert dialog.space.scale == min(2., fit), 'Ctrl+0 适应原图'
    dialog.space.set_scale(1.25)
    dialog._canvas.setFocus()
    QTest.keyClick(dialog._canvas, Qt.Key_0, Qt.ControlModifier)
    assert dialog.space.scale == min(2., fit)
    dialog.resize(950, 600)
    app.processEvents()
    assert dialog.space.panes["source"].header.geometry().contains(dialog._grid_button.geometry())
    dialog.resize(830, 600)
    app.processEvents()
    assert dialog.space.panes["result"].header.geometry().contains(dialog._review_tools.geometry())
    dialog.resize(1600, 900)
    dialog._table.setRangeSelected(QTableWidgetSelectionRange(1, 2, 2, 2), True)
    dialog._preview_amounts()
    assert not copy.isEnabled() and copy.grab().toImage() != active
    assert copy.height() == T.WORKBENCH_PILL_HEIGHT
    assert dialog._review.document == document
    assert len([v for v in dialog._amount_preview.values() if v.status == 'changed']) == 1
    assert len([v for v in dialog._amount_preview.values() if v.status == 'ambiguous']) == 1
    dialog.show_page(1)
    assert not dialog._amount_preview, '翻页必须丢弃预览而不应用'
    dialog.show_page(0)
    assert dialog._review.document == document
    dialog._table.clearSelection()
    dialog._table.setRangeSelected(QTableWidgetSelectionRange(1, 2, 2, 2), True)
    dialog._preview_amounts()
    app.processEvents()
    output = ROOT / '.scratch' / 'workbench'
    output.mkdir(parents=True, exist_ok=True)
    dialog.grab().save(str(output / f'{mode}-amount.png'))
    dialog._apply_amounts()
    assert dialog._review.document.cell(1, 2).text == '1,234.56'
    assert dialog._review.document.cell(2, 2).text == '1,234'
    dialog._undo()
    assert dialog._review.document == document, '整批转换一次撤销'
    dialog._redo()
    assert dialog._review.document.cell(1, 2).text == '1,234.56'
    changed = dialog._review.document
    dialog._preview_amounts()
    dialog._undo()
    assert not dialog._amount_preview and dialog._review.document == changed, '预览中撤销只取消预览'
    # 角点重分析失败沿用现有恢复路径，不丢改字。
    old_bounds = QRect(dialog._current.rect.left, dialog._current.rect.top,
                       dialog._current.rect.width, dialog._current.rect.height)
    dialog._canvas.boundsChanged.emit(old_bounds.adjusted(0, 0, 10, 10))
    assert dialog._state.regions and dialog._review is None
    dialog.show_error('synthetic failure')
    assert dialog._review.document == changed and QRect(dialog._current.rect.left, dialog._current.rect.top,
                                                        dialog._current.rect.width, dialog._current.rect.height) == old_bounds
    # 成功重分析也保留人工校对；撤销恢复整个原范围与源文字，而不是只改外框。
    new_bounds = old_bounds.adjusted(-5, -5, 5, 5)
    dialog._canvas.boundsChanged.emit(new_bounds)
    old_result = sample()
    shifted = tuple(replace(t, box=Rect(t.box.left + 5, t.box.top + 5, t.box.right + 5, t.box.bottom + 5)) for t in old_result.tokens)
    new_grid = GridSpec((0, 45, 85, 130), (0, 125, 245, 370))
    new_result = TableResult(new_bounds, shifted, Suggestion(Candidate(new_grid, 'structure', 1), (), '重分析'))
    dialog.apply_analysis(shifted, (new_result,))
    assert dialog._review.document.cell(1, 2).text == changed.cell(1, 2).text
    assert dialog._review.origin == (new_bounds.x(), new_bounds.y())
    dialog._undo()
    assert dialog._review.document == changed and dialog._canvas.bounds == old_bounds
    assert all(grid.vertical_lines[-1] == old_bounds.width() for grid in dialog._schemes.values)
    dialog._redo()
    assert dialog._canvas.bounds == new_bounds and dialog._review.document.cell(1, 2).text == changed.cell(1, 2).text
    from table.editor import ADD_HORIZONTAL, SELECT
    dialog._tool_buttons[ADD_HORIZONTAL].click()
    assert dialog._canvas.tool == ADD_HORIZONTAL
    dialog._tool_buttons[ADD_HORIZONTAL].click()
    assert dialog._canvas.tool == SELECT
    app.processEvents()
    dialog.grab().save(str(output / f'{mode}.png'))
    dialog.close()
    app.processEvents()


def check_amount_review():
    image = QImage(440, 260, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    result = sample()
    result = replace(result, tokens=tuple(replace(token, score=.5) if token.text == '1.234,56'
                                         else token for token in result.tokens))
    dialog = TableDialog(image, initial_mode="table")
    dialog.apply_analysis(result.tokens, (result,))
    dialog.resize(1600, 900)
    dialog.show()
    dialog.activateWindow()
    app.processEvents()
    before = dialog._review.document
    assert before.pending_count == 2
    dialog._table.clearSelection()
    dialog._table.setRangeSelected(QTableWidgetSelectionRange(1, 2, 2, 2), True)
    dialog._amount_button.click()
    assert dialog._review.document == before
    dialog._amount_apply.click()
    after = dialog._review.document
    assert after.cell(1, 2).text == '1,234.56' and after.cell(1, 2).status == PENDING
    assert after.cell(2, 2) == before.cell(2, 2), '歧义值和复核状态不变'
    assert after.pending_count == 2
    dialog._undo_button.click()
    assert dialog._review.document == before
    dialog._redo_button.click()
    assert dialog._review.document == after
    dialog._table.setCurrentCell(1, 1)
    dialog._table.focus_table()
    QTest.keyClick(app.focusWidget(), Qt.Key_F8)
    assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (1, 2)
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / 'settings.ini'), QSettings.IniFormat)
        for confirmed, count in ((False, 2), (True, 1)):
            if confirmed:
                dialog._confirm_button.click()
                assert dialog._review.document.cell(1, 2).status == CONFIRMED
                assert dialog._review.document.cell(1, 2).text == '1,234.56'
            with patch('table.dialog.show_toast') as toast:
                dialog._copy_button.click()
                assert f'{count} 处待核对' in toast.call_args.args[0]
            path = str(Path(folder) / f'amount-{confirmed}.xlsx')
            with patch('settings.get_settings', return_value=settings), \
                    patch('table.dialog.QFileDialog.getSaveFileName', return_value=(path, 'xlsx')), \
                    patch('table.dialog.show_toast') as toast:
                dialog._export.click()
                assert f'{count} 处待核对' in toast.call_args.args[0]
            with ZipFile(path) as archive:
                ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
                comments = ET.fromstring(archive.read('xl/comments1.xml'))
                notes = "".join(comments.itertext())
                assert "GridStruct-V2 提示：该单元格识别把握较低，请人工核对。" in notes
                assert not any(word in notes for word in ("置信度", "加权平均", "%"))
                cells = [node.get('ref') for node in comments.findall('.//s:comment', ns)]
                assert ('C2' in cells) != confirmed
                assert len(cells) == count
                sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
                # 不同工作簿的样式序号不能互比，按单元格实际引用核对填色。
                cell = sheet.find(".//s:c[@r='C2']", ns)
                assert cell.findtext("s:v", namespaces=ns) == "1234.56"
                styles = ET.fromstring(archive.read("xl/styles.xml"))
                fmt = styles.find("s:cellXfs", ns)[int(cell.get("s"))]
                fill = styles.find("s:fills", ns)[int(fmt.get("fillId"))]
                color = fill.find(".//s:fgColor", ns)
                if confirmed:
                    assert color is None
                else:
                    assert color.get("rgb") == "FF" + T.LIGHT["table_pending"][1:].upper()
    dialog.close()
    app.clipboard().clear()
    app.processEvents()
    print('PASS amount review: preview/apply/undo/redo, F8, copy/export notices, XLSX comments/style, explicit confirmation')


def drag_region(canvas, start, end):
    canvas.set_scale(1)
    QTest.mousePress(canvas, Qt.LeftButton, pos=QPoint(*start))
    QTest.mouseMove(canvas, QPoint(*end))
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=QPoint(*end))


def check_continuous_regions():
    dialog = make_dialog()
    dialog._regions_button.click()
    canvas = dialog._canvas
    for i, x in enumerate((40, 200), 2):
        canvas.set_scale(1)
        QTest.mousePress(canvas, Qt.LeftButton, pos=QPoint(x, 190))
        # 快速划过时鼠标移动可能被合并，松手仍要以最终位置成框。
        if i == 2:
            QTest.mouseMove(canvas, QPoint(x + 90, 235))
        QTest.mouseRelease(canvas, Qt.LeftButton, pos=QPoint(x + 120, 240))
        assert dialog._canvas is canvas and dialog._regions_button.isChecked()
        assert len(canvas.regions) == i and dialog._state.regions is None
    QTest.mousePress(canvas, Qt.LeftButton, pos=QPoint(60, 10))
    QTest.mouseMove(canvas, QPoint(300, 40))
    QTest.keyClick(canvas, Qt.Key_Escape)
    assert not dialog._regions_mode and not dialog._regions_button.isChecked()
    assert dialog._state.regions == [Rect(40, 190, 160, 240), Rect(200, 190, 320, 240)]
    dialog.close()


def check_interrupted_move():
    image = QImage(950, 260, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    first = sample().rect
    second = first.translated(460, 0)
    target = second.center()
    expected = [(second, None), (second, 1)]
    for interrupt in ('menu', 'focus', 'press'):
        canvas = RegionCanvas(image, [first, second])
        canvas.set_scale(1)
        QTest.mousePress(canvas, Qt.LeftButton, pos=first.center())
        QTest.mouseMove(canvas, target)
        if interrupt == 'menu':
            with patch('table.regions.QMenu'):
                canvas.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, target, target))
            assert canvas.selected == 1
            QTest.mouseRelease(canvas, Qt.LeftButton, pos=target)
        else:
            if interrupt == 'focus':
                canvas.focusOutEvent(QFocusEvent(QEvent.FocusOut))
                assert canvas.edits() == expected
            # 系统漏发松手事件时，下一次按下也必须结清旧拖动。
            QTest.mouseClick(canvas, Qt.LeftButton, pos=target)
        assert canvas.edits() == expected, interrupt
        canvas.close()


def check_region_history():
    dialog = make_dialog()
    dialog._review.edit(1, 1, '120')
    dialog._review.edit(1, 2, '裁外')
    for start, end, columns in (((400, 180), (410, 190), (0, 120, 240, 370)),
                                ((410, 120), (280, 120), (0, 120, 240))):
        before, old = dialog._review.document, QRect(dialog._current.rect.left, dialog._current.rect.top,
                                                     dialog._current.rect.width, dialog._current.rect.height)
        dialog._regions_button.click()
        drag_region(dialog._canvas, start, end)
        dialog._regions_button.click()
        bounds = QRect(40, 60, columns[-1], 130)
        assert dialog._state.regions == [Rect(bounds.x(), bounds.y(), bounds.x() + bounds.width(), bounds.y() + bounds.height())]
        grid = GridSpec((0, 40, 80, 130), columns)
        tokens = tuple(t for t in sample().tokens if t.box.center_x < columns[-1])
        result = TableResult(bounds, tokens, Suggestion(Candidate(grid, 'structure', 1), (), '重分析'))
        dialog.apply_analysis(sample().tokens, (result,))
        after = dialog._review.document
        assert after.cell(1, 1).text == '120'
        assert ('裁外' in str(after.rows)) == (len(columns) == 4)
        dialog._undo()
        assert dialog._canvas.bounds == old and dialog._review.document == before
        dialog._redo()
        assert dialog._canvas.bounds == bounds and dialog._review.document == after
    dialog.close()


def check_redrawn_region():
    dialog = make_dialog()
    dialog._review.edit(1, 1, '120')
    dialog._regions_button.click()
    dialog._canvas.remove_selected()
    drag_region(dialog._canvas, (40, 60), (400, 180))
    dialog._regions_button.click()
    assert dialog._state.regions == [Rect(r.x(), r.y(), r.x() + r.width(), r.y() + r.height()) for r in (sample().rect,)]
    dialog.apply_analysis(sample().tokens, (sample(),))
    assert dialog._review.document.cell(1, 1).text == '12O' and not dialog._review.can_undo
    dialog._review.edit(1, 1, '120')
    dialog._regions_button.click()
    drag_region(dialog._canvas, (200, 120), (210, 120))
    dialog._regions_button.click()
    moved = replace(sample(), rect=sample().rect.translated(10, 0))
    assert dialog._state.regions == [Rect(moved.rect.x(), moved.rect.y(), moved.rect.x() + moved.rect.width(), moved.rect.y() + moved.rect.height())]
    dialog.apply_analysis(sample().tokens, (moved,))
    assert dialog._review.document.cell(1, 1).text == '12O' and not dialog._review.can_undo
    dialog.close()


def check_region_pair():
    dialog = make_dialog()
    first = sample()
    second = replace(first, rect=first.rect.adjusted(0, 0, 20, 0))
    dialog.apply_analysis(first.tokens, (first, second))
    originals = dialog._state.tables
    for table, edit in zip(originals, ('甲', '乙')):
        table.review.edit(1, 2, edit)
    originals[0].review.confirm(1, 1)
    # 两个原框调成同一范围，重算不能按坐标覆盖来源。
    for fail in (True, False):
        dialog._regions_button.click()
        canvas = dialog._canvas
        drag_region(canvas, (400, 120), (410, 120))
        QTest.keyClick(canvas, Qt.Key_Tab)
        drag_region(canvas, (420, 120), (410, 120))
        dialog._regions_button.click()
        bounds = first.rect.adjusted(0, 0, 10, 0)
        assert dialog._state.regions == [Rect(bounds.x(), bounds.y(), bounds.x() + bounds.width(), bounds.y() + bounds.height())] * 2
        if fail:
            dialog.show_error('模拟失败')
            assert dialog._state.tables is originals
            assert dialog._canvas.bounds == first.rect and dialog._table.item(1, 2).text() == '甲'
        else:
            grid = GridSpec((0, 40, 80, 120), (0, 120, 240, 370))
            result = TableResult(bounds, first.tokens, Suggestion(Candidate(grid, 'structure', 1), (), '重分析'))
            dialog.apply_analysis(first.tokens, (result, result))
            assert dialog._state.tables[0].rect is not dialog._state.tables[1].rect
        assert [t.review.document.cell(1, 2).text for t in dialog._state.tables] == ['甲', '乙']
        assert [t.review.document.cell(1, 1).status for t in dialog._state.tables] == [CONFIRMED, PENDING]

    # 两个同坐标的框再分别调边，使读序交换，当前表仍是甲。
    dialog._regions_button.click()
    canvas = dialog._canvas
    drag_region(canvas, (40, 120), (50, 120))
    QTest.keyClick(canvas, Qt.Key_Tab)
    drag_region(canvas, (410, 120), (400, 120))
    shifted = replace(first, rect=first.rect.translated(10, 0))
    dialog._regions_button.click()
    assert dialog._state.regions == [Rect(r.x(), r.y(), r.x() + r.width(), r.y() + r.height()) for r in (first.rect, shifted.rect)]
    dialog.apply_analysis(first.tokens, (first, shifted))
    assert dialog._state.current == 1
    assert [t.review.document.cell(1, 2).text for t in dialog._state.tables] == ['乙', '甲']
    dialog.close()


def check_scheme_history():
    dialog = make_dialog()
    combo = dialog._schemes
    dialog._grid_button.click()
    app.processEvents()
    assert dialog._source_tools.isVisible() and combo.isVisible()
    combo.click()
    app.processEvents()
    QTest.keyClick(combo._popup.view, Qt.Key_Down)
    QTest.keyClick(combo._popup.view, Qt.Key_Return)
    dialog._undo()
    assert combo.text() == '自动网格' and dialog._canvas.grid == sample().suggestion.selected.grid
    dialog._redo()
    assert dialog._canvas.grid == GridSpec((0, 120), (0, 360))
    assert combo.text() == '仅留外框'
    drawn = GridSpec((0, 60, 120), (0, 360))
    dialog._review.set_grid(drawn)
    dialog._undo()
    dialog._redo()
    assert dialog._canvas.grid == drawn
    dialog._undo()

    first = sample()
    bounds = first.rect.adjusted(0, 0, 10, 0)
    grid = GridSpec((0, 40, 80, 120), (0, 120, 240, 370))
    updated = TableResult(bounds, first.tokens, Suggestion(Candidate(grid, 'structure', 1), (), '重分析'))
    dialog._resize_table_bounds(bounds)
    dialog.apply_analysis(first.tokens, (updated,))
    assert combo.text() == '自动网格' and dialog._canvas.grid == grid
    dialog._undo()
    assert combo.text() == '仅留外框' and dialog._canvas.bounds == first.rect
    assert '合成样本' in dialog._status.text()
    dialog._redo()
    assert combo.text() == '自动网格' and dialog._canvas.bounds == bounds
    assert '重分析' in dialog._status.text()

    manual = Candidate(GridSpec((0, 120), (0, 360)), 'manual', 0)
    fallback = Suggestion(manual, (first.suggestion.selected,), '已保留外框')
    dialog.apply_analysis(first.tokens, (replace(first, suggestion=fallback, note='内部结构诊断'),))
    assert '已保留外框' in dialog._status.text() and '内部结构诊断' not in dialog._status.text()
    assert len(combo.values) == 2 and combo.text() == '仅留外框'
    dialog._grid_button.click()
    app.processEvents()
    assert dialog._source_tools.isVisible() and combo.isVisible()
    combo.click()
    app.processEvents()
    QTest.keyClick(combo._popup.view, Qt.Key_Down)
    QTest.keyClick(combo._popup.view, Qt.Key_Return)
    dialog._undo()
    assert combo.text() == '仅留外框' and dialog._canvas.grid == manual.grid
    dialog._redo()
    assert combo.text() == '自动网格' and dialog._canvas.grid == first.suggestion.selected.grid
    dialog.close()


def check_second_table():
    image = QImage(950, 260, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    dialog = TableDialog(image, initial_mode="table")
    first = sample()
    second = replace(first, rect=QRect(500, 60, 360, 120))
    dialog.apply_analysis((), (first, second))
    dialog._select_table(1)
    dialog._review.edit(1, 2, '人工修订')
    bounds = second.rect.adjusted(0, 0, 10, 10)
    dialog._resize_table_bounds(bounds)
    assert dialog._state.current == 1
    grid = GridSpec((0, 40, 80, 130), (0, 120, 240, 370))
    updated = replace(second, rect=bounds, suggestion=Suggestion(Candidate(grid, 'structure', 1), (), '重分析'))
    dialog.apply_analysis((), (updated,))
    assert dialog._state.current == 1 and dialog._review.document.cell(1, 2).text == '人工修订'
    dialog._undo()
    assert dialog._canvas.bounds == second.rect and dialog._schemes.values[0].vertical_lines[-1] == 360
    dialog._redo()
    assert dialog._canvas.bounds == bounds and dialog._schemes.values[0].vertical_lines[-1] == 370
    dialog._resize_table_bounds(bounds.adjusted(0, 0, 10, 10))
    dialog.show_error('synthetic failure')
    assert dialog._state.current == 1 and dialog._review.document.cell(1, 2).text == '人工修订'
    dialog.close()
    app.processEvents()


def check_small_tabs(dialog, output, mode):
    space, picker, tabs = dialog.space, dialog._table_picker, dialog._tabs
    space.set_scale(.45, QPoint())
    space.show_card("result")
    app.processEvents()
    for index, arrow in ((16, picker._forward), (0, picker._back)):
        for _ in range(17):
            if not arrow.isEnabled():
                break
            point = arrow.mapTo(dialog, arrow.rect().center())
            assert dialog.childAt(point) is arrow
            QTest.mouseClick(dialog.windowHandle(), Qt.LeftButton, pos=point)
            app.processEvents()
        assert not arrow.isEnabled()
        rect = tabs.tabRect(index)
        point = tabs.mapTo(dialog, rect.center())
        assert dialog.childAt(point) is tabs
        QTest.mouseClick(dialog.windowHandle(), Qt.LeftButton, pos=point)
        app.processEvents()
        assert dialog._state.current == index
        viewport = picker._scroll.viewport()
        assert viewport.rect().contains(rect.translated(tabs.pos()))
        assert rect.width() >= tabs.fontMetrics().horizontalAdvance(tabs.tabText(index)) + tabs.iconSize().width() + 12
        assert rect.height() >= tabs.fontMetrics().height()
        assert picker.grab().save(str(output / f"{mode}-45-picker-{index + 1}.png"))
    # 同样的选中态，末位必须有完整的字形差异。
    images = []
    for index in (10, 16):
        tabs.setCurrentIndex(index)
        app.processEvents()
        images.append(tabs.grab(tabs.tabRect(index)).toImage())
    first, last = images
    changed = sum(first.pixel(x, y) != last.pixel(x, y) for x in range(first.width() // 2, first.width())
                  for y in range(first.height()))
    assert changed >= 10, changed
    space.reset()
    app.processEvents()


def check_table_picker(mode):
    apply_theme(app, mode)
    image = QImage(600, 3000, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    dialog = TableDialog([ImagePage(image), ImagePage(image)], initial_mode="table")
    tables = tuple(replace(sample(), rect=QRect(40, 40 + index * 150, 360, 120)) for index in range(17))
    dialog.apply_analysis((), tables, page=0)
    dialog.apply_analysis((), (sample(),), page=1)
    dialog.resize(1160, 900)
    dialog.show()
    app.processEvents()
    picker = dialog._table_picker
    assert picker.isVisible() and dialog._tabs.count() == 17
    assert dialog.space.panes["result"].header.geometry().contains(dialog._review_tools.geometry())
    assert not picker.geometry().intersects(dialog._copy_button.geometry())
    assert picker.x() == dialog._table.x()
    assert dialog._table_pane.rect().contains(picker.geometry())
    assert picker.y() == dialog._export.y()
    for widget in (dialog._grid_button, dialog._page_tools):
        assert widget.mapTo(dialog, QPoint(0, widget.height())).y() <= dialog._area.mapTo(dialog, QPoint()).y()
    before = picker.geometry(), picker._back.geometry(), picker._forward.geometry()
    widths = [dialog._tabs.tabRect(index).width() for index in range(17)]
    assert len(set(widths)) == 1
    # 先确认箭头的真实命中区在窗口内，再发送点击，避免QtTest绕过父控件裁切。
    for _ in range(30):
        if not picker._forward.isEnabled():
            break
        button = picker._forward
        assert dialog.childAt(button.mapTo(dialog, button.rect().center())) is button
        QTest.mouseClick(button, Qt.LeftButton)
        app.processEvents()
    assert not picker._forward.isEnabled()
    last = dialog._tabs.tabRect(16)
    assert dialog.childAt(dialog._tabs.mapTo(dialog, last.center())) is dialog._tabs
    QTest.mouseClick(dialog._tabs, Qt.LeftButton, pos=last.center())
    app.processEvents()
    assert dialog._state.current == 16
    assert before == (picker.geometry(), picker._back.geometry(), picker._forward.geometry())
    assert widths == [dialog._tabs.tabRect(index).width() for index in range(17)]
    scroll = picker._scroll.horizontalScrollBar()
    end = scroll.value()
    assert dialog.childAt(picker._back.mapTo(dialog, picker._back.rect().center())) is picker._back
    QTest.mouseClick(picker._back, Qt.LeftButton)
    app.processEvents()
    assert scroll.value() < end and dialog._state.current == 16
    assert before == (picker.geometry(), picker._back.geometry(), picker._forward.geometry())
    dialog._tabs.setFocus()
    for _ in range(16):
        QTest.keyClick(dialog._tabs, Qt.Key_Left)
        app.processEvents()
    assert dialog._state.current == 0 and picker._scroll.horizontalScrollBar().value() == 0
    output = ROOT / '.scratch' / 'workbench-preview'
    output.mkdir(parents=True, exist_ok=True)
    dialog.grab().save(str(output / f'{mode}-many-tables-narrow.png'))
    check_small_tabs(dialog, output, mode)
    dialog.resize(dialog.minimumWidth(), 500)
    app.processEvents()
    app.processEvents()
    assert picker._switch.isVisible() and picker.y() == dialog._copy_button.y()
    QTest.mouseClick(picker._switch, Qt.LeftButton)
    menu = app.activePopupWidget()
    QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(menu.actions()[1]).center())
    assert dialog._state.current == 1
    dialog.resize(1800, 900)
    # 检查标签展开与下一次布局之间的绘制帧，等事件队列清空会错过来源被遮住的瞬间。
    dialog.space.arrange()
    assert dialog._text_source.isVisible() and picker.geometry().right() < dialog._text_source.x()
    app.processEvents()
    assert not picker.geometry().intersects(dialog._copy_button.geometry())
    dialog.grab().save(str(output / f'{mode}-many-tables-wide.png'))
    dialog.show_page(1)
    assert not picker.isVisible(), '单表不显示表格标签'
    dialog.close()
    app.processEvents()


if __name__ == '__main__':
    app = QApplication([])
    for mode in ('light', 'dark'):
        check(mode)
        check_sheet(mode)
        check_findings(mode)
        check_summary(mode)
        check_table_picker(mode)
    check_continuation()
    check_edit_history()
    check_continuous_regions()
    check_interrupted_move()
    check_region_history()
    check_redrawn_region()
    check_region_pair()
    check_scheme_history()
    print('PASS: region history, redraw, move, duplicate bounds, reorder, failure recovery and scheme history')
    check_second_table()
    check_amount_review()
    print('PASS: light/dark amount preview interruption, apply/undo/redo, tool toggle and 17-table narrow/wide navigation')
