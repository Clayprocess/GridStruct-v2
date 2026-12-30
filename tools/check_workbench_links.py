"""工作台双向对照。只替换本地模型响应，真实点击、复制、编辑和像素取样。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QTextCursor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QFrame, QHeaderView, QStyle, QStyleOptionSlider, QTableWidget, QTableWidgetItem, QTableWidgetSelectionRange,
)

from styles import apply_theme, tokens as T
from table import TableDialog
from table.model import CellMerge
from tools.check_table_clipboard import merged_dialog
from translation import TranslationError
from translation.service import prompt_for
from tools.check_recognition_workbench import close, flush, ready_dialog, sample, wait
from tools.check_spatial_cards import sample_invoice, top_click

OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "workbench21"


def screenshot(dialog, name):
    QTest.qWait(80)
    flush(app)
    assert dialog.grab().save(str(OUTPUT / f"{dialog._mode}-{name}.png"))


def check_size():
    for bounds in (QRect(2560, 0, 2560, 1400), QRect(0, 0, 800, 600)):
        dialog = TableDialog(sample()[0])
        with patch.object(app.primaryScreen(), "availableGeometry", return_value=bounds):
            dialog.show()
            flush(app)
        assert dialog.size() == (bounds.size() * .8).expandedTo(dialog.minimumSize()), dialog.size()
        assert bounds.contains(dialog.frameGeometry())
        assert (dialog.frameGeometry().center() - bounds.center()).manhattanLength() <= 2, dialog.frameGeometry()
        close(app, dialog)


def translate(text, *args, **kwargs):
    assert len(text) <= 3000 and len(text.encode()) <= 3600
    return {"Purchase summary": "办公用品\n采购明细", "Office supplies": "办公用品",
            "Please review the total.": "请核对合计。", "Item name": "品名", "Unit price": "单价",
            "Hardcover book": "精装书", "Copy paper": "打印纸", "File folders": "文件夹",
            "Mail bags": "邮袋", "Gel pens": "签字笔", "Ink markers": "记号笔", "Label rolls": "标签",
            "Grand total": "合计", "Line total": "金额"}.get(text, text)


def selected_pixels(view, rect):
    if view.window()._mode != "dark":
        return
    image = view.viewport().grab(rect).toImage()
    pixels = {image.pixel(x, y) for x in range(image.width()) for y in range(image.height())}
    palette = T.DARK if isinstance(view, QTableWidget) else T.GEMINI["dark"]
    keys = ("table_selection", "table_selection_text") if isinstance(view, QTableWidget) else ("selected", "text")
    for key in keys:
        assert QColor(palette[key]).rgb() in pixels, (view.objectName(), key)


def check_dark_table():
    table = QTableWidget(1, 1)
    table.setObjectName("ReviewTable")
    table.setFocusPolicy(Qt.NoFocus)
    table.setItem(0, 0, QTableWidgetItem("核对金额"))
    table.show()
    table.selectAll()
    flush(app)
    image = table.viewport().grab(table.visualItemRect(table.item(0, 0))).toImage()
    pixels = {image.pixel(x, y) for x in range(image.width()) for y in range(image.height())}
    bg, fg = (QColor(T.DARK[key]) for key in ("table_selection", "table_selection_text"))
    assert bg.rgb() in pixels and fg.rgb() in pixels

    def luminance(color):
        def linear(v):
            return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
        return .05 + sum(w * linear(v) for w, v in zip((.2126, .7152, .0722), color.getRgbF()))

    assert bg.green() > max(bg.red(), bg.blue()) and fg == QColor(T.GEMINI["dark"]["text"])
    assert luminance(fg) / luminance(bg) >= 7
    close(app, table)


def same_row(dialog, row):
    table, output = dialog._table, dialog.space.panel.output
    centers = []
    for view in (table, output):
        center = view.visualItemRect(view.item(row, 0)).center()
        assert view.viewport().rect().contains(center), (row, view.objectName(), center)
        centers.append(view.viewport().mapTo(dialog, center).y())
    assert centers[0] == centers[1], (row + 1, centers)


def check_table_scroll(app):
    dialog = merged_dialog(app, [(str(i), f"{i * 1111}.00") for i in range(1, 51)], ())
    dialog.resize(1250, 650)
    flush(app)
    switches = dialog.space.switches
    top_click(switches.button("reference"))
    wait(app, lambda: dialog.space.panel.task is None, "长表未完成")
    flush(app)
    table, output = dialog._table, dialog.space.panel.output
    top_click(table.viewport(), table.visualItemRect(table.item(0, 0)).center())
    for row in range(1, 15):
        QTest.keyClick(dialog.windowHandle(), Qt.Key_Down)
        # 每次都等选格联动完成，连续按键会合并多次定位。
        QTest.qWait(110)
        assert table.currentRow() == row and output.itemDelegate().linked == [QRect(0, row, 1, 1)]
        same_row(dialog, row)
    assert table.verticalScrollBar().value() > 0

    bar = output.verticalScrollBar()
    option = QStyleOptionSlider()
    bar.initStyleOption(option)
    handle = bar.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, bar)
    start = bar.mapTo(dialog, handle.center())
    assert dialog.childAt(start) is bar
    end = start + QPoint(0, 90)
    old = bar.value()
    QTest.mousePress(dialog.windowHandle(), Qt.LeftButton, pos=start)
    QTest.mouseMove(dialog.windowHandle(), end)
    QTest.mouseRelease(dialog.windowHandle(), Qt.LeftButton, pos=end)
    dragged = bar.value()
    QTest.qWait(150)
    assert old < dragged == bar.value() == table.verticalScrollBar().value()
    same_row(dialog, output.rowAt(output.viewport().height() // 2))

    for hidden, visible in (("result", output), ("reference", table)):
        top_click(switches.button(hidden))
        flush(app)
        visible.verticalScrollBar().setValue(517 if hidden == "result" else 730)
        flush(app)
        offset = visible.verticalScrollBar().value()
        top_click(switches.button(hidden))
        flush(app)
        assert table.verticalScrollBar().value() == bar.value() == offset
        same_row(dialog, visible.rowAt(60))
    table.setFocus()
    QTest.keyClick(dialog.windowHandle(), Qt.Key_End, Qt.ControlModifier)
    QTest.qWait(110)
    same_row(dialog, 49)
    assert table.verticalScrollBar().value() == bar.maximum() == bar.value()
    dialog.resize(1250, 740)
    flush(app)
    same_row(dialog, 49)
    assert table.verticalScrollBar().value() == bar.maximum() == bar.value()
    # 整格能放下一行，扣掉样式留白后必须折行，两栏应与显式换行时一样高。
    phrase = "Logistics Delivery"
    output.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
    output.setColumnWidth(1, output.fontMetrics().horizontalAdvance(phrase) + T.SPACE_2)
    output.item(49, 1).setText(phrase.replace(" ", "\n"))
    flush(app)
    wrapped = output.rowHeight(49)
    output.item(49, 1).setText(phrase)
    flush(app)
    assert table.rowHeight(49) == output.rowHeight(49) == wrapped > output.rowHeight(48)
    close(app, dialog)


def check_table():
    image, result = sample_invoice()
    dialog = TableDialog(image, initial_mode="table")
    dialog.apply_analysis(result.tokens, (result,))
    dialog.resize(1520, 800)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    table, space = dialog._table, dialog.space
    table.setCurrentCell(1, 0)
    table.setRangeSelected(QTableWidgetSelectionRange(1, 0, 2, 1), True)
    original = table.selectedIndexes()
    dialog.space.switches.button("reference").click()
    panel = space.panel
    wait(app, lambda: panel.task is None, "整表未完成")
    output = panel.output
    assert len(panel.cells) == 36 and output.item(8, 0).text() == "合计"
    assert table.selectedIndexes() == original and not output.selectedIndexes()
    assert any(area.contains(1, 2) for area in output.itemDelegate().linked)
    table.copy_selection()
    assert "Hardcover book" in app.clipboard().text() and "Copy paper" in app.clipboard().text()
    screenshot(dialog, "table-selection")
    selected_pixels(table, table.visualRect(table.model().index(1, 0)))
    if dialog._mode == "dark":
        bg = QColor(T.DARK["table_header"])
        for header, section in ((table.horizontalHeader(), 0), (table.verticalHeader(), 1)):
            rect = header.viewport().rect()
            if header.orientation() == Qt.Horizontal:
                rect.setWidth(header.sectionSize(section))
            else:
                rect.setTop(header.sectionViewportPosition(section))
                rect.setHeight(header.sectionSize(section))
            image = header.viewport().grab(rect).toImage()
            assert sum(image.pixel(x, y) == bg.rgb() for x in range(image.width())
                       for y in range(image.height())) > image.width() * image.height() / 2
        image = output.viewport().grab().toImage()

        def fill(row):
            point = output.visualRect(output.model().index(row, 0)).topRight() + QPoint(-5, 4)
            return image.pixelColor(point * image.devicePixelRatio()).lightness()
        assert fill(1) > fill(4) + 15
    for view, peer, row in ((output, table, 4), (table, output, 6)):
        pos = view.visualRect(view.model().index(row, 0)).center()
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
        flush(app)
        assert peer.itemDelegate().linked == [QRect(0, row, 1, 1)]
        assert not view.itemDelegate().linked
        if view is output:
            assert table.selectedIndexes() == original
            screenshot(dialog, "table-reverse")
            selected_pixels(view, view.visualRect(view.currentIndex()))
    dialog.resize(840, 410)
    flush(app)
    for view, peer in ((output, table), (table, output)):
        for row, scroll in ((8, view.scrollToBottom), (0, view.scrollToTop)):
            scroll()
            flush(app)
            assert peer.verticalScrollBar().maximum() == view.verticalScrollBar().maximum() > 0
            assert not peer.viewport().rect().contains(peer.visualItemRect(peer.item(8 - row, 0)).center())
            same_row(dialog, row)
            top_click(view.viewport(), view.visualItemRect(view.item(row, 0)).center())
            QTest.qWait(180)
            assert peer.itemDelegate().linked == [QRect(0, row, 1, 1)]
            same_row(dialog, row)
    table.editItem(table.currentItem())
    flush(app)
    assert not space.panel and not table.itemDelegate().linked
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    close(app, dialog)


def marked_text(view):
    # 翻译结束与联动重绘分两次投递。等本轮刷新落到实际选区，避免读到上一轮高亮。
    link = view.window().space.link
    wait(app, lambda: not link.refresh.isActive() and view.extraSelections(), "双向定位高亮未到达")
    selections = view.extraSelections()
    return selections[-1].cursor.selectedText()


def check_text(mode):
    dialog = ready_dialog(app)
    try:
        check_text_links(dialog, mode)
    finally:
        close(app, dialog)


def check_text_links(dialog, mode):
    dialog.set_mode("text")
    pane = dialog.text_pane
    editor = pane._text
    text = "Purchase summary\nOffice supplies\n\nPlease review the total."
    editor.selectAll()
    editor.insertPlainText(text)
    editor.moveCursor(QTextCursor.Start)
    editor.moveCursor(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
    undo = editor.document().availableUndoSteps()
    dialog.space.switches.button("reference").click()
    panel = dialog.space.panel
    wait(app, lambda: panel.task is None, "全文未完成")
    output = panel.output
    assert output.toPlainText() == "办公用品\n采购明细\n办公用品\n\n请核对合计。", output.toPlainText()
    assert marked_text(output) == "办公用品\u2029采购明细"
    editor.setFocus()
    screenshot(dialog, "text-selection")
    selected_pixels(editor, editor.viewport().rect())
    apply_theme(app, "light" if dialog._mode == "dark" else "dark")
    flush(app)
    assert marked_text(output) == "办公用品\u2029采购明细"
    apply_theme(app, mode)
    flush(app)
    for view, peer, number, marked in ((output, editor, 1, "Purchase summary"),
                                       (editor, output, 3, "请核对合计。")):
        cursor = QTextCursor(view.document().findBlockByNumber(number))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.cursorRect(cursor).center())
        flush(app)
        assert marked_text(peer) == marked
        if view is output:
            assert editor.textCursor().selectedText() == "Purchase summary"
            view.selectAll()
            flush(app)
            assert marked_text(editor).replace("\u2029", "\n") == text
            screenshot(dialog, "text-reverse")
            selected_pixels(view, view.viewport().rect())
    assert editor.document().availableUndoSteps() == undo
    editor.insertPlainText("new")
    assert not dialog.space.panel
    editor.undo()
    assert editor.toPlainText() == text
    editor.selectAll()
    editor.insertPlainText("超长段落。" * 1000 + "\nOffice supplies")
    dialog.space.switches.button("reference").click()
    panel = dialog.space.panel
    wait(app, lambda: panel.task is None, "长文分段未完成")
    assert panel.output.toPlainText() == "超长段落。" * 1000 + "\n办公用品"


def check_positions():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    editor = pane._text
    editor.setFocus()
    editor.selectAll()
    QTest.keyClick(editor, Qt.Key_Return)
    editor.insertPlainText("𠀀Alpha")
    QTest.keyClick(editor, Qt.Key_Return, Qt.ShiftModifier)
    QTest.keyClicks(editor, "Bravo")
    editor.insertPlainText("\n\n\nCharlie")
    assert editor.document().toRawText() == "\u2029𠀀Alpha\u2028Bravo\u2029\u2029\u2029Charlie", repr(editor.document().toRawText())
    gate = Event()

    def model(text, *args, **kwargs):
        result = "译𠀀\u2029甲" if text == "𠀀Alpha" else "译" + text
        kwargs["on_delta"](result)
        if text == "Charlie":
            gate.wait(6)
        return result

    with patch("translation.TranslationClient.translate", side_effect=model):
        dialog.space.switches.button("reference").click()
        panel = dialog.space.panel
        wait(app, lambda: "译Charlie" in panel.output.toPlainText(), "流式换行")
        editor.setFocus()
        editor.setTextCursor(editor.document().find("Bravo"))
        flush(app)
        assert marked_text(panel.output) == "译Bravo"
        gate.set()
        wait(app, lambda: panel.task is None, "软换行翻译")
    output = panel.output
    assert output.toPlainText() == "\n译𠀀\n甲\n译Bravo\n\n\n译Charlie"
    for view, peer, prefix in ((editor, output, "译"), (output, editor, "")):
        for word in ("Charlie", "Bravo"):
            cursor = view.document().find(word)
            cursor.clearSelection()
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.cursorRect(cursor).center())
            flush(app)
            assert marked_text(peer) == prefix + word
        view.setFocus()
        view.selectAll()
        flush(app)
        assert marked_text(peer) == peer.document().toRawText().lstrip("\u2029")
        cursor = view.textCursor()
        end = cursor.position()
        blank = view.document().lastBlock().previous().previous().position()
        for start, stop in ((end, blank), (blank, end)):
            cursor.setPosition(start)
            cursor.setPosition(stop, QTextCursor.KeepAnchor)
            view.setTextCursor(cursor)
            flush(app)
            assert marked_text(peer) == prefix + "Charlie"
            assert view.textCursor().anchor() == start
    editor.selectAll()
    editor.insertPlainText("  \n")
    dialog.space.switches.button("reference").click()
    panel = dialog.space.panel
    assert not panel.task and not panel.copy.isEnabled() and "没有可翻译" in panel.status.text()
    close(app, dialog)


def check_late(zoom, output_focus):
    gate = Event()

    def slow(text, *args, **kwargs):
        if output_focus and text == "Line 0":
            kwargs["on_delta"]("译Line")
            gate.wait(6)
            kwargs["on_delta"](" 0")
        else:
            if not output_focus and text == "Line 1":
                gate.wait(6)
            kwargs["on_delta"]("译" + text)
        return "译" + text

    dialog = ready_dialog(app)
    dialog.set_mode("text")
    editor = dialog.text_pane._text
    editor.selectAll()
    editor.insertPlainText("\n".join(f"Line {i}" for i in range(160)))
    editor.moveCursor(QTextCursor.Start)
    flush(app)
    space = dialog.space
    with patch("translation.TranslationClient.translate", side_effect=slow):
        dialog.space.switches.button("reference").click()
        panel = space.panel
        wait(app, panel.copy.isEnabled, "第一段未到")
        if output_focus:
            output = panel.output
            wait(app, lambda: output.toPlainText() == "译Line", "第一段未排空")
            space.show_card("reference")
            cursor = QTextCursor(output.document())
            cursor.movePosition(QTextCursor.End)
            pos = output.cursorRect(cursor).center()
            assert space.childAt(output.viewport().mapTo(space, pos)) is output.viewport()
            QTest.mouseClick(output.viewport(), Qt.LeftButton, pos=pos)
            assert output.hasFocus() and output.textCursor().position() == 5, (str(app.focusWidget()), output.textCursor().position())
        else:
            editor.setFocus()
            cursor = QTextCursor(editor.document().findBlockByNumber(140))
            cursor.setPosition(editor.document().findBlockByNumber(142).position() + 4, QTextCursor.KeepAnchor)
            editor.setTextCursor(cursor)
        flush(app)
        QTest.qWait(160)
        view = dialog.text_pane.preview.viewport()
        space.set_scale(1.5)
        flush(app)
        def position():
            return space.scale, dialog.text_pane.preview.mapToScene(view.rect().center())
        before = position()
        point = view.rect().center()
        if zoom:
            wheel = QWheelEvent(point, view.mapToGlobal(point), QPoint(), QPoint(0, 120),
                                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
            app.sendEvent(view, wheel)
            assert space.scale == 1.5 * 1.08
        else:
            QTest.mousePress(view, Qt.MiddleButton, pos=point)
            QTest.mouseMove(view, point + QPoint(0, 120))
            QTest.mouseRelease(view, Qt.MiddleButton, pos=point + QPoint(0, 120))
        QTest.qWait(170)
        moved = position()
        assert moved != before
        gate.set()
        wait(app, lambda: panel.task is None, "延迟译文")
        QTest.qWait(220)
        assert position() == moved, (moved, position())
        if output_focus:
            assert output.hasFocus() and output.textCursor().position() == 5, (str(app.focusWidget()), output.textCursor().position())
            assert marked_text(editor) == "Line 0"
            target = "Line 150"
        else:
            assert marked_text(panel.output) == "译Line 140\u2029译Line 141\u2029译Line 142"
            target = "Line 3"
        panel.output.setFocus()
        panel.output.setTextCursor(panel.output.document().find("译" + target))
        QTest.qWait(220)
        assert position() == moved and marked_text(editor) == target
        assert editor.viewport().rect().contains(editor.cursorRect(editor.document().find(target)).center())
    close(app, dialog)


def check_long_cells():
    def limited(text, source, target, *args, **kwargs):
        prompt_for(text, source, target)
        return "译" + text

    long = "Long cell " * 320
    wide = "中文" * 640
    rows = [(long, "", "Next item"), (wide, "123.00", "AB-CD"), ("Привет", "Last item", "")]
    dialog = merged_dialog(app, rows, (CellMerge(0, 0, 1, 2),))
    table = dialog._table
    table.setCurrentCell(0, 2)
    review = dialog._review
    snapshot = review.document, tuple(review._undo), tuple(review._redo)
    with patch("translation.TranslationClient.translate", side_effect=limited):
        dialog.space.switches.button("reference").click()
        panel = dialog.space.panel
        wait(app, lambda: panel.task is None, "合并长格")
    output = panel.output
    assert output.columnSpan(0, 0) == 2
    for row, text in enumerate((long, wide)):
        result = output.item(row, 0).text()
        assert result.count("译") >= 2 and result.replace("译", "") == text
    assert output.item(0, 2).text() == "译Next item" and output.item(2, 1).text() == "译Last item"
    assert output.item(2, 0).text() == "Привет" and "A3" in panel.status.text()
    assert output.item(1, 1).text() == "123.00" and output.item(1, 2).text() == "AB-CD"
    with patch("translation.TranslationClient.translate", side_effect=["第一段", TranslationError("服务断开")]) as client:
        panel.retry.click()
        wait(app, lambda: panel.task is None, "服务断开后未中止")
        assert client.call_count == 2 and "A1" in panel.error.text() and "服务断开" in panel.error.text()
        assert not output.item(0, 2).text()

    started = Event()

    def cancel_second(text, source, target, cancel, **kwargs):
        if started.is_set():
            cancel.wait(4)
        started.set()
        return "已到"

    with patch("translation.TranslationClient.translate", side_effect=cancel_second) as client:
        panel.retry.click()
        wait(app, lambda: client.call_count == 2, "长格未拆段")
        panel.cancel.click()
        wait(app, lambda: panel._session.active is None, "取消后任务仍在执行")
        assert client.call_count == 2 and "已取消" in panel.status.text() and not output.item(0, 2).text()
    assert (review.document, tuple(review._undo), tuple(review._redo)) == snapshot
    close(app, dialog)
    dialog = merged_dialog(app, [("", " "), ("", "")], ())
    dialog.space.switches.button("reference").click()
    panel = dialog.space.panel
    assert not panel.task and not panel.copy.isEnabled() and "表格为空" in panel.status.text()
    close(app, dialog)


def check_text_overlap():
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    source = pane._text
    source.selectAll()
    source.insertPlainText("Alpha\nBravo\nCharlie\nDelta")
    undo = source.document().availableUndoSteps()
    source.selectAll()
    dialog.space.switches.button("reference").click()
    panel = dialog.space.panel
    wait(app, lambda: panel.task is None, "文字联动")
    for view, peer in ((panel.output, source), (source, panel.output)):
        for partial in (False, True):
            peer.setFocus()
            peer.selectAll()
            if partial:
                cursor = peer.textCursor()
                cursor.setPosition(2)
                cursor.setPosition(9, QTextCursor.KeepAnchor)
                peer.setTextCursor(cursor)
            peer.copy()
            copied = app.clipboard().text()
            selection = peer.textCursor().selectedText()
            images = []
            for word in ("Alpha", "Bravo"):
                cursor = view.document().find(word)
                cursor.setPosition(cursor.selectionStart() + 2)
                point = view.cursorRect(cursor).center()
                viewport = view.viewport()
                dialog.space.show_card("reference" if view is panel.output else "result")
                assert dialog.space.childAt(viewport.mapTo(dialog.space, point)) is viewport
                QTest.mouseClick(viewport, Qt.LeftButton, pos=point)
                flush(app)
                assert marked_text(peer) == word
                assert peer.textCursor().selectedText() == selection
                peer.copy()
                assert copied == app.clipboard().text()
                images.append(peer.viewport().grab(QRect(0, 0, 3, peer.viewport().height())).toImage())
            before, after = images
            delta = sum(before.pixel(x, y) != after.pixel(x, y)
                        for x in range(before.width()) for y in range(before.height()))
            assert delta > 0, (peer.objectName(), partial)
            if peer is source and not partial:
                screenshot(dialog, "text-overlap")
    assert source.document().availableUndoSteps() == undo
    panel.close()
    flush(app)
    assert not source.viewport().findChildren(QFrame, "ReferenceEdge")
    close(app, dialog)


def check_overlap():
    dialog = merged_dialog(app, [("Office supplies", ""), ("File folders", "Copy paper")],
                           (CellMerge(0, 0, 1, 2),))
    dialog.resize(1600, 820)
    flush(app)
    table = dialog._table
    table.selectAll()
    table.copy_selection()
    copied = app.clipboard().text()
    dialog.space.switches.button("reference").click()
    panel = dialog.space.panel
    wait(app, lambda: panel.task is None, "合并格联动")
    for view, peer in ((panel.output, table), (table, panel.output)):
        peer.selectAll()
        selection = peer.selectedIndexes()
        images = []
        for row, col in ((0, 0), (1, 1)):
            pos = view.visualItemRect(view.item(row, col)).center()
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
            flush(app)
            assert peer.selectedIndexes() == selection
            images.append([peer.viewport().grab(peer.visualItemRect(peer.item(i, i))).toImage() for i in (0, 1)])
        for before, after in zip(*images):
            changed = sum(before.pixel(x, y) != after.pixel(x, y)
                          for x in range(before.width()) for y in range(before.height()))
            assert changed > before.width(), (peer.objectName(), changed)
        if peer is table:
            peer.copy_selection()
            assert app.clipboard().text() == copied
            screenshot(dialog, "table-overlap")
    close(app, dialog)


def run_checks():
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with (patch("settings.get_settings", return_value=settings),
              patch("translation.is_installed", return_value=True),
              patch("translation.TranslationClient.translate", side_effect=translate)):
            apply_theme(app, "light")
            check_size()
            check_positions()
            check_long_cells()
            for zoom in (False, True):
                for output_focus in (False, True):
                    check_late(zoom, output_focus)
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                check_text_overlap()
                check_overlap()
                check_table_scroll(app)
                check_table()
                check_text(mode)
            check_dark_table()


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    try:
        run_checks()
    finally:
        app.closeAllWindows()
        flush(app)
        # 断言失败时也要在 Qt 退出前释放离屏剪贴板持有的 MIME 数据。
        app.clipboard().clear()
        app.aboutToQuit.emit()
    print("PASS: 软换行与空段、长格、重叠选区实绘、迟到译文、复制、撤销与通用表格对比度")
