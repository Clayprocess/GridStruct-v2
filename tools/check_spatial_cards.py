"""工作台分栏、编辑中断和原生滚动回归。"""
from dataclasses import replace
import gc
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import weakref
from xml.etree import ElementTree as ET
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QInputMethodEvent, QKeyEvent, QPainter, QScreen, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from styles import apply_theme, tokens as T
from table import TableDialog, open_table
from table.editor import SELECT
from table.analysis import TableResult
from table.grid import Candidate, Suggestion
from table.model import GridSpec, Rect, Token
from table.pages import collect_pages
from tools.check_recognition_workbench import analyzed, ready_dialog, close, flush, sample, wait
from tools.check_table_clipboard import merged_dialog


OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "video-wb"


class KeyProbe(QObject):
    def __init__(self, editor):
        super().__init__(editor)
        self.keys = []
        editor.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress:
            self.keys.append(event.key())
        return False


def check_input(app):
    for mode in ("table", "text"):
        dialog = ready_dialog(app)
        space = dialog.space
        if mode == "table":
            table = dialog._table
            item = table.currentItem()
            old = item.text()
            table.editItem(item)
            editor = app.focusWidget()
        else:
            dialog.set_mode(mode)
            pane = dialog.text_pane
            editor = pane._text
            editor.setFocus()
        flush(app)
        probe = KeyProbe(editor)
        app.sendEvent(editor, QInputMethodEvent("zhong", []))
        assert space.composing
        original = space.scale
        QTest.keyClick(editor, Qt.Key_0, Qt.ControlModifier)
        assert space.scale == original
        probe.keys.clear()
        keys = [Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape]
        for key in keys:
            QTest.keyClick(editor, key)
            flush(app)
            assert editor.hasFocus() and space.composing
        assert probe.keys == keys
        app.sendEvent(editor, QInputMethodEvent())
        assert not space.composing
        if mode == "table":
            assert item.text() == old and table.currentItem() is item
            QTest.keyClick(editor, Qt.Key_Escape)
            close(app, dialog)
            continue

        editor.setPlainText("Amount: 120.00")
        for commit in ("", "中", ""):
            before = editor.toPlainText()
            editor.moveCursor(editor.textCursor().MoveOperation.Start)
            app.sendEvent(editor, QInputMethodEvent("zhong", []))
            assert space.composing
            dialog._mode_bar.button("text").setFocus()
            flush(app)
            assert not editor.hasFocus() and not space.composing
            event = QInputMethodEvent()
            event.setCommitString(commit)
            app.sendEvent(editor, event)
            flush(app)
            with patch("ocr.dialog.show_toast"):
                pane._copy_all()
            assert editor.toPlainText() == pane._document.text() == app.clipboard().text() == commit + before
            assert not space.composing
            editor.setFocus()
        QTest.keyClicks(editor, "A B")
        assert "A B" in pane._document.draft
        close(app, dialog)


def check_hit(space, button):
    point = button.mapTo(space, button.rect().center())
    assert space.childAt(point) is button, (button.text(), point, space.childAt(point))


def check_release(app):
    def cycle():
        image, records = sample()
        dialog = TableDialog(image, initial_mode="table")
        dialog.resize(1500, 850)
        dialog.show()
        flush(app)
        dialog.apply_analysis(*analyzed(image, records))
        flush(app)
        space = dialog.space
        space.pan(QPoint(4, 4))
        flush(app)
        assert not dialog.pages[0].image.isNull() and space.splitter.size().isValid()
        refs = tuple(weakref.ref(obj) for obj in (
            dialog, space, dialog.pages[0].image, space.splitter, dialog._tool_buttons[SELECT]))
        dialog.close()
        flush(app)
        return refs

    closed = [cycle() for _ in range(12)]
    flush(app)
    gc.collect()
    retained = [sum(ref() is not None for ref in column) for column in zip(*closed)]
    assert retained == [0] * 5, ("窗口、画布、原图、分栏、选择工具", retained)


def check_focus(app, mode, dialog):
    def luminance(color):
        def linear(v):
            return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
        return .05 + sum(w * linear(v) for w, v in zip((.2126, .7152, .0722), color.getRgbF()))

    colors = T.GEMINI[mode]
    focus = QColor(colors["workbenchFocus"])
    assert focus.saturation() == 0
    for key in ("sheet", "selected", "pill"):
        a, b = luminance(focus), luminance(QColor(colors[key]))
        assert max(a, b) / min(a, b) >= 3
    for widget in (dialog._page_input, dialog._mode_bar.button("table"), dialog.space.switches.button("result")):
        widget.setFocus()
        QTest.keyClick(widget, Qt.Key_Tab)
        QTest.keyClick(app.focusWidget(), Qt.Key_Backtab)
        flush(app)
        assert widget.hasFocus()
        image = widget.grab().toImage()
        if widget is not dialog._page_input:
            # 分段焦点线跨两列半像素。先核对实际边缘，再用两倍分辨率检查实心线的精确颜色。
            edge = image.pixelColor(image.width() // 2, round(T.WORKBENCH_TRACK_INSET * image.devicePixelRatio()))
            assert abs(edge.lightness() - QColor(colors["segmentActive"]).lightness()) >= 40
            image = QImage(widget.size() * 2, QImage.Format_ARGB32)
            image.setDevicePixelRatio(2)
            image.fill(Qt.transparent)
            widget.render(image)
        pixels = {image.pixel(x, y) for x in range(image.width()) for y in range(image.height())}
        assert focus.rgb() in pixels and QColor(T.THEMES[mode]["table_focus"]).rgb() not in pixels
    dialog._table.setFocus()


def exported_sheet(app, name):
    path = OUTPUT / f"{name}.xlsx"
    with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "xlsx")), patch("table.dialog.show_toast"):
        QTest.keyClick(app.focusWidget(), Qt.Key_S, Qt.ControlModifier)
    return read_sheet(path, 1)


