"""合成输入离屏验收：同窗文字/表格切换、中断结算、快捷键互斥及明暗截图。

走公开窗口入口，模型边界注入确定结果；不把这些检查当作 Windows/真实 OCR 验收。
"""
import os
from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QImage, QPainter, QTextCursor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QTableWidgetSelectionRange
from ocr import OCRDocument, OCRResult, OCRResultDialog
from settings import SettingsDialog, get_settings
from ui import install_theme_updates, tinted_icon
from styles import apply_theme, tokens as T
from table import TableDialog, open_document, open_table
from table.analysis import TableResult, tokens_from_results
from table.editor import ADD_HORIZONTAL, SELECT
from table.grid import Candidate, Suggestion
from table.model import GridSpec, Rect, Token
from table.pages import ImagePage

OUTPUT = ROOT / ".scratch" / "recognition-workbench"


def flush(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def wait(app, condition, message):
    end = monotonic() + 4
    while not condition() and monotonic() < end:
        QTest.qWait(10)
        flush(app)
    assert condition(), message


def sample(label="Item"):
    image = QImage(1200, 800, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    records = (OCRResult(QRect(140, 150, 160, 30), label, .99),
               OCRResult(QRect(340, 150, 160, 30), "12O", .6),
               OCRResult(QRect(140, 230, 160, 30), "Amount", .99),
               OCRResult(QRect(340, 230, 160, 30), "1.234,56", .99))
    painter = QPainter(image)
    painter.setPen(QColor(T.LIGHT["foreground"]))
    painter.setFont(QFont("Arial", 20))
    for record in records:
        painter.drawText(record.box, Qt.AlignVCenter, record.text.replace("12O", "120"))
    painter.end()
    return image, records


def analyzed(image, records):
    tokens = tokens_from_results(records, image)
    grid = GridSpec((0, 80, 160), (0, 200, 400))
    local = tuple(Token(t.text, t.score, Rect(t.box.left - 120, t.box.top - 130,
                                             t.box.right - 120, t.box.bottom - 130)) for t in tokens)
    table = TableResult(QRect(120, 130, 400, 160), local,
                        Suggestion(Candidate(grid, "structure", 1), (), "合成验收"))
    return tokens, (table,)


def fake_analyze(image, results=None, on_stage=None, tokens=None, regions=None, on_results=None,
                 *, cancelled=None, foreground=True, should_yield=None, resume=None, skip_fallback=False):
    records = results if results is not None else sample()[1]
    if on_results is not None:
        on_results(records)
    return analyzed(image, records)


def ready_dialog(app, pages=1):
    sources = [ImagePage(*sample(f"Page{index + 1}"), label=f"第 {index + 1} 页") for index in range(pages)]
    dialog = TableDialog(sources, initial_mode="table")
    for index, page in enumerate(sources):
        dialog.apply_analysis(*analyzed(page.image, page.results), page=index)
    dialog.resize(1500, 850)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    return dialog


def close(app, dialog):
    dialog.close()
    dialog.deleteLater()
    flush(app)


def check_entry_and_same_window(app):
    image, records = sample()
    document = OCRDocument(records, image)
    dialog = OCRResultDialog(document)
    assert isinstance(dialog, TableDialog), "OCR 入口仍打开独立文字窗口，没有进入共用 TableDialog"
    assert dialog.mode == "text" and dialog.text_pane._document is document
    dialog.show()
    dialog.activateWindow()
    flush(app)
    windows = {id(w) for w in app.topLevelWidgets() if isinstance(w, TableDialog)}
    native_id = dialog.winId()
    dialog.set_mode("table")
    wait(app, lambda: dialog._review is not None, "从文字切表格未通过后台入口得到分析结果")
    dialog.set_mode("text")
    assert dialog.winId() == native_id
    assert windows == {id(w) for w in app.topLevelWidgets() if isinstance(w, TableDialog)}, "模式切换额外创建窗口"
    assert dialog.text_pane._document is document
    close(app, dialog)
    document.set_draft("trusted draft")
    dialog = open_table(image, records, text_document=document)
    assert isinstance(dialog, TableDialog) and dialog.mode == "text"
    wait(app, lambda: dialog._review is not None, "真实表格入口没有完成分析")
    assert dialog.mode == "text" and dialog._table_pane is None
    assert [r.text for r in dialog.text_pane._document.results] == [r.text for r in records]
    assert dialog.text_pane._document is document and document.draft == "trusted draft"
    close(app, dialog)


def check_interrupted_edit_and_shortcuts(app):
    dialog = ready_dialog(app)
    table = dialog._table
    item = table.item(0, 1)
    table.setCurrentItem(item)
    dialog._table.focus_table()
    table.editItem(item)
    flush(app)
    editor = table.focusWidget()
    assert isinstance(editor, QPlainTextEdit), "没有进入真实格内编辑器"
    editor.insertPlainText("120")
    editor.selectAll()
    depth = editor.document().availableUndoSteps()
    for mode in ("dark", "light"):
        apply_theme(app, mode)
        flush(app)
        assert table.focusWidget() is editor and editor.textCursor().selectedText() == "120"
        assert editor.document().availableUndoSteps() == depth and depth > 0
        assert item.text() == "12O", "换肤提前提交了格内输入"
    dialog.set_mode("text")
    assert dialog._states[0].table.review.document.cell(0, 1).text == "120", "切模式丢失未提交格内改字"
    text = dialog.text_pane._text
    text.setFocus()
    cursor = text.textCursor()
    cursor.movePosition(QTextCursor.End)
    text.setTextCursor(cursor)
    QTest.keyClicks(text, " draft")
    draft = dialog.text_pane._document.text()
    QApplication.clipboard().setText("sentinel")
    QTest.keyClick(text, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
    assert QApplication.clipboard().text() == draft, "文字复制快捷键被表格模式抢走或产生歧义"
    QTest.keyClick(text, Qt.Key_F8)
    assert dialog.text_pane._document.focused_ids, "文字 F8 没有定位"
    table_state = dialog._states[0].table.review.document
    QTest.keyClick(text, Qt.Key_Return, Qt.ControlModifier)
    assert dialog._states[0].table.review.document == table_state, "文字 Ctrl+Enter 修改了后台表格"
    dialog.set_mode("table")
    assert table.item(0, 1).text() == "120"
    table.setFocus()
    QApplication.clipboard().setText("sentinel")
    QTest.keyClick(table, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
    assert "120" in QApplication.clipboard().text() and "draft" not in QApplication.clipboard().text()
    dialog.set_mode("text")
    assert " draft" in dialog.text_pane._document.text()
    close(app, dialog)



def check_switch_focus_shortcuts_and_arrows(app):
    dialog = ready_dialog(app)
    button = dialog._mode_bar.button("text")
    QTest.mouseClick(button, Qt.LeftButton)
    flush(app)
    assert dialog.mode == "text"
    pane = dialog.text_pane
    pane._document.focus(())
    # 真正点击开关后直接按键；不能先把焦点放入正文，掩盖窗口快捷键失效。
    QTest.keyClick(app.focusWidget(), Qt.Key_F8)
    assert pane._document.focused_ids, ("顶部切换后 F8 未响应", app.focusWidget())
    before = pane._document.text()
    start = pane._text.pending_spans()[0][0]
    assert pane._text.textCursor().position() == start
    # 给真正获得键盘焦点的控件输入，避免直接给编辑器发事件掩盖焦点仍在模式栏。
    QTest.keyClicks(app.focusWidget(), "X")
    assert pane._document.text() == before[:start] + "X" + before[start:], \
        ("F8 后输入未写入待核对文字起点", app.focusWidget(), pane._document.text())
    assert pane._document.raw_results[1].text == "12O", "全文改字污染原始识别证据"
    QApplication.clipboard().setText("sentinel")
    QTest.keyClick(app.focusWidget(), Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
    assert QApplication.clipboard().text() == pane._document.text(), "顶部切换后复制全文快捷键未响应"
    pane._text.setFocus()
    cursor = pane._text.textCursor()
    cursor.setPosition(0)
    pane._text.setTextCursor(cursor)
    QTest.keyClick(pane._text, Qt.Key_Right)
    assert dialog.mode == "text" and pane._text.textCursor().position() == 1, "正文方向键被模式开关截获"
    QTest.mouseClick(dialog._mode_bar.button("table"), Qt.LeftButton)
    flush(app)
    dialog._table.setCurrentCell(0, 1)
    dialog._table.focus_table()
    QTest.keyClick(dialog._table, Qt.Key_Left)
    assert dialog.mode == "table" and dialog._table.currentColumn() == 0, "表格方向键被模式开关截获"
    close(app, dialog)


def check_grid_region_and_amount_interrupt(app):
    dialog = ready_dialog(app)
    review = dialog._review
    grid = review.document.grid.with_moved_line("v", 1, 190)
    dialog._canvas.grid = grid
    dialog._canvas._dragging = ("v", 1)
    dialog._grid_changed(grid, False)
    dialog.set_mode("text")
    dialog.set_mode("table")
    assert dialog._review is review and review.document.grid == grid
    review.edit(1, 1, "human")
    review.set_grid(grid.with_moved_line("v", 1, 180))
    assert review.document.cell(1, 1).text == "human", "切模式打断拖线后复活了旧状态"
    dialog._refresh()
    dialog._table.setRangeSelected(QTableWidgetSelectionRange(0, 0, 1, 1), True)
    dialog._preview_amounts()
    snapshot = review.document
    dialog.set_mode("text")
    assert not dialog._amount_preview and review.document == snapshot, "切模式应用或遗留金额预览"
    dialog.set_mode("table")
    dialog._regions_button.click()
    canvas = dialog._canvas
    count = len(canvas.regions)
    start = QPoint(round(700 * canvas.scale), round(400 * canvas.scale))
    end = QPoint(round(1000 * canvas.scale), round(600 * canvas.scale))
    QTest.mousePress(canvas, Qt.LeftButton, pos=start)
    QTest.mouseMove(canvas, end)
    assert canvas._drag is not None and canvas._drag[0] == "new", "没有进入真实新框拖动"
    pending = QRect(canvas._drag[2])
    pending_rect = Rect(pending.x(), pending.y(), pending.x() + pending.width(), pending.y() + pending.height())
    assert len(canvas.regions) == count, "鼠标未松开前不应提前提交新框"
    # 故意没有 mouseRelease：模式切换要按同一份预览框结算。
    dialog.set_mode("text")
    assert not dialog._regions_mode, "切文字模式遗留框选状态"
    assert dialog._state.regions is not None and pending_rect in dialog._state.regions, \
        ("切模式丢失正在拖的新表格框", pending_rect, dialog._state.regions)
    assert len(dialog._state.tables) == count + 1
    close(app, dialog)


def check_pages_late_callback_and_view(app):
    dialog = ready_dialog(app, pages=2)
    original = dialog.space.cards["source"].width()
    dialog.space.set_scale(1.2)
    dialog.set_mode("text")
    first = dialog.text_pane._document
    first.set_draft(first.text() + " page-one-draft")
    dialog.show_page(1)
    second = dialog.text_pane._document
    assert second is not first and "Page2" in second.text()
    second.set_draft(second.text() + " page-two-draft")
    # 另一页的迟到结构回调不能改当前模式、焦点文档和草稿。
    page = dialog.pages[0]
    dialog.apply_analysis(*analyzed(page.image, page.results), page=0)
    assert dialog.mode == "text" and dialog.text_pane._document is second
    assert "page-two-draft" in second.text()
    dialog.show_page(0)
    assert dialog.text_pane._document is first and "page-one-draft" in first.text()
    dialog.set_mode("table")
    assert abs(dialog.space.scale - 1.2) < .01, "模式往返丢失原图比例"
    flush(app)
    assert dialog.space.cards["source"].width() == original
    assert dialog._canvas.width() == round(page.image.width() * 1.2)
    for button in (dialog._mode_bar.button("text"), dialog._mode_bar.button("table")):
        assert dialog.childAt(button.mapTo(dialog, button.rect().center())) is button
    close(app, dialog)



def check_text_first_pages_and_callbacks(app):
    image, records = sample()
    pages = [ImagePage(image, label=f"第 {n} 页") for n in (1, 2)]
    dialog = TableDialog(pages)
    dialog.show()
    flush(app)
    assert dialog._page_tools.parent() is dialog.space.panes["source"]
    dialog.set_stage("loading", 0)
    assert "正在准备识别引擎" in dialog._wait_label.text()
    translate = dialog.space.switches.button("reference")
    assert not translate.isEnabled() and not translate.isChecked()
    dialog.apply_text_results(records, 0, image)
    flush(app)
    assert translate.isEnabled()
    assert dialog._page_tools.parent() is dialog.space.panes["source"]
    dialog.apply_analysis(*analyzed(image, records), page=0)
    dialog._next_page.click()
    assert dialog._page_input.text() == "2" and dialog.text_pane is None
    translate.click()
    flush(app)
    assert not translate.isEnabled() and not translate.isChecked() and dialog.space.panel is None
    dialog.show_error("坏页", 1)
    assert "坏页" in dialog._wait_label.text() and dialog._table_pane is None
    apply_theme(app, "dark")
    flush(app)
    assert dialog._mode == "dark" and dialog._table_pane is None
    assert "坏页" in dialog._wait_label.text()
    dialog.set_mode("table")
    assert "坏页" in dialog._status.text() and dialog._page_count.isHidden() and dialog._progress.isHidden()
    placeholder = dialog._table._placeholder
    assert placeholder.isVisible() and not dialog._review_tools.isVisible()
    assert placeholder.geometry() == dialog._table.rect()
    assert dialog._page_tools.parent() is dialog.space.panes["source"]
    dialog._previous_page.click()
    assert dialog._page_input.text() == "1" and dialog._review.document.cell(0, 0).text == "Item"
    assert not dialog._table._placeholder.isVisible() and dialog._review_tools.isVisible()
    close(app, dialog)


def check_polygon_alignment(app):
    for dpr in (1.25, 1.5, 2):
        image, records = sample()
        image.setDevicePixelRatio(dpr)
        polygon = ((140, 150), (300, 151), (300, 180), (140, 179))
        record = replace(records[0], polygon=polygon,
                         box=QRect(round(140 / dpr), round(150 / dpr), round(160 / dpr), round(30 / dpr)))
        dialog = TableDialog([ImagePage(image, (record,))])
        dialog.set_mode("text")
        pane = dialog.text_pane
        assert pane._document.image.isNull()
        item, = pane._layer.childItems()
        rect = item.boundingRect()
        corners = (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())
        for point, (x, y) in zip(corners, polygon):
            actual = item.mapToScene(point) * dpr
            assert (actual - QPoint(x, y)).manhattanLength() < .01, (dpr, actual, x, y)
        close(app, dialog)


def check_multiple_tables_and_dpr(app):
    image, records = sample()
    image.setDevicePixelRatio(1.5)
    dialog = TableDialog([ImagePage(image, records)], initial_mode="table")
    tokens, tables = analyzed(image, records)
    dialog.apply_analysis(tokens, (tables[0], replace(tables[0], rect=QRect(650, 130, 400, 160))))
    dialog.resize(1500, 850)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    dialog._select_table(1)
    dialog._review.edit(0, 0, "second-table-edit")
    dialog._refresh()
    dialog.space.set_scale(1.6)
    center = QPointF(dialog._canvas.mapFrom(dialog._area.viewport(), dialog._area.viewport().rect().center())) / dialog._canvas.scale
    scale = dialog._canvas.scale
    dialog.set_mode("text")
    flush(app)
    pane = dialog.text_pane
    actual = pane.preview.mapToScene(pane.preview.viewport().rect().center()) * image.devicePixelRatio()
    assert abs(pane.preview.transform().m11() / image.devicePixelRatio() - scale) < .02, "DPR跨模式缩放错误"
    assert (actual - center).manhattanLength() < 12, ("DPR跨模式中心漂移", center, actual)
    pane._document.set_draft(pane._document.text() + " shared-page-draft")
    dialog.set_mode("table")
    assert dialog._state.current == 1 and dialog._review.document.cell(0, 0).text == "second-table-edit"
    dialog._select_table(0)
    dialog.set_mode("text")
    assert dialog.text_pane is pane and "shared-page-draft" in pane._document.text(), "切表丢失整页文字草稿"
    close(app, dialog)


def check_manual_zoom(app):
    dialog = ready_dialog(app, pages=2)
    for mode in ("table", "text"):
        dialog.set_mode(mode)
        dialog.space.set_scale(1.5)
        flush(app)
        dialog.resize(880, 610)
        flush(app)
        assert dialog.space.scale == 1.5
        assert dialog.space.panes["source"].header.geometry().contains(dialog._page_tools.geometry())
        view = dialog.space._view
        old = view.verticalScrollBar().value()
        dialog.space.pan(QPoint(0, -120))
        assert view.verticalScrollBar().value() == min(view.verticalScrollBar().maximum(), old + 120)
        assert dialog._page_tools.geometry().bottom() < view.mapTo(dialog.space.panes["source"], QPoint()).y()
        dialog.space.reset()
        assert view.verticalScrollBar().maximum() == 0 and view.horizontalScrollBar().maximum() == 0
    close(app, dialog)


def check_reading(app):
    dialog = ready_dialog(app, pages=2)
    dialog.set_mode("text")
    pane = dialog.text_pane
    text = pane._text
    document = pane._document
    original = "A long line of text " * 40 + "\n" + document.text() + "\nlast" * 80
    document.set_draft(original)
    text.setFocus()
    assert text.graphicsProxyWidget() is None and text.parentWidget() is pane
    assert pane._tools.parentWidget() is dialog.space.panes["result"]
    assert pane._copy.kind == "primary"
    dialog.resize(860, 550)
    flush(app)
    def first_line():
        return text.document().firstBlock().layout().lineAt(0)

    narrow = first_line().textLength()
    dialog.resize(1550, 850)
    flush(app)
    assert first_line().textLength() > narrow
    assert dialog.space.panes["source"].header.geometry().contains(dialog._page_tools.geometry())
    pane._copy.click()
    assert QApplication.clipboard().text() == original
    text.moveCursor(QTextCursor.End)
    text.insertPlainText(" draft")
    text.moveCursor(QTextCursor.PreviousWord, QTextCursor.KeepAnchor)
    pos = text.textCursor()
    depth = text.document().availableUndoSteps()
    height = first_line().height()
    source_scale = pane.preview.transform().m11()

    def wheel(delta, modifiers):
        pt = text.viewport().rect().center()
        event = QWheelEvent(pt, text.viewport().mapToGlobal(pt), QPoint(), QPoint(0, delta),
                            Qt.NoButton, modifiers, Qt.NoScrollPhase, False)
        app.sendEvent(text.viewport(), event)
        QTest.qWait(160)
        flush(app)

    wheel(120, Qt.ControlModifier)
    assert first_line().height() == height and pane.preview.transform().m11() == source_scale
    for mode in ("dark", "light"):
        apply_theme(app, mode)
        flush(app)
        assert first_line().height() == height and text.document().availableUndoSteps() == depth > 0
        assert text.textCursor().position() == pos.position() and text.textCursor().anchor() == pos.anchor()
        assert pane._document is document and pane.preview.transform().m11() == source_scale
        assert any(mark.format.underlineColor() == QColor(T.THEMES[mode]["pending_line"])
                   for mark in text.extraSelections())
    dialog.space.set_scale(1.5)
    assert first_line().height() == height and pane.preview.transform().m11() == 1.5
    dialog.space.set_scale(1.08)
    QTest.keyClick(app.focusWidget(), Qt.Key_0, Qt.ControlModifier)
    flush(app)
    assert first_line().height() == height and dialog.space.scale == source_scale
    assert text.textCursor().selectedText() == "draft"
    dialog.show_page(1)
    dialog.show_page(0)
    flush(app)
    assert dialog.text_pane is pane
    text.undo()
    assert document.text() == original
    for end in (QTextCursor.Start, QTextCursor.End):
        text.moveCursor(end)
        flush(app)
        assert text.viewport().rect().contains(text.cursorRect().center())
        assert pane._tools.geometry().bottom() < text.mapTo(pane._tools.parentWidget(), QPoint()).y()
        assert text.verticalScrollBar().isVisible()
    top = text.verticalScrollBar().value()
    wheel(120, Qt.NoModifier)
    assert text.verticalScrollBar().value() < top and text.scale == 1. and dialog.space.scale == source_scale
    close(app, dialog)


def check_title_bar(app):
    # 离屏也构造 Windows 顶栏，检查交给 QWindow 的标志；抓取 QWidget 看不到系统叠绘的标题。
    settings = get_settings()
    for theme, pinned in (("light", False), ("dark", True)):
        apply_theme(app, theme)
        settings.setValue("window/table_topmost", pinned)
        with patch.object(QApplication, "platformName", return_value="windows"):
            dialog = ready_dialog(app)
        button = dialog.space.switches.button("source")
        title = dialog.findChild(QLabel, "WorkbenchTitle")
        point = button.mapTo(dialog, button.rect().center())
        for hidden in (True, False, True, False):
            assert dialog.childAt(point) is button
            assert title.isVisible() and title.text() == dialog.windowTitle() == "GridStruct-V2"
            assert title.width() >= title.sizeHint().width()
            assert title.geometry().right() < point.x() < dialog.chrome._min.x()
            QTest.mouseClick(dialog.windowHandle(), Qt.LeftButton, pos=point)
            flush(app)
            assert ("source" not in dialog.space.cards) == hidden
            assert button.isVisible() and button.isChecked() != hidden
        handle = dialog.windowHandle()
        assert not handle.icon().isNull()
        for index, expected in enumerate((pinned, not pinned, pinned)):
            if index:
                dialog._pin.click()
                flush(app)
            flags = handle.flags()
            assert bool(flags & Qt.WindowStaysOnTopHint) == expected
            assert handle.title() == "GridStruct-V2"
            assert flags & Qt.FramelessWindowHint
            for button in (dialog.chrome._min, dialog.chrome._max, dialog.chrome._close):
                assert dialog.childAt(button.mapTo(dialog, button.rect().center())) is button
                assert dialog.space.y() > button.geometry().bottom()
        close(app, dialog)
    settings.remove("window/table_topmost")


def check_escape_and_size(app):
    image, records = sample()
    dialog = TableDialog([ImagePage(image, records)], initial_mode="table")
    dialog.show()
    flush(app)
    frame = dialog.frameGeometry()
    assert app.screenAt(frame.center()).availableGeometry().contains(frame), frame
    assert dialog.windowTitle() == "GridStruct-V2"
    QTest.keyClick(dialog, Qt.Key_Escape)
    assert dialog.isVisible()
    dialog.apply_analysis(*analyzed(image, records))
    flush(app)
    table = dialog._table
    item = table.item(0, 1)
    table.setCurrentItem(item)
    dialog._table.focus_table()
    table.editItem(item)
    flush(app)
    editor = table.focusWidget()
    editor.insertPlainText("discard")
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    flush(app)
    assert dialog.isVisible() and item.text() == "12O" and table.focusWidget() is not editor
    dialog._preview_amounts()
    assert dialog._amount_preview
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    assert not dialog._amount_preview and dialog.isVisible()
    dialog._canvas.setFocus()
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    assert not table.selectedIndexes() and not dialog._canvas._selected and dialog.isVisible()
    canvas = dialog._canvas
    dialog.space.set_scale(2.)
    start = QPoint(round(320 * canvas.scale), round(155 * canvas.scale))
    review = dialog._review
    review.edit(0, 0, "first")
    review.edit(1, 1, "second")
    review.undo()
    dialog._refresh()
    original = review.document
    assert len(review._undo) == len(review._redo) == 1
    for move in (True, False):
        QTest.mousePress(canvas, Qt.LeftButton, pos=start)
        assert canvas._dragging
        if move:
            QTest.mouseMove(canvas, start + QPoint(12, 0))
            assert canvas.grid != original.grid
        QTest.keyClick(canvas, Qt.Key_Escape)
        QTest.mouseRelease(canvas, Qt.LeftButton, pos=start)
        depths = len(review._undo), len(review._redo)
        assert depths == (1, 1), (move, depths)
        assert canvas.grid == original.grid and review.document == original and review._base is None
    table.selectRow(0)
    selected = table.selectedIndexes()
    button = dialog._tool_buttons[ADD_HORIZONTAL]
    dialog._grid_button.click()
    flush(app)
    assert button.isVisible()
    button.click()
    assert not button.isVisible()
    dialog._grid_button.setFocus()
    assert selected and canvas.tool == ADD_HORIZONTAL
    QTest.keyClick(dialog._grid_button, Qt.Key_Escape)
    assert canvas.tool == SELECT and table.selectedIndexes() == selected
    QTest.keyClick(dialog._grid_button, Qt.Key_Escape)
    assert not table.selectedIndexes()
    dialog._regions_button.click()
    canvas = dialog._canvas
    start = canvas.regions[0].center() * canvas.scale
    QTest.mousePress(canvas, Qt.LeftButton, pos=start)
    QTest.mouseMove(canvas, start + QPoint(10, 0))
    assert canvas.cursor().shape() == Qt.ClosedHandCursor
    QTest.keyClick(canvas, Qt.Key_Escape)
    assert not dialog._regions_mode and dialog._current.rect == Rect(120, 130, 520, 290)
    dialog._regions_button.click()
    canvas = dialog._canvas
    start = QPoint(round(700 * canvas.scale), round(400 * canvas.scale))
    QTest.mousePress(canvas, Qt.LeftButton, pos=start)
    QTest.mouseMove(canvas, start + QPoint(40, 40))
    assert canvas._drag
    QTest.keyClick(canvas, Qt.Key_Escape)
    assert not dialog._regions_mode and dialog.isVisible()
    assert len(dialog._state.tables) == 1 and dialog._state.regions is None
    dialog.set_mode("text")
    text = dialog.text_pane._text
    text.selectAll()
    QTest.keyClick(text, Qt.Key_Escape)
    assert not text.textCursor().hasSelection()
    QTest.keyClick(text, Qt.Key_Escape)
    assert dialog.isVisible()
    close(app, dialog)


def check_live_theme(app):
    settings = get_settings()
    settings.setValue("theme", "light")
    settings.sync()
    apply_theme(app, "light")
    dialog = ready_dialog(app, pages=2)
    dialog.set_mode("text")
    cached = dialog.text_pane
    dialog.show_page(1)
    pane = dialog.text_pane
    text = pane._text
    text.moveCursor(QTextCursor.End)
    text.insertPlainText(" draft")
    cursor = text.textCursor()
    cursor.movePosition(QTextCursor.PreviousWord, QTextCursor.KeepAnchor)
    text.setTextCursor(cursor)
    assert cursor.hasSelection() and text.document().availableUndoSteps()
    dialog.set_mode("table")
    page = dialog.pages[1]
    tokens, (table,) = analyzed(page.image, page.results)
    dialog.apply_analysis(tokens, (table, replace(table, rect=QRect(650, 130, 400, 160))), page=1)
    dialog._tabs.setCurrentIndex(1)
    review = dialog._review
    review.edit(0, 0, "edited")
    dialog._refresh()
    dialog._table.setCurrentCell(1, 1)
    dialog._preview_amounts()
    previous_scale = dialog.space.scale
    dialog.space.set_scale(1.6)
    dialog._area.horizontalScrollBar().setValue(190)
    flush(app)
    assert dialog._amount_preview and review.can_undo and dialog._tabs.currentIndex() == 1
    assert not dialog._copy_button.isEnabled() and dialog._amount_preview_group.isVisible()
    assert dialog.space.scale == previous_scale and text.textCursor().hasSelection()
    assert (0, 1) in review.pending_cells()
    with patch("settings.dialog._read_autostart", return_value=None):
        preferences = SettingsDialog()
    preferences.show()
    flush(app)

    def snapshot():
        cursor = text.textCursor()
        return (dialog.winId(), dialog.mode, dialog._index, dialog._tabs.currentIndex(),
                dialog._table, dialog._canvas, dialog.space, (dialog.space.scale, dialog._area.horizontalScrollBar().value()),
                dialog._selected_cells(), dialog._review.document, len(review._undo),
                dialog._amount_preview.copy(), dialog._amount_preview_group.isVisible(),
                pane._text, text.toPlainText(), pane._document.draft, cursor.position(),
                cursor.anchor(), text.document().availableUndoSteps())

    original = snapshot()

    def verify(mode):
        flush(app)
        assert app.property("theme_mode") == mode and snapshot() == original, mode
        colors = T.THEMES[mode]

        def icon_matches(icon, name, role, kind=QIcon.Normal, state=QIcon.Off, size=T.ICON_SIZE):
            actual = icon.pixmap(QSize(size, size), 1.0, kind, state).toImage()
            expected = tinted_icon(name, colors[role], size).pixmap(QSize(size, size), 1.0).toImage()
            assert actual == expected, (mode, name, role, kind, state)

        icon_matches(dialog._tabs.tabIcon(1), "table", "table_foreground")
        for button, icon in ((dialog._mode_bar.button("table"), "table"),
                             (dialog._mode_bar.button("text"), "mode-text"),
                             (dialog._export, "export"), (dialog._copy_button, "copy"),
                             (dialog._table_picker._back, "chevron-left")):
            assert button._symbol == icon
            assert button.height() == T.WORKBENCH_PILL_HEIGHT
        switch = dialog.space.switches.button("source")
        assert switch.isChecked() and not switch.isEnabled()
        image = switch.grab().toImage()
        assert image.pixelColor(10, image.height() // 2) == QColor(T.GEMINI[mode]["segmentActive"])
        image = dialog._table_picker._back.grab().toImage()
        ink = QColor(T.GEMINI[mode]["text"])
        assert any(abs(image.pixelColor(x, y).lightness() - ink.lightness()) < 30
                   for x in range(image.width()) for y in range(image.height()))
        items = preferences._item("search").parentItem().childItems()
        nav = next(item for item in items if item.objectName() == "nav0")
        assert nav.property("chosen")
        source = nav.findChild(type(nav), "icon0").property("source")
        assert source.toString() == f"image://icons/{mode}/text/settings"
        for editor in (cached._text, text):
            assert any(mark.format.underlineColor() == QColor(colors["pending_line"])
                       for mark in editor.extraSelections()), mode
        # 读实际格子像素，避免只验证主题字段，漏掉代理仍在绘制旧颜色的情况。
        grid = dialog._table
        cursor_color = QColor(colors["table_foreground"])
        for header in (grid.horizontalHeader(), grid.verticalHeader()):
            cursor = header.cursor().pixmap().toImage()
            assert any(cursor.pixelColor(x, y) == cursor_color
                       for y in range(cursor.height()) for x in range(cursor.width())), mode
        rect = grid.visualItemRect(grid.item(0, 1))
        image = grid.viewport().grab(rect).toImage()
        assert image.pixelColor(3, 3) == QColor(colors["table_pending"]), mode
        foreground = QColor(colors["table_pending_foreground"])
        assert any(image.pixelColor(x, y) == foreground
                   for y in range(image.height()) for x in range(image.width())), mode

    verify("light")
    preferences._theme.setCurrentIndex(preferences._theme.findData("dark"))
    verify("dark")
    preferences.reject()
    verify("dark")
    apply_theme(app, "light")
    verify("light")
    with patch("styles.theme._system_is_dark", return_value=False) as dark:
        key = dialog._pin.icon().cacheKey()
        apply_theme(app, "system")
        assert dialog._pin.icon().cacheKey() == key
        dark.return_value = True
        app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
        verify("dark")
        dark.return_value = False
        app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
        verify("light")
    assert get_settings().value("theme") == "dark"
    preferences.deleteLater()
    close(app, dialog)
    apply_theme(app, "dark")
    flush(app)
    assert app.property("theme_mode") == "dark"


def check_legacy_and_render(app):
    legacy = OCRResultDialog([OCRResult(QRect(0, 0, 100, 20), "legacy", .99)])
    assert legacy.mode == "text" and legacy.text_pane._preview.isHidden()
    source = legacy.space.switches.button("source")
    assert not source.isEnabled() and not source.isChecked() and "不含原图" in source.toolTip()
    legacy.show()
    flush(app)
    assert legacy.text_pane._text.width() == legacy.space.cards["result"].width() - 2 * T.SPACE_2
    assert "不含原图" in legacy._mode_bar.button("table").toolTip()
    assert not legacy._mode_bar.button("table").isEnabled(), "纯文字历史开放了无原图表格模式"
    legacy.text_pane._copy_all()
    assert QApplication.clipboard().text() == "legacy"
    close(app, legacy)
    with TemporaryDirectory() as folder, patch("table.controller._submit_next"):
        image, records = sample()
        paths = [str(Path(folder) / name) for name in ("第一页.png", "第二页.png")]
        for path in paths:
            assert image.save(path)
        dialog = open_document(paths=paths)
        assert dialog._source_name.toolTip() == "第一页.png"
        dialog.apply_text_results(records, 0, image)
        dialog.set_mode("text")
        pane = dialog.text_pane
        pane._text.insertPlainText("draft")
        dialog.show_page(1)
        assert dialog._source_name.toolTip() == "第二页.png"
        assert pane._pixmap is None and "第 2 页" in dialog._wait_label.text()
        dialog.show_page(0)
        assert dialog.text_pane is pane and pane._pixmap is not None
        pane._text.undo()
        assert pane._document.draft is None
        close(app, dialog)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for theme in ("light", "dark"):
        apply_theme(app, theme)
        dialog = ready_dialog(app)
        for mode in ("table", "text"):
            dialog.set_mode(mode)
            flush(app)
            if mode == "text":
                copy = dialog.text_pane._copy
                assert copy.grab().toImage().pixelColor(8, 8) == QColor(T.GEMINI[theme]["copy"])
            QTest.qWait(T.MOTION_BASE + 20)
            assert dialog.grab().save(str(OUTPUT / f"{theme}-{mode}.png"))
        close(app, dialog)


def main():
    app = QApplication.instance() or QApplication([])
    install_theme_updates(app)
    if sys.platform == "win32" and app.platformName() == "offscreen":
        # Windows 离屏插件不会自动发现字体，待核格需要实际绘制文字。
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / "arial.ttf"))
    apply_theme(app, "light")
    with TemporaryDirectory() as folder, patch("settings.storage.data_directory", return_value=Path(folder)), \
            patch("table.controller.analyze", side_effect=fake_analyze):
        try:
            for check in (check_entry_and_same_window, check_interrupted_edit_and_shortcuts,
                          check_switch_focus_shortcuts_and_arrows, check_grid_region_and_amount_interrupt,
                          check_pages_late_callback_and_view, check_text_first_pages_and_callbacks,
                          check_polygon_alignment, check_manual_zoom, check_reading, check_title_bar, check_escape_and_size,
                          check_multiple_tables_and_dpr, check_live_theme, check_legacy_and_render):
                check(app)
                print("PASS:", check.__name__, flush=True)
        finally:
            app.aboutToQuit.emit()
    print("Screenshots:", OUTPUT)


if __name__ == "__main__":
    main()