def sheet_values(archive, page):
    strings = ["".join(node.itertext()) for node in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
    cells = ET.fromstring(archive.read(f"xl/worksheets/sheet{page}.xml")).findall(".//{*}c")
    return {cell.get("r"): strings[int(cell.findtext("{*}v"))] if cell.get("t") == "s"
            else cell.findtext("{*}v") for cell in cells}


def sheet_cells(archive, page):
    styles = ET.fromstring(archive.read("xl/styles.xml"))
    num_fmts = {int(node.get("numFmtId")): node.get("formatCode")
                for node in styles.findall(".//{*}numFmts/{*}numFmt")}
    xfs = styles.findall(".//{*}cellXfs/{*}xf")
    cells = ET.fromstring(archive.read(f"xl/worksheets/sheet{page}.xml")).findall(".//{*}c")
    result = {}
    for cell in cells:
        fmt_id = int(xfs[int(cell.get("s"))].get("numFmtId"))
        result[cell.get("r")] = (cell.get("t"), cell.findtext("{*}v"), num_fmts.get(fmt_id))
    return result


def read_sheet(path, page):
    with ZipFile(path) as archive:
        assert not archive.testzip()
        values = sheet_values(archive, page)
        sheet = f"sheet{page}.xml"
        # comments1 可能属于第二页，按各表自己的关系文件寻址。
        links = ET.fromstring(archive.read(f"xl/worksheets/_rels/{sheet}.rels"))
        target = next(link.get("Target") for link in links if link.get("Type").endswith("/comments"))
        comments = ET.fromstring(archive.read("xl/" + target.removeprefix("../")))
        return values, {item.get("ref"): "".join(item.itertext()) for item in comments.findall(".//{*}comment")}


def top_click(widget, point=None, *, double=False):
    window = widget.window()
    pos = widget.mapTo(window, point or widget.rect().center())
    assert window.childAt(pos) is widget, (widget, window.childAt(pos))
    if double:
        QTest.mouseDClick(window.windowHandle(), Qt.LeftButton, pos=pos)
        QTest.mouseRelease(window.windowHandle(), Qt.LeftButton, pos=pos)
    else:
        QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=pos)


def two_page_dialog(app, width, height):
    paths = []
    for page in (1, 2):
        path = OUTPUT / f"input{page}.png"
        assert sample(f"Page{page}")[0].save(str(path))
        paths.append(str(path))
    pages, errors = collect_pages(paths, app)
    assert not errors
    dialog = TableDialog(pages, initial_mode="table")
    for index, page in enumerate(pages):
        page.results = sample(f"Page{index + 1}")[1]
        dialog.apply_analysis(*analyzed(page.render(), page.results), page=index)
    dialog.resize(width, height)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    return dialog


def check_two_page_export(app, name):
    first = exported_sheet(app, name)
    for page, (values, notes) in enumerate((first, read_sheet(OUTPUT / f"{name}.xlsx", 2)), 1):
        assert values["A1"] == f"Page{page}" and values["B1"] == "12O" and "请人工核对" in notes["B1"]


def check_edge_deletion(app):
    dialog = two_page_dialog(app, 920, 500)
    try:
        top_click(dialog._table.viewport(), dialog._table.visualItemRect(dialog._table.item(0, 1)).center())
        for page in (1, 0):
            dialog.show_page(page)
            flush(app)
            dialog.space.toggle("result")
            flush(app)
            QTest.keyClick(app.focusWidget(), Qt.Key_Delete)
            dialog.space.toggle("result")
            flush(app)
            dialog._table.setFocus()
        check_two_page_export(app, "fold")
        dialog.set_mode("text")
        flush(app)
        editor = dialog.text_pane._text
        editor.setFocus()
        text = "Invoice 120.00\n" * 80
        editor.selectAll()
        editor.insertPlainText(text)
        cursor = editor.textCursor()
        cursor.setPosition(len(text) // 2)
        editor.setTextCursor(cursor)
        flush(app)
        steps = editor.document().availableUndoSteps()
        bar = editor.verticalScrollBar()
        for ime in (False, True):
            bar.setValue(bar.value() + editor.cursorRect().top())
            previous = editor.textCursor()
            previous.movePosition(previous.MoveOperation.PreviousCharacter)
            assert editor.viewport().rect().contains(editor.cursorRect())
            assert editor.cursorRect(previous).bottom() < 0
            if ime:
                event = QInputMethodEvent()
                event.setCommitString("9", -1, 1)
                app.sendEvent(editor, event)
            else:
                QTest.keyClick(editor, Qt.Key_Backspace)
            flush(app)
            assert editor.toPlainText() == dialog.text_pane._document.text() == text
            assert editor.document().availableUndoSteps() == steps
            assert editor.viewport().rect().contains(editor.cursorRect(previous))
        QTest.keyClick(editor, Qt.Key_Backspace)
        pos = len(text) // 2
        assert editor.toPlainText() == text[:pos-1] + text[pos:]
        QTest.keyClick(editor, Qt.Key_Z, Qt.ControlModifier)
        assert editor.toPlainText() == text
    finally:
        close(app, dialog)


def check_text_menu(app):
    dialog = two_page_dialog(app, 920, 720)
    dialog.set_mode("text")
    flush(app)
    editor = dialog.text_pane._text
    clip = app.clipboard()
    text = "Invoice\n" * 90 + "No. 107\n-123.01"

    def choose(name):
        point = editor.viewport().mapTo(dialog, QPoint(15, 10))
        assert dialog.childAt(point) is editor.viewport()
        QTest.mouseClick(dialog.windowHandle(), Qt.RightButton, pos=point)
        flush(app)
        menu = app.activePopupWidget()
        action = next(a for a in menu.actions() if a.objectName() == "edit-" + name)
        assert action.isEnabled()
        QTest.mouseClick(menu.windowHandle(), Qt.LeftButton, pos=menu.actionGeometry(action).center())
        dialog.activateWindow()
        flush(app)

    try:
        top_click(editor.viewport(), QPoint(14, 12))
        clip.setText(text)
        QTest.keyClick(editor, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClick(editor, Qt.Key_V, Qt.ControlModifier)
        for _ in range(7):
            QTest.keyClick(editor, Qt.Key_Left, Qt.ShiftModifier)
        flush(app)
        doc = editor.document()
        steps = doc.availableUndoSteps()
        for name in ("copy", "cut", "delete", "paste"):
            editor.verticalScrollBar().setValue(0)
            assert not editor.viewport().rect().contains(editor.cursorRect())
            clip.setText("999")
            choose(name)
            assert clip.text() == ("-123.01" if name == "copy" else "999")
            assert doc.availableUndoSteps() == steps and editor.textCursor().selectedText() == "-123.01"
            assert editor.toPlainText() == dialog.text_pane._document.text() == text
            if name != "copy":
                assert editor.viewport().rect().contains(editor.cursorRect().center())
        for key, index in ((Qt.Key_Right, 1), (Qt.Key_Left, 0)):
            QTest.keyClick(app.focusWidget(), key, Qt.AltModifier)
            flush(app)
            assert dialog._index == index
        path = OUTPUT / "menu.txt"
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "txt")), patch("table.dialog.show_toast"):
            QTest.keyClick(app.focusWidget(), Qt.Key_S, Qt.ControlModifier)
        assert path.read_text() == text
        choose("paste")
        assert editor.toPlainText() == text.replace("-123.01", "999")
        choose("undo")
        assert editor.toPlainText() == dialog.text_pane._document.text() == text
    finally:
        close(app, dialog)


def check_amount_pixels(app, mode):
    dialog = ready_dialog(app)
    dialog.resize(920, 720)
    space, table = dialog.space, dialog._table
    table.setCurrentCell(1, 1)
    table.setFocus()
    flush(app)
    space.set_scale(.45, QPoint())
    space.show_card("result")
    flush(app)
    try:
        for raw, expected in (("12345678.90", "12,345,678.90"), ("1234567.89", "1,234,567.89"),
                              ("-12345678.90", "-12,345,678.90"), ("1,234", None)):
            item = table.item(1, 1)
            point = table.viewport().mapTo(dialog, table.visualItemRect(item).center())
            assert dialog.childAt(point) is table.viewport()
            QTest.mouseDClick(dialog.windowHandle(), Qt.LeftButton, pos=point)
            editor = app.focusWidget()
            editor.selectAll()
            QTest.keyClicks(editor, raw)
            table.setFocus()
            flush(app)
            before = dialog._review.document
            assert before.cell(1, 1).text == raw
            width = table.columnWidth(1)
            check_hit(space, dialog._amount_button)
            QTest.mouseClick(dialog._amount_button, Qt.LeftButton)
            flush(app)
            QTest.keyClick(app.focusWidget(), Qt.Key_Plus, Qt.ControlModifier)
            assert space.scale == .45 and dialog._review.document == before
            rect = table.visualItemRect(item)
            assert table.viewport().visibleRegion().boundingRect().contains(rect)
            actual = table.viewport().grab().toImage()
            ratio = actual.devicePixelRatio()
            bounds = QRect(rect.topLeft() * ratio, rect.size() * ratio)
            assert actual.copy(bounds).save(str(OUTPUT / f"{mode}-amount-{raw}.png"))
            # 用不裁剪的完整字符串独立实绘，逐像素检查前后金额、箭头、负号和歧义问号。
            font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
            font.setPixelSize(T.FONT_SM)
            lines = (raw, "→ " + expected) if expected else (raw + " ?",)
            reference = QImage(actual.size(), QImage.Format_RGB32)
            reference.setDevicePixelRatio(ratio)
            bg = actual.pixelColor(bounds.left() + 2, bounds.center().y())
            reference.fill(bg)
            with QPainter(reference) as painter:
                painter.setFont(font)
                for n, text in enumerate(lines):
                    assert rect.width() >= painter.fontMetrics().horizontalAdvance(text) + 2 * T.SPACE_2
                    height = rect.height() // len(lines)
                    row = QRect(0, rect.y() + n * height, rect.right() + 1 - T.SPACE_2, height)
                    painter.drawText(row, Qt.AlignRight | Qt.AlignVCenter, text)
            for y in range(bounds.top() + 1, bounds.bottom()):
                for x in range(bounds.left() + 1, bounds.right()):
                    if reference.pixelColor(x, y) != bg:
                        assert actual.pixelColor(x, y) != bg, (mode, raw, x, y)
            assert dialog._amount_apply.isEnabled() == bool(expected)
            action = dialog._amount_apply if expected else dialog._amount_cancel
            check_hit(space, action)
            QTest.mouseClick(action, Qt.LeftButton)
            flush(app)
            assert table.columnWidth(1) == width and not dialog._amount_preview
            assert dialog._review.document.cell(1, 1).text == (expected or raw)
            values, notes = exported_sheet(app, f"{mode}-amount-{raw}")
            with ZipFile(OUTPUT / f"{mode}-amount-{raw}.xlsx") as archive:
                cells = sheet_cells(archive, 1)
            if expected:
                assert values["B2"] == raw and cells["B2"] == (None, raw, "#,##0.00"), (raw, cells["B2"])
            else:
                assert values["B2"] == raw and cells["B2"][0] == "s" and cells["B2"][2] == "@", (raw, cells["B2"])
            assert "B1" in notes
            if expected:
                QTest.keyClick(app.focusWidget(), Qt.Key_Z, Qt.ControlModifier)
                flush(app)
                assert dialog._review.document == before and item.text() == raw
    finally:
        close(app, dialog)


def check_folded_edits(app):
    dialog = ready_dialog(app)
    space, table, review = dialog.space, dialog._table, dialog._review

    def state():
        return (table.model().index(0, 0).data(), review.document.cell(0, 0).text,
                review.document.pending_count, len(review._undo), len(review._redo))

    def key(code, modifiers=Qt.ControlModifier):
        QTest.keyClick(app.focusWidget(), code, modifiers)

    def toggle():
        top_click(space.switches.button("result"))

    def settled():
        flush(app)

    def blocked():
        before = state()
        for code in (Qt.Key_Return, Qt.Key_Z, Qt.Key_Y, Qt.Key_F8):
            key(code, Qt.NoModifier if code == Qt.Key_F8 else Qt.ControlModifier)
            assert state() == before, (code, state(), before)
        key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        assert state() == before and not table.hasFocus() and not space.result_interactive

    try:
        table.setCurrentCell(0, 1)
        table.setFocus()
        assert state() == ("Page1", "Page1", 1, 0, 0)
        toggle()
        blocked()
        settled()
        blocked()
        toggle()
        settled()
        table.setFocus()
        key(Qt.Key_Return)
        assert state()[2:] == (0, 1, 0)
        key(Qt.Key_Z)
        assert state()[2:] == (1, 0, 1)
        toggle()
        settled()
        blocked()
        toggle()
        settled()
        table.setCurrentCell(0, 0)
        table.editItem(table.currentItem())
        editor = app.focusWidget()
        editor.selectAll()
        QTest.keyClicks(editor, "Correct 8675")
        toggle()
        settled()
        assert state() == ("Correct 8675", "Correct 8675", 1, 1, 0)
        blocked()
        # 原图上明确点击撤销/重做仍应生效。
        for button, value in ((dialog._undo_button, "Page1"), (dialog._redo_button, "Correct 8675")):
            check_hit(space, dialog._grid_button)
            QTest.mouseClick(dialog._grid_button, Qt.LeftButton)
            flush(app)
            check_hit(app.activePopupWidget(), button)
            QTest.mouseClick(button, Qt.LeftButton)
            assert not button.isVisible()
            assert state()[:2] == (value, value)
        dialog.activateWindow()
        settled()
        toggle()
        settled()
        table.setFocus()
        key(Qt.Key_Z)
        assert state() == ("Page1", "Page1", 1, 0, 1)
        key(Qt.Key_Y)
        assert state() == ("Correct 8675", "Correct 8675", 1, 1, 0)
    finally:
        close(app, dialog)


def sample_invoice():
    rows = (("Item name", "Qty.", "Unit price", "Line total"),
            ("Hardcover book", "36", "18.00", "648.00"),
            ("Copy paper", "20", "24.00", "480.00"),
            ("File folders", "40", "6.50", "260.00"),
            ("Mail bags", "80", "1.20", "96.00"),
            ("Gel pens", "24", "3.50", "84.00"),
            ("Ink markers", "12", "9.00", "108.00"),
            ("Label rolls", "15", "12.00", "180.00"),
            ("Grand total", "", "", "1,856.00"))
    image = QImage(960, 890, QImage.Format_RGB32)
    image.fill(QColor(T.PAPER_BACKGROUND))
    grid = GridSpec(tuple(range(0, 680, 68)), (0, 294, 434, 612, 832))
    tokens = []
    with QPainter(image) as painter:
        painter.setPen(QColor(T.LIGHT["foreground"]))
        painter.setFont(QFont("Arial", 36, QFont.Bold))
        painter.drawText(64, 88, "Office supplies")
        painter.setFont(QFont("Arial", 21))
        painter.drawText(64, 130, "Purchase summary    /    December 2026")
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                x = grid.vertical_lines[c]
                width = grid.vertical_lines[c + 1] - x
                rect = QRect(x + 64, 180 + r * 68, width, 68)
                if not r:
                    painter.fillRect(rect, QColor(T.GEMINI["light"]["pill"]))
                painter.setPen(QColor(T.LIGHT["border"]))
                painter.drawRect(rect)
                painter.setPen(QColor(T.LIGHT["foreground"]))
                painter.setFont(QFont("Arial", 24, QFont.Bold if r in (0, 8) else QFont.Normal))
                painter.drawText(rect.adjusted(14, 0, -14, 0),
                                 Qt.AlignVCenter | (Qt.AlignRight if c else Qt.AlignLeft), value)
                if value:
                    tokens.append(Token(value, .99, Rect(x + 10, r * 68 + 12, x + width - 10, r * 68 + 56)))
    result = TableResult(QRect(64, 180, 832, 612), tuple(tokens),
                         Suggestion(Candidate(grid, "structure", 1), (), "按表格线识别"))
    return image, result


def check_split_edit(app, mode):
    image, result = sample_invoice()
    dialog = TableDialog(image, initial_mode="table")
    dialog.apply_analysis(result.tokens, (result,))
    dialog.resize(1120, 408)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    table = dialog._table
    viewport = table.viewport()
    window = dialog.windowHandle()
    total, detail = table.item(8, 3), table.item(3, 3)
    try:
        table.scrollToBottom()
        flush(app)
        top_click(viewport, table.visualItemRect(total).center(), double=True)
        editor = dialog.cell_editor()
        assert editor.toPlainText() == "1,856.00" and detail.text() == "260.00"
        assert editor.geometry() == table.visualItemRect(total)
        pos = table.visualItemRect(table.item(8, 0)).center()
        # Qt 单次滚轮最多滚动一个视口，矮窗下明细可能超过两屏。
        for _ in range(2):
            app.sendEvent(viewport, QWheelEvent(pos, viewport.mapToGlobal(pos), QPoint(), QPoint(0, 1200),
                                                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        flush(app)
        assert table.verticalScrollBar().value() == 0 and editor.visibleRegion().isEmpty()
        handle = dialog.space.splitter.handle(1)
        start = handle.mapTo(dialog, handle.rect().center())
        end = start + QPoint(40, 0)
        width = table.width()
        QTest.mousePress(window, Qt.LeftButton, pos=start)
        QTest.mouseMove(window, end)
        QTest.mouseRelease(window, Qt.LeftButton, pos=end)
        flush(app)
        assert table.width() == width - 40 and not viewport.rect().intersects(table.visualItemRect(total))
        assert editor.visibleRegion().isEmpty() and editor.geometry() == table.visualItemRect(total)
        # 经由整窗命中测试双击，不直接发给表格，否则会绕过盖在明细上的错误编辑器。
        top_click(viewport, table.visualItemRect(detail).center(), double=True)
        flush(app)
        editor = dialog.cell_editor()
        assert table.currentItem() is detail and editor.toPlainText() == "260.00"
        editor.selectAll()
        QTest.keyClicks(editor, "999.99")
        QTest.keyClick(editor, Qt.Key_Return)
        flush(app)
        path = OUTPUT / f"{mode}-split-edit.xlsx"
        with patch("table.dialog.show_toast"), patch("table.dialog.QFileDialog.getSaveFileName",
                                                    return_value=(str(path), "xlsx")):
            top_click(dialog._copy_button)
            copied = [row.split("\t") for row in app.clipboard().text().splitlines()]
            top_click(dialog._export)
        with ZipFile(path) as archive:
            values = sheet_values(archive, 1)
            cells = sheet_cells(archive, 1)
        actual = [(detail.text(), total.text()), (copied[3][3], copied[8][3])]
        assert actual == [("999.99", "1,856.00")] * 2, actual
        # Excel 导出为真数值：原始值不带千分位，格式代码保留各自显示规则。
        assert (values["D4"], values["D9"]) == ("999.99", "1856.00"), (values["D4"], values["D9"])
        assert cells["D4"] == (None, "999.99", "0.00"), cells["D4"]
        assert cells["D9"] == (None, "1856.00", "#,##0.00"), cells["D9"]

        # Qt 默认延迟调整编辑器。改行高后若立即输入，第一键只找回合计草稿。
        table.scrollToBottom()
        flush(app)
        top_click(viewport, table.visualItemRect(total).center(), double=True)
        editor = dialog.cell_editor()
        editor.selectAll()
        QTest.keyClicks(editor, "1856.01")
        table.setRowHeight(1, 240)
        assert not viewport.rect().intersects(table.visualItemRect(total))
        assert editor.visibleRegion().isEmpty()
        QTest.keyClick(editor, Qt.Key_9)
        flush(app)
        assert editor.hasFocus() and editor.toPlainText() == "1856.01"
        assert editor.geometry() == table.visualItemRect(total) and viewport.rect().contains(editor.geometry())
        QTest.keyClick(editor, Qt.Key_Return)
        flush(app)
        assert total.text() == "1856.01" and detail.text() == "999.99"
    finally:
        close(app, dialog)


def check_native_writes(app):
    dialog = merged_dialog(app, [(str(i), "核对金额") for i in range(80)], ())
    table, review = dialog._table, dialog._review
    table.setFocus()
    table.setCurrentCell(1, 1)
    flush(app)
    before = review.document
    for key in (Qt.Key_F2, Qt.Key_9, Qt.Key_Delete, Qt.Key_Backspace):
        table.scrollToBottom()
        assert not table.viewport().rect().intersects(table.visualItemRect(table.currentItem()))
        QTest.keyClick(table, key)
        flush(app)
        assert table.viewport().rect().contains(table.visualItemRect(table.currentItem()))
        assert not dialog.cell_editor() and review.document == before and not review.can_undo
    top_click(table.viewport(), table.visualItemRect(table.currentItem()).center(), double=True)
    editor = app.focusWidget()
    assert isinstance(editor, QPlainTextEdit)
    editor.selectAll()
    QTest.keyClicks(editor, "Invoice")
    for line in ("No. 107", "-123.01"):
        QTest.keyClick(editor, Qt.Key_Return, Qt.AltModifier)
        QTest.keyClicks(editor, line)
    flush(app)
    saved = editor.toPlainText(), editor.document().availableUndoSteps()
    assert saved[0] == "Invoice\nNo. 107\n-123.01"
    for code, mod in ((Qt.Key_Tab, Qt.NoModifier), (Qt.Key_Z, Qt.ControlModifier),
                      (Qt.Key_Backspace, Qt.NoModifier), (Qt.Key_Delete, Qt.ControlModifier)):
        table.scrollToBottom()
        flush(app)
        assert editor.viewport().visibleRegion().isEmpty()
        QTest.keyPress(editor, code, mod)
        app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, code, mod, "", True))
        QTest.keyRelease(editor, code, mod)
        flush(app)
        assert editor.hasFocus() and saved == (editor.toPlainText(), editor.document().availableUndoSteps())
        assert editor.viewport().visibleRegion().contains(editor.cursorRect().center())
        assert review.document == before and not review.can_undo
    table.scrollToBottom()
    event = QInputMethodEvent()
    event.setCommitString("9", -1, 1)
    app.sendEvent(editor, event)
    assert editor.toPlainText() == saved[0]
    QTest.keyClick(editor, Qt.Key_Return)
    flush(app)
    assert review.document.cell(1, 1).text == saved[0] and len(review._undo) == 1
    close(app, dialog)


def check_initial_analysis(app, settings):
    image, invoice = sample_invoice()
    pending = replace(invoice, tokens=(*invoice.tokens[:-1], replace(invoice.tokens[-1], score=.3)))
    for bounds in (QRect(0, 0, 800, 600), QRect(0, 0, 640, 440)):
        for early, result, manual in ((False, invoice, False), (True, pending, False),
                                      (False, pending, False), (False, pending, True)):
            settings.clear()
            gate = Event()

            def analyze(*args, **kwargs):
                gate.wait(6)
                return result.tokens, (result,)

            with (patch.object(QScreen, "availableGeometry", return_value=bounds),
                  patch("table.controller.analyze", side_effect=analyze)):
                if early:
                    dialog = TableDialog(image, initial_mode="table")
                    dialog.apply_analysis(result.tokens, (result,))
                    dialog.show()
                else:
                    dialog = open_table(image, ())
                    assert dialog.mode == "text"
                    dialog.set_mode("table")
                flush(app)
                space = dialog.space
                if manual:
                    space.set_scale(2.)
                    assert not space._fit
                gate.set()
                wait(app, lambda: dialog._review is not None, "异步表格仍未就绪")
                QTest.qWait(80)
                flush(app)
                if result is pending:
                    assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (8, 3)
                if manual:
                    assert space.scale == 2.
                else:
                    check_hit(dialog, space.switches.button("source"))
                    check_hit(dialog, space.switches.button("reference"))
                    for button in (dialog._amount_button,
                                   dialog._mode_bar.button("text"), dialog._mode_bar.button("table")):
                        check_hit(space, button)
                    if result is pending:
                        check_hit(space, dialog._next)
                        QTest.mouseClick(dialog._next, Qt.LeftButton)
                        flush(app)
                        table = dialog._table
                        center = table.visualItemRect(table.currentItem()).center()
                        assert space.childAt(table.viewport().mapTo(space, center)) is table.viewport()
                close(app, dialog)


def check_text_tabs(app):
    dialog = ready_dialog(app, 2)
    dialog.resize(898, 720)
    dialog.set_mode("text")
    space, pane = dialog.space, dialog.text_pane
    source = pane._text

    def breaks(view):
        layout = view.document().begin().layout()
        return [(layout.lineAt(i).textStart(), layout.lineAt(i).textLength()) for i in range(layout.lineCount())]

    def point(view, index):
        cursor = view.textCursor()
        cursor.setPosition(index)
        return view.cursorRect(cursor).center()

    def click(view, index):
        pos = view.viewport().mapTo(dialog, point(view, index))
        assert dialog.childAt(pos) is view.viewport(), (index, pos)
        QTest.mouseClick(dialog.windowHandle(), Qt.LeftButton, pos=pos)
        assert view.textCursor().position() == index, (index, view.textCursor().position())

    try:
        dialog.resize(885, 720)
        for suffix in ("", "  "):
            text = "单位：元123456.78-125.01A编号-125.01(99.18)\t总计合计" + suffix
            source.setFocus()
            source.selectAll()
            app.clipboard().setText(text)
            QTest.keyClick(source, Qt.Key_V, Qt.ControlModifier)
            flush(app)
            expected = breaks(source)
            for _ in range(5):
                QTest.keyClick(source, Qt.Key_Minus, Qt.ControlModifier)
            flush(app)
            assert breaks(source) == expected, (breaks(source), expected)
            tab = text.index("\t")
            for i in (tab, tab + 1):
                click(source, i)
            QTest.keyClicks(source, "X")
            flush(app)
            assert source.toPlainText() == pane._document.text() == text.replace("\t", "\tX")
            QTest.keyClick(source, Qt.Key_Z, Qt.ControlModifier)
            flush(app)
            assert source.toPlainText() == pane._document.text() == text
            a, b = (source.viewport().mapTo(dialog, point(source, i)) for i in (tab + 1, tab + 5))
            assert dialog.childAt(a) is dialog.childAt(b) is source.viewport()
            window = dialog.windowHandle()
            QTest.mousePress(window, Qt.LeftButton, pos=a)
            QTest.mouseMove(window, b)
            QTest.mouseRelease(window, Qt.LeftButton, pos=b)
            QTest.keyClick(source, Qt.Key_C, Qt.ControlModifier)
            assert app.clipboard().text() == "总计合计"
            for scale in (.45, .63, .7, .74, 1.5, 2., 1.):
                space.set_scale(scale, QPoint())
                flush(app)
                assert breaks(source) == expected
                for i in range(len(text) + 1):
                    assert source.cursorForPosition(point(source, i)).position() == i
        dialog.resize(940, 720)
        with patch("translation.is_installed", return_value=False):
            dialog.space.switches.button("reference").click()
        output = space.panel.output
        for width, scale, value in (
            (940, .45, "单位：元ii编号(99.18)总计Aii编号123456.782026年\tAA支出-125.01合计"),
            (920, .46, "收入余额下月CNY A下月 -125.01  ii支出(99.18)下月\t下月\t2026年CNY 编号ii支出合计"),
        ):
            dialog.resize(width, 720)
            space.set_scale(1., QPoint())
            output.setPlainText(value)
            flush(app)
            expected = breaks(output)
            space.set_scale(scale, QPoint())
            flush(app)
            assert breaks(output) == expected, (breaks(output), expected)
        space.panel.close()
        dialog.resize(898, 720)
        space.set_scale(1., QPoint())
        space.show_card("result")
        flush(app)
        for suffix in ("", " "):
            text = "总计\t单位\t收入\t支出\t余额\t合计" + suffix
            source.setFocus()
            source.selectAll()
            app.clipboard().setText(text)
            QTest.keyClick(source, Qt.Key_V, Qt.ControlModifier)
            flush(app)
            assert source.toPlainText() == pane._document.text() == text
            with patch("translation.is_installed", return_value=False):
                dialog.space.switches.button("reference").click()
            output = space.panel.output
            output.setPlainText(text)
            flush(app)
            undo = source.document().availableUndoSteps()
            for key, view in (("reference", output), ("result", source)):
                expected = breaks(view)
                for scale in (.45, .68, 1.08, 1.5, 2., 1.):
                    space.set_scale(scale, QPoint())
                    space.show_card(key)
                    flush(app)
                    assert breaks(view) == expected, (key, scale, breaks(view), expected)
                    layout = view.document().begin().layout()
                    for index in range(len(text) + 1):
                        p = point(view, index)
                        assert view.cursorForPosition(p).position() == index, (key, scale, index, p)
                    # 分行、光标都正确时仍要检查首末字实际字形没有被裁出视口。
                    for index in (0, 10, 16):
                        runs = layout.glyphRuns(index, 1)
                        assert runs
                        for run in runs:
                            for glyph, pos in zip(run.glyphIndexes(), run.positions()):
                                ink = run.rawFont().boundingRect(glyph).translated(pos)
                                assert ink.width() > 0 and 0 <= ink.left() and ink.right() <= view.viewport().width()
                    if scale == .45:
                        for index in (0, 10, 16):
                            click(view, index)
                        QTest.keyClick(view, Qt.Key_A, Qt.ControlModifier)
                        QTest.keyClick(view, Qt.Key_C, Qt.ControlModifier)
                        assert app.clipboard().text() == text
                    assert source.document().availableUndoSteps() == undo
            space.set_scale(.45, QPoint())
            space.show_card("result")
            flush(app)
            click(source, 10)
            QTest.keyClicks(source, "X")
            flush(app)
            assert source.toPlainText() == pane._document.text() == text[:10] + "X" + text[10:]
            QTest.keyClick(source, Qt.Key_Z, Qt.ControlModifier)
            flush(app)
            assert source.toPlainText() == pane._document.text() == text
            space.set_scale(1., QPoint())
    finally:
        close(app, dialog)


def check_wrap(app):
    dialog = ready_dialog(app, 2)
    dialog.set_mode("text")
    space = dialog.space
    source = dialog.text_pane._text

    def lines(view):
        layout = view.document().firstBlock().layout()
        return [(layout.lineAt(i).textStart(), layout.lineAt(i).textLength()) for i in range(layout.lineCount())]

    try:
        for text, widths in (("合同金额人民币壹万两千叁佰元整", (898, 880)),
                             ("Invoice 2026-12-13 Amount USD 12,345.67 ", (885, 891)),
                             ("2026年度审计 总计 USD 1234.50 元整 ", (880, 904)),
                             ("i" * 12, (940, 1366)),
                             ("合同\t\t金额 1200\t\t\t合计 ", (880,)),
                             ("ABCDE1234\tX\t", (898, 1025)),
                             ("0123456789AB中文 xyz\U0001f697 café æ Ⅵ ", (920,))):
            source.selectAll()
            source.insertPlainText(text * 100)
            source.moveCursor(source.textCursor().MoveOperation.Start)
            with patch("translation.is_installed", return_value=False):
                dialog.space.switches.button("reference").click()
            panel = space.panel
            output = panel.output
            output.setPlainText(text * 100)
            undo = source.document().availableUndoSteps()
            flush(app)
            for width in widths:
                dialog.resize(width, 720)
                flush(app)
                for key, view in (("result", source), ("reference", output)):
                    space.show_card(key)
                    expected = lines(view)
                    cursor = view.textCursor()
                    cursor.setPosition(expected[3][0] + 4)
                    point = view.viewport().mapTo(space, view.cursorRect(cursor).center())
                    cards = space.cards
                    scroll_range = view.verticalScrollBar().maximum()
                    for scale in (.45, .51, .68, 1.08, 1.5, 2., 1.):
                        space.set_scale(scale, point)
                        flush(app)
                        # 同尺寸再次排版不能让 Qt 行缓存变空，先看行数再访问光标矩形。
                        space.arrange()
                        assert space.cards == cards, (cards, space.cards)
                        actual = lines(view)
                        assert actual == expected, (key, width, scale, actual[:5], expected[:5])
                        local = view.viewport().mapFrom(space, point)
                        assert view.cursorForPosition(local).position() == cursor.position(), (key, width, scale, text, local, cursor.position(), view.cursorForPosition(local).position(), view.cursorRect(cursor))
                        assert (view.cursorRect(cursor).center() - local).manhattanLength() <= 1
                        assert view.verticalScrollBar().maximum() == scroll_range
                        assert source.document().availableUndoSteps() == undo
            dialog.resize(1500, 720)
            flush(app)
            assert len(lines(output)) < len(expected)
            panel.close()
            flush(app)
            space.set_scale(.68, QPoint())
            source.setFocus()
            source.selectAll()
            QTest.keyClick(source, Qt.Key_C, Qt.ControlModifier)
            assert app.clipboard().text() == text * 100
            source.insertPlainText("edited")
            flush(app)
            assert len(lines(source)) == 1
            source.undo()
            flush(app)
            assert source.toPlainText() == dialog.text_pane._document.text() == text * 100
            restored = lines(source)
            space.set_scale(1., QPoint())
            flush(app)
            assert restored == lines(source)
    finally:
        close(app, dialog)


def check_source_alignment(app):
    dialog = ready_dialog(app, 2)
    space = dialog.space
    try:
        for page in range(2):
            dialog.show_page(page)
            dialog.resize(920 if page == 0 else 1250, 720)
            flush(app)
            canvas = dialog._canvas
            bounds = canvas._pixmap.rect()
            points = (bounds.topLeft(), bounds.topRight(), bounds.bottomLeft(), bounds.bottomRight(),
                      QPoint(220, 165), canvas.bounds.topLeft())
            for scale in (1., .45, 1.5, 2.):
                space.set_scale(scale, QPoint())
                space.pan(QPoint(-77, -31))
                flush(app)
                expected = [canvas.mapTo(space, point * canvas.scale) for point in points]
                dialog.set_mode("text")
                flush(app)
                view = dialog.text_pane.preview
                actual = [view.viewport().mapTo(space, view.mapFromScene(point.toPointF())) for point in points]
                assert actual == expected, (page, scale, actual, expected)
                dialog.set_mode("table")
                flush(app)
                assert [canvas.mapTo(space, point * canvas.scale) for point in points] == expected
    finally:
        close(app, dialog)


def run_checks():
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings):
            apply_theme(app, "light")
            check_initial_analysis(app, settings)
            check_text_tabs(app)
            check_wrap(app)
            check_source_alignment(app)
            check_release(app)
            check_input(app)
            check_folded_edits(app)
            check_native_writes(app)
            check_edge_deletion(app)
            check_text_menu(app)
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                check_split_edit(app, mode)
                check_amount_pixels(app, mode)
                dialog = ready_dialog(app, 2)
                check_focus(app, mode, dialog)
                close(app, dialog)


if __name__ == "__main__":
    OUTPUT.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    try:
        run_checks()
    finally:
        app.closeAllWindows()
        flush(app)
        # 断言失败时也要在 Qt 退出前释放离屏剪贴板持有的 MIME 数据。
        app.clipboard().clear()
        app.aboutToQuit.emit()
    print("PASS: spatial cards")
