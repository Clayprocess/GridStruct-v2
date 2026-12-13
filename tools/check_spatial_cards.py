"""工作台空间手势、编辑中断和长表平移回归。"""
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
from PySide6.QtGui import QColor, QFont, QImage, QInputMethodEvent, QKeyEvent, QPainter, QScreen, QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from styles import apply_theme, tokens as T
from table import TableDialog, open_table
from table.editor import SELECT
from table.analysis import TableResult
from table.grid import Candidate, Suggestion
from table.model import GridSpec, Rect, Token
from table.pages import ImagePage, collect_pages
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
        QTest.keyClick(editor, Qt.Key_0, Qt.ControlModifier)
        assert not space.overlay.hud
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
            dialog._mode_bar._buttons["text"].setFocus()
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


def check_pills(dialog):
    def center_y(button):
        return button.mapTo(dialog.space, button.rect().center()).y()

    bar = dialog._mode_bar
    track = bar._capsule
    left, right = bar._buttons.values()
    assert track.height() == 32
    assert left.x() == track.width() - right.x() - right.width() == 3
    assert left.y() == right.y() == 3 and left.size() == right.size() and left.height() == 26
    assert bar._buttons[dialog.mode].isChecked()
    assert dialog._sidebar.size().toTuple() == (32, 32)
    for button in (dialog._previous_page, dialog._next_page):
        assert button.size().toTuple() == (32, 32) and center_y(button) == center_y(track)
    if dialog.mode == "table":
        translate, export, copy = dialog._translate, dialog._export, dialog._copy_button
    else:
        pane = dialog.text_pane
        translate, export, copy = pane._translate, pane._export, pane._copy
    assert center_y(track) == center_y(translate) == center_y(dialog._sidebar)
    assert center_y(copy) == center_y(export)
    assert translate.height() == export.height() == copy.height() == 32
    for button in (translate, export, copy, left, right):
        assert button.font().pixelSize() == 13 and button.font().weight() == QFont.Medium
        assert button.iconSize().toTuple() == (16, 16)
        assert button.width() == 14 + 16 + 6 + button.fontMetrics().horizontalAdvance(button.text()) + 14


def check_controls(dialog):
    space = dialog.space
    for button in (*dialog._mode_bar._buttons.values(), dialog._sidebar):
        check_hit(space, button)
    if dialog.mode == "table":
        for button in (dialog._translate, dialog._amount_button, dialog._next):
            check_hit(space, button)
        table = dialog._table
        first = table.visualItemRect(table.item(0, 0)).center()
        assert space.rect().contains(table.viewport().mapTo(space, first))
    else:
        check_hit(space, dialog.text_pane._translate)


def check_release(app):
    def cycle():
        image, records = sample()
        dialog = TableDialog(image)
        dialog.resize(1500, 850)
        dialog.show()
        flush(app)
        dialog.apply_analysis(*analyzed(image, records))
        flush(app)
        space = dialog.space
        space.pan(QPoint(4, 4))
        flush(app)
        assert not dialog.pages[0].image.isNull() and not space._dots.texture().isNull()
        refs = tuple(weakref.ref(obj) for obj in (
            dialog, space, dialog.pages[0].image, space._dots, dialog._tool_buttons[SELECT]))
        dialog.close()
        flush(app)
        return refs

    closed = [cycle() for _ in range(12)]
    flush(app)
    gc.collect()
    retained = [sum(ref() is not None for ref in column) for column in zip(*closed)]
    assert retained == [0] * 5, ("窗口、画布、原图、瓦片、选择工具", retained)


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
                    dialog = TableDialog(image)
                    dialog.apply_analysis(result.tokens, (result,))
                    dialog.show()
                else:
                    dialog = open_table(image, ())
                flush(app)
                space = dialog.space
                if manual:
                    point = QPoint(8, 140)
                    QTest.mousePress(space, Qt.MiddleButton, pos=point)
                    QTest.mouseRelease(space, Qt.MiddleButton, pos=point + QPoint(30, -80))
                    moved = space.offset
                    assert not moved.isNull()
                gate.set()
                wait(app, lambda: dialog._review is not None, "异步表格仍未就绪")
                QTest.qWait(80)
                flush(app)
                if result is pending:
                    assert (dialog._table.currentRow(), dialog._table.currentColumn()) == (8, 3)
                if manual:
                    assert space.offset == moved, (moved, space.offset)
                else:
                    for button in (dialog._sidebar, dialog._translate, dialog._amount_button,
                                   *dialog._mode_bar._buttons.values()):
                        check_hit(space, button)
                    if result is pending:
                        check_hit(space, dialog._next)
                        QTest.mouseClick(dialog._next, Qt.LeftButton)
                        flush(app)
                        table = dialog._table
                        center = table.visualItemRect(table.currentItem()).center()
                        assert space.childAt(table.viewport().mapTo(space, center)) is table.viewport()
                close(app, dialog)


def check_slots(app, settings):
    for bounds in (QRect(0, 0, 800, 600), QRect(-640, 0, 640, 440)):
        for order in ("source,result,auto", "result,source,row", "result,source,source"):
            settings.clear()
            settings.setValue("workbench/order_source_result", order)
            image, results = sample()
            dialog = TableDialog([ImagePage(image, results), ImagePage(image, results)])
            for page in range(2):
                dialog.apply_analysis(*analyzed(image, results), page=page)
            with patch.object(dialog.screen(), "availableGeometry", return_value=bounds):
                dialog.show()
                flush(app)
            assert bounds.contains(dialog.frameGeometry())
            check_controls(dialog)
            assert not settings.contains("workbench/hideSource")
            anchor = dialog._sidebar.pos()
            for _ in range(2):
                QTest.mouseClick(dialog._sidebar, Qt.LeftButton)
                flush(app)
                assert dialog._sidebar.pos() == anchor
                check_hit(dialog.space, dialog._sidebar)
            check_controls(dialog)
            close(app, dialog)

    # 宽表的末列可以在屏外，收展和翻译仍要在首屏。
    settings.clear()
    settings.setValue("workbench/order_source_result", "result,source,source")
    image, result = sample_invoice()
    dialog = TableDialog(image)
    dialog.apply_analysis(result.tokens, (result,))
    with patch.object(dialog.screen(), "availableGeometry", return_value=QRect(0, 0, 640, 440)):
        dialog.show()
        flush(app)
    for button in (dialog._sidebar, dialog._translate, dialog._amount_button):
        check_hit(dialog.space, button)
    dialog.resize(1500, 850)
    flush(app)
    assert dialog.space.bottom == "source" and dialog.space.order == ["result", "source"]
    close(app, dialog)

    for mode in ("text", "table"):
        settings.clear()
        dialog = ready_dialog(app, 2)
        dialog.set_mode(mode)
        flush(app)
        space = dialog.space
        check_pills(dialog)
        for side in ("left", "right", "below"):
            space.commit(*space.move_card("source", "result", side))
            flush(app)
            if mode == "table":
                table = dialog._table
                table.setCurrentCell(0, 0)
                table.editItem(table.currentItem())
                editor = app.focusWidget()
                editor.setPlainText("草稿")
                flush(app)
            check_controls(dialog)
            anchor = dialog._sidebar.pos()
            left = space.cards["result"].left()
            for hidden in (True, False):
                QTest.mouseClick(dialog._sidebar, Qt.LeftButton)
                flush(app)
                assert space.hidden == hidden and dialog._sidebar.pos() == anchor
                check_controls(dialog)
                if side == "right":
                    assert space.cards["result"].left() == left
                if mode == "table":
                    assert app.focusWidget() is editor and editor.toPlainText() == "草稿"
            if mode == "table":
                QTest.keyClick(editor, Qt.Key_Escape)
                flush(app)
        close(app, dialog)
    settings.clear()


def check_drag(app):
    dialog = ready_dialog(app)
    space = dialog.space
    table = dialog._table
    item = table.currentItem()
    old = item.text()
    idle_height = space.cards["result"].height()
    table.editItem(item)
    editor = app.focusWidget()
    assert isinstance(editor, QPlainTextEdit)
    editor.setPlainText("尚未提交")
    # 矮表会在下一轮布局为编辑器增高。拖动中的 Esc 只取消拖动，须比较同一编辑态。
    flush(app)
    original = dict(space.cards)
    start = space.heads["source"].topLeft() + QPoint(64, 20)
    handle = space.childAt(start)
    assert handle is not dialog._sidebar
    end = space.heads["result"].topRight() + QPoint(-10, 20)
    for cancel in (True, False):
        QTest.mousePress(handle, Qt.LeftButton, pos=handle.mapFrom(space, start))
        QTest.mouseMove(handle, handle.mapFrom(space, end))
        assert space.overlay.slot
        if cancel:
            QTest.keyClick(editor, Qt.Key_Escape)
        QTest.mouseRelease(handle, Qt.LeftButton, pos=handle.mapFrom(space, end))
        flush(app)
        assert (space.cards == original) == cancel
        assert app.focusWidget() is editor and editor.toPlainText() == "尚未提交"
    app.sendEvent(editor, QInputMethodEvent("zhong", []))
    space.set_scale(1.5)
    space.pan(QPoint(0, -100))
    assert space.scale == 1 and space.offset.isNull()
    app.sendEvent(editor, QInputMethodEvent("", []))
    anchor = dialog._sidebar.mapToGlobal(QPoint())
    for hidden in (True, False):
        QTest.mouseClick(dialog._sidebar, Qt.LeftButton)
        flush(app)
        assert ("source" not in space.cards) == hidden
        assert dialog._sidebar.mapToGlobal(QPoint()) == anchor
        assert app.focusWidget() is editor
    assert space.order == ["result", "source"]
    QTest.keyClick(editor, Qt.Key_Escape)
    flush(app)
    assert table.state() != table.State.EditingState and item.text() == old
    assert space.cards["result"].height() == idle_height
    close(app, dialog)
    reopened = ready_dialog(app)
    assert reopened.space.cards["result"].right() < reopened.space.cards["source"].left()
    close(app, reopened)


def check_long(app):
    dialog = merged_dialog(app, [(str(i), "单元格") for i in range(40)], ())
    dialog.resize(1300, 660)
    flush(app)
    table, space = dialog._table, dialog.space
    space.pan(QPoint(0, -space.cards["result"].bottom() - 100))
    assert not any(rect.intersects(space.rect()) for rect in space.cards.values())
    space.reset()
    space.pan(QPoint(0, -520))
    assert space.heads["result"].top() == space.cards["result"].top() < 0
    assert space.heads["source"].top() == space.cards["source"].top() < 0
    assert space.footer.bottom() == space.cards["result"].bottom() > space.height()
    assert not space.rect().contains(dialog._copy_button.mapTo(space, QPoint(5, 5)))
    assert table.rowAt(table.viewport().mapFrom(space, QPoint()).y()) > 10
    assert not table.verticalScrollBar().isVisible()
    space.set_scale(.45)
    table.setCurrentCell(20, 1)
    space.reveal_cursor()
    point = table.visualItemRect(table.currentItem()).center()
    QTest.mouseDClick(table.viewport(), Qt.LeftButton, pos=point)
    flush(app)
    assert space.scale == .45 and isinstance(app.focusWidget(), QPlainTextEdit)
    assert table.currentRow() == 20 and table.graphicsProxyWidget() is None
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    QTest.keyClick(table, Qt.Key_0, Qt.ControlModifier)
    assert space.scale == 1 and space.overlay.hud
    QTest.qWait(900)
    assert not space.overlay.hud

    dialog._sidebar.click()
    space.set_scale(.85)
    table.setCurrentCell(25, 0)
    space.reveal_cursor()
    flush(app)
    table.editItem(table.currentItem())
    editor = app.focusWidget()
    editor.setPlainText("a" * 80)
    QTest.keyClick(editor, Qt.Key_0, Qt.ControlModifier)
    for dx in (0, 35):
        space.pan(QPoint(dx, 0))
        flush(app)
        rect = space.overlay.hud_rect()
        assert space.overlay.hud and rect.isValid() and space.rect().contains(rect)
        assert not rect.intersects(space.footer)
        assert not rect.intersects(QRect(editor.mapTo(space, QPoint()), editor.size()))
        assert not rect.intersects(editor.cursorRect().translated(editor.viewport().mapTo(space, QPoint())))
    space.overlay.resize(100, 50)
    assert space.overlay.hud_rect().isEmpty()
    dialog._sidebar.click()
    close(app, dialog)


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
    for widget in (dialog._page_input, dialog._mode_bar._buttons["table"]):
        widget.setFocus(Qt.TabFocusReason)
        flush(app)
        image = widget.grab().toImage()
        pixels = {image.pixel(x, y) for x in range(image.width()) for y in range(image.height())}
        assert focus.rgb() in pixels and QColor(T.THEMES[mode]["table_focus"]).rgb() not in pixels
    dialog._table.setFocus()


def check_dropdowns(app, mode):
    dialog = ready_dialog(app)
    for key in ("table", "text"):
        dialog.set_mode(key)
        flush(app)
        combo = dialog._schemes if key == "table" else dialog.text_pane._layouts
        button = dialog._translate if key == "table" else dialog.text_pane._translate
        with patch("translation.is_installed", return_value=False):
            button.click()
            panel = dialog.space.panel
            for index, field in enumerate((combo, panel.direction)):
                dialog.space.show_card(("source" if key == "table" else "result") if index == 0 else "reference")
                flush(app)
                check_hit(dialog.space, field)
                assert field.height() == 32
                QTest.mouseClick(field, Qt.LeftButton)
                flush(app)
                popup = app.activePopupWidget()
                assert popup and popup.testAttribute(Qt.WA_TranslucentBackground)
                image = popup.grab().toImage()
                assert image.pixelColor(0, 0).alpha() == 0
                assert image.pixelColor(image.width() // 2, round(10 * image.devicePixelRatio())) == QColor(T.GEMINI[mode]["popup"])
                for i in range(field.count()):
                    rect = field.view().visualRect(field.model().index(i, 0))
                    assert rect.height() == 32 and field.view().viewport().rect().contains(rect)
                assert image.save(str(OUTPUT / f"{mode}-{key}-{index}.png"))
                if index:
                    QTest.mouseMove(field.view().viewport(), QPoint(8, 8))
                    QTest.mouseMove(field.view().viewport(), rect.center())
                    QTest.qWait(app.doubleClickInterval() + 120)
                    QTest.mouseClick(field.view().viewport(), Qt.LeftButton, pos=rect.center())
                    flush(app)
                    assert field.currentIndex() == field.count() - 1, (key, rect, field.currentIndex(), app.activePopupWidget())
                else:
                    QTest.keyClick(field.view(), Qt.Key_Escape)
                flush(app)
                assert not popup.isVisible()
            panel.close()
            flush(app)
            dialog.space.reset()
    dialog.set_mode("table")
    flush(app)
    combo = dialog._schemes
    combo.showPopup()
    QTest.qWait(app.doubleClickInterval() + 120)
    last = combo.view().visualRect(combo.model().index(combo.count() - 1, 0))
    QTest.mouseMove(combo.view().viewport(), last.center())
    QTest.mouseClick(combo.view().viewport(), Qt.LeftButton, pos=last.center())
    flush(app)
    assert combo.currentText() == "仅留外框" and dialog._table.columnCount() == 1
    dialog.space._menu("result", QPoint(40, 90))
    flush(app)
    menu = app.activePopupWidget()
    image = menu.grab().toImage()
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(image.width() // 2, round(10 * image.devicePixelRatio())) == QColor(T.GEMINI[mode]["popup"])
    assert image.save(str(OUTPUT / f"{mode}-menu.png"))
    menu.close()
    close(app, dialog)


def exported_sheet(app, name):
    path = OUTPUT / f"{name}.xlsx"
    with patch("table.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "xlsx")), patch("table.dialog.show_toast"):
        QTest.keyClick(app.focusWidget(), Qt.Key_S, Qt.ControlModifier)
    return read_sheet(path, 1)


def read_sheet(path, page):
    with ZipFile(path) as archive:
        assert not archive.testzip()
        strings = ["".join(node.itertext()) for node in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
        sheet = f"sheet{page}.xml"
        cells = ET.fromstring(archive.read("xl/worksheets/" + sheet)).findall(".//{*}c")
        values = {cell.get("r"): strings[int(cell.findtext("{*}v"))] if cell.get("t") == "s"
                  else cell.findtext("{*}v") for cell in cells}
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


def pan_window(dialog, start, delta):
    window = dialog.windowHandle()
    QTest.mousePress(window, Qt.MiddleButton, pos=start)
    QTest.mouseMove(window, start + delta)
    QTest.mouseRelease(window, Qt.MiddleButton, pos=start + delta)


def check_short_window(app, mode):
    for initial in (412, 520):
        image, records = sample("Sales revenue")
        dialog = TableDialog([ImagePage(image, records)])
        dialog.apply_analysis(*analyzed(image, records))
        dialog.resize(740, initial)
        dialog.show()
        dialog.activateWindow()
        flush(app)
        dialog.set_mode(mode)
        flush(app)
        dialog.resize(740, 412)
        flush(app)
        space = dialog.space
        table = mode == "table"
        copy = dialog._copy_button if table else dialog.text_pane._copy
        source = dialog._table if table else dialog.text_pane._text
        try:
            top_click(source.viewport(), QPoint(14, 12))
            with patch("translation.is_installed", return_value=True), patch(
                    "translation.TranslationClient.translate", side_effect=lambda text, *a, **kw: "译" + text):
                QTest.keyClick(source, Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
                panel = space.panel
                wait(app, lambda: panel.task is None and not space.link.refresh.isActive()
                     and not space.follow.state().value, "译文未完成")
                flush(app)
                before = space.offset.toPoint()
                for button, prefix, card in ((copy, "Sales revenue", "reference"), (panel.copy, "译Sales revenue", "result")):
                    app.clipboard().setText("sentinel")
                    assert space.jump.isVisible() and space.jump.property("card") == card
                    target = button.rect().translated(button.mapTo(space, QPoint()))
                    assert space.rect().contains(target) and not space.jump.geometry().intersects(target)
                    assert dialog.grab().save(str(OUTPUT / f"{mode}-{initial}-{card}.png"))
                    with patch("table.dialog.show_toast"), patch("ocr.dialog.show_toast"):
                        top_click(button)
                    assert app.clipboard().text().startswith(prefix)
                    top_click(space.jump)
                    flush(app)
                assert space.offset.toPoint() == before
        finally:
            close(app, dialog)


def two_page_dialog(app, width, height):
    paths = []
    for page in (1, 2):
        path = OUTPUT / f"input{page}.png"
        assert sample(f"Page{page}")[0].save(str(path))
        paths.append(str(path))
    pages, errors = collect_pages(paths, app)
    assert not errors
    dialog = TableDialog(pages)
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


def check_jump_input(app):
    dialog = two_page_dialog(app, 740, 520)
    space, table, review = dialog.space, dialog._table, dialog._review
    try:
        top_click(table.viewport(), table.visualItemRect(table.item(0, 1)).center())
        before = space.offset
        space.pan(QPoint(-space.width(), 0))
        assert table.hasFocus() and not table.viewport().visibleRegion().contains(table.visualItemRect(table.currentItem()).center())
        QTest.keyClick(table, Qt.Key_9)
        flush(app)
        assert table.hasFocus() and not dialog.cell_editor()
        assert space.rect().contains(table.visualItemRect(table.currentItem()).translated(table.viewport().mapTo(space, QPoint())))
        space.pan((before - space.offset).toPoint())
        with patch("translation.is_installed", return_value=True), patch(
                "translation.TranslationClient.translate", return_value="核对测试"):
            QTest.keyClick(table, Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
            wait(app, lambda: space.panel.task is None and not space.link.refresh.isActive()
                 and not space.follow.state().value, "译表未完成联动")
            top_click(space.jump)
            flush(app)
            assert not space.rect().intersects(table.visualItemRect(table.currentItem()).translated(
                table.viewport().mapTo(space, QPoint())))
            QTest.keyClick(app.focusWidget(), Qt.Key_9)
            flush(app)
            assert not isinstance(app.focusWidget(), QPlainTextEdit)
            for code, index in ((Qt.Key_Right, 1), (Qt.Key_Left, 0)):
                QTest.keyClick(app.focusWidget(), code, Qt.AltModifier)
                flush(app)
                assert dialog._index == index
        assert review.document.cell(0, 1).text == "12O" and review.document.pending_count == 1
        assert not review.can_undo and not review.can_redo
        with patch("table.dialog.show_toast"):
            QTest.keyClick(app.focusWidget(), Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
        assert app.clipboard().text().startswith("Page1\t12O")
        check_two_page_export(app, "jump")
    finally:
        close(app, dialog)


def check_native_writes(app):
    dialog = ready_dialog(app)
    dialog.resize(920, 720)
    flush(app)
    space, table, review = dialog.space, dialog._table, dialog._review

    def snapshot():
        cursor, doc = editor.textCursor(), editor.document()
        return (editor.toPlainText(), cursor.position(), cursor.anchor(), doc.availableUndoSteps(),
                doc.availableRedoSteps(), review.document, tuple(review._undo), tuple(review._redo))

    def cursor_rect():
        return editor.cursorRect().translated(editor.viewport().mapTo(space, QPoint()))

    try:
        top_click(table.viewport(), table.visualItemRect(table.item(0, 0)).center(), double=True)
        editor = app.focusWidget()
        assert isinstance(editor, QPlainTextEdit)
        editor.selectAll()
        QTest.keyClicks(editor, "Invoice")
        for line in ("No. 107", "-123.01"):
            QTest.keyClick(editor, Qt.Key_Return, Qt.AltModifier)
            QTest.keyClicks(editor, line)
        flush(app)
        cell = table.visualItemRect(table.currentItem()).translated(table.viewport().mapTo(space, QPoint()))
        delta = QPoint(0, space.rect().bottom() - cell.bottom() - 1)
        pan_window(dialog, QPoint(90, 110), delta)
        assert space.rect().contains(cell.translated(delta)) and not space.rect().intersects(cursor_rect())
        saved = snapshot()
        QTest.keyClick(editor, Qt.Key_Tab)
        flush(app)
        assert editor.hasFocus() and snapshot() == saved and space.rect().contains(cursor_rect())
        for code, mod in ((Qt.Key_Z, Qt.ControlModifier), (Qt.Key_Backspace, Qt.NoModifier)):
            space.pan(QPoint(0, -800))
            assert not space.rect().intersects(cursor_rect())
            QTest.keyPress(editor, code, mod)
            flush(app)
            app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, code, mod, "", True))
            QTest.keyRelease(editor, code, mod)
            assert snapshot() == saved and space.rect().contains(cursor_rect())
        space.pan(QPoint(0, space.rect().bottom() - table.viewport().mapTo(space, QPoint()).y() - 3))
        assert not space.rect().intersects(cursor_rect())
        top_click(dialog._confirm_button)
        flush(app)
        assert editor.hasFocus() and snapshot() == saved and space.rect().contains(cursor_rect())
        QTest.keyClick(editor, Qt.Key_Return)
        flush(app)
        assert review.document.cell(0, 0).text == saved[0] and len(review._undo) == 1
    finally:
        close(app, dialog)


def check_edge_deletion(app):
    dialog = two_page_dialog(app, 920, 720)
    space, table = dialog.space, dialog._table
    try:
        top_click(table.viewport(), table.visualItemRect(table.item(0, 1)).center(), double=True)
        editor = app.focusWidget()
        assert isinstance(editor, QPlainTextEdit)

        def caret(position):
            cursor = editor.textCursor()
            cursor.setPosition(position)
            return editor.cursorRect(cursor).translated(editor.viewport().mapTo(space, QPoint()))

        for key, pos, edge, target, mod in (
                (Qt.Key_Backspace, 3, 3, 2, Qt.NoModifier),
                (Qt.Key_Delete, 0, 0, 1, Qt.NoModifier),
                (Qt.Key_Delete, 0, 1, 3, Qt.ControlModifier),
                (Qt.Key_Backspace, 3, 2, 0, Qt.ControlModifier)):
            QTest.keyClick(editor, Qt.Key_Home if pos == 0 else Qt.Key_End)
            flush(app)
            x = space.rect().right() if pos == 0 else 0
            space.pan(QPoint(x - caret(edge).x(), 0))
            assert space.rect().contains(caret(pos)) and not space.rect().contains(caret(target))
            QTest.keyClick(editor, key, mod)
            flush(app)
            assert editor.toPlainText() == "12O" and editor.textCursor().position() == pos
            assert not editor.document().isUndoAvailable() and space.rect().contains(caret(target))
        space.pan(QPoint(-caret(3).x(), 0))
        app.sendEvent(editor, QInputMethodEvent("jiu", []))
        event = QInputMethodEvent()
        event.setCommitString("9", -1, 1)
        app.sendEvent(editor, event)
        assert not space.composing and editor.toPlainText() == "12O" and space.rect().contains(caret(2))
        for key, index in ((Qt.Key_Right, 1), (Qt.Key_Left, 0)):
            QTest.keyClick(app.focusWidget(), key, Qt.AltModifier)
            flush(app)
            assert dialog._index == index
        assert dialog._review.document.pending_count == 1 and not dialog._review.can_undo
        check_two_page_export(app, "edge")
    finally:
        close(app, dialog)


def check_text_writes(app):
    dialog = ready_dialog(app)
    dialog.resize(740, 520)
    dialog.set_mode("text")
    flush(app)
    pane, space = dialog.text_pane, dialog.space
    editor = pane._text
    try:
        top_click(editor.viewport(), QPoint(14, 12))
        before = pane._document.text()
        assert editor.textCursor().position() == 1
        with patch("translation.is_installed", return_value=True), patch(
                "translation.TranslationClient.translate", return_value="核对测试"):
            QTest.keyClick(editor, Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
            wait(app, lambda: space.panel.task is None and not space.link.refresh.isActive()
                 and not space.follow.state().value, "原文联动未完成")
            top_click(space.jump)
            flush(app)
            assert not space.rect().intersects(editor.cursorRect().translated(editor.viewport().mapTo(space, QPoint())))
            QTest.keyClick(app.focusWidget(), Qt.Key_Backspace)
            flush(app)
            assert editor.toPlainText() == pane._document.text() == before and space.panel
            top_click(space.jump)
            QTest.keyClick(app.focusWidget(), Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
            flush(app)
        top_click(editor.viewport(), QPoint(14, 12))
        pan_window(dialog, QPoint(505, 460), QPoint(0, -380))
        QTest.keyClick(editor, Qt.Key_Backspace)
        flush(app)
        assert editor.toPlainText() == pane._document.text() == before
        editor.selectAll()
        flush(app)
        space.pan(QPoint(0, -700))
        for preedit in ("han", "hanzi", ""):
            app.sendEvent(editor, QInputMethodEvent(preedit, []))
            flush(app)
        assert editor.textCursor().hasSelection() and not editor.document().isUndoAvailable()
        path = OUTPUT / "original.txt"
        with patch("ocr.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "txt")), patch(
                "ocr.dialog.show_toast"):
            QTest.keyClick(editor, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
            QTest.keyClick(editor, Qt.Key_S, Qt.ControlModifier)
        assert path.read_text() == app.clipboard().text() == pane._document.text() == before
    finally:
        close(app, dialog)


def check_text_menu(app):
    dialog = two_page_dialog(app, 920, 720)
    dialog.set_mode("text")
    flush(app)
    space, editor = dialog.space, dialog.text_pane._text
    clip = app.clipboard()
    text = "Invoice\nNo. 107\n-123.01"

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
            y = editor.viewport().mapTo(space, editor.cursorRect().topLeft()).y()
            space.pan(QPoint(0, space.height() + 2 - y))
            clip.setText("999")
            choose(name)
            assert clip.text() == ("-123.01" if name == "copy" else "999")
            assert doc.availableUndoSteps() == steps and editor.textCursor().selectedText() == "-123.01"
            assert editor.toPlainText() == dialog.text_pane._document.text() == text
            if name != "copy":
                assert space.rect().contains(editor.cursorRect().translated(editor.viewport().mapTo(space, QPoint())))
        for key, index in ((Qt.Key_Right, 1), (Qt.Key_Left, 0)):
            QTest.keyClick(app.focusWidget(), key, Qt.AltModifier)
            flush(app)
            assert dialog._index == index
        path = OUTPUT / "menu.txt"
        with patch("ocr.dialog.QFileDialog.getSaveFileName", return_value=(str(path), "txt")), patch("ocr.dialog.show_toast"):
            QTest.keyClick(app.focusWidget(), Qt.Key_S, Qt.ControlModifier)
        assert path.read_text() == text
        choose("paste")
        assert editor.toPlainText() == "Invoice\nNo. 107\n999"
        choose("undo")
        assert editor.toPlainText() == dialog.text_pane._document.text() == text
    finally:
        close(app, dialog)


def check_amount_pan(app, mode):
    values = ("-12345678.90", "12345678.90", "-12.345.678,12", "(12345678.90)", "1234567,89", "-12345678.91")
    grid = GridSpec((0, 80), tuple(range(0, 1201, 200)))
    tokens = tuple(Token(value, .99, Rect(i * 200 + 10, 20, i * 200 + 190, 55)) for i, value in enumerate(values))
    result = TableResult(QRect(0, 0, 1200, 80), tokens, Suggestion(Candidate(grid, "structure", 1), (), "金额"))
    dialog = TableDialog(sample()[0])
    dialog.apply_analysis(tokens, (result,))
    dialog.resize(640, 520)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    space, table, review = dialog.space, dialog._table, dialog._review

    def cell(column):
        return table.visualItemRect(table.item(0, column)).translated(table.viewport().mapTo(space, QPoint()))

    try:
        table.setFocus()
        space.set_scale(.45, QPoint())
        space.show_card("result")
        flush(app)
        before = review.document
        for button in (dialog._amount_cancel, dialog._amount_apply):
            QTest.keyClick(table, Qt.Key_A, Qt.ControlModifier)
            assert len(table.selectedIndexes()) == 6 and space.rect().contains(cell(5))
            top_click(dialog._amount_button)
            flush(app)
            assert len(dialog._amount_preview) == 6 and space.rect().contains(cell(0))
            for start, delta, column in ((500, -250, 5), (260, 250, 0)):
                pan_window(dialog, QPoint(start, 196), QPoint(delta, 0))
                flush(app)
                assert space.rect().contains(cell(column)), (cell(column), space.rect())
                assert dialog.grab().save(str(OUTPUT / f"{mode}-amount-column-{column}.png"))
                assert len(table.selectedIndexes()) == len(dialog._amount_preview) == 6
                assert review.document == before and not review.can_undo
                QTest.keyClick(table, Qt.Key_Plus, Qt.ControlModifier)
                assert space.scale == .45
            top_click(button)
            flush(app)
            if button == dialog._amount_cancel:
                assert review.document == before and not review.can_undo
        assert review.document.cell(0, 5).text == "-12,345,678.91" and len(review._undo) == 1
        QTest.keyClick(table, Qt.Key_Z, Qt.ControlModifier)
        assert review.document == before and review.can_redo
        QTest.keyClick(table, Qt.Key_Y, Qt.ControlModifier)
        assert review.document.cell(0, 5).text == "-12,345,678.91"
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
            font = table.font()
            font.setPixelSize(T.FONT_SM)
            lines = (raw, "→ " + expected) if expected else (raw + " ?",)
            reference = QImage(actual.size(), QImage.Format_RGB32)
            reference.setDevicePixelRatio(ratio)
            bg = actual.pixelColor(bounds.left() + 2, bounds.center().y())
            reference.fill(bg)
            with QPainter(reference) as painter:
                painter.setFont(font)
                for n, text in enumerate(lines):
                    assert rect.width() >= painter.fontMetrics().horizontalAdvance(text) + 2 * T.SPACE_1
                    height = rect.height() // len(lines)
                    row = QRect(0, rect.y() + n * height, rect.right() + 1 - T.SPACE_1, height)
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
            assert values["B2"] == (expected or raw) and "B1" in notes
            if expected:
                QTest.keyClick(app.focusWidget(), Qt.Key_Z, Qt.ControlModifier)
                flush(app)
                assert dialog._review.document == before and item.text() == raw
    finally:
        close(app, dialog)


def check_offscreen_edits(app):
    dialog = ready_dialog(app)
    space, table, review = dialog.space, dialog._table, dialog._review

    def cell(column):
        rect = table.visualItemRect(table.item(0, column))
        return rect.translated(table.viewport().mapTo(space, QPoint()))

    def state():
        return (table.item(0, 0).text(), review.document, review.document.pending_count,
                tuple(review._undo), tuple(review._redo))

    def key(code, modifiers=Qt.ControlModifier):
        QTest.keyClick(app.focusWidget(), code, modifiers)

    def blocked(*codes):
        before = state()
        for code in codes:
            key(code, Qt.NoModifier if code == Qt.Key_F8 else Qt.ControlModifier)
            assert state() == before, (code, state()[0], state()[2], len(review._undo), len(review._redo))
        key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        assert state() == before

    try:
        dialog.resize(640, 520)
        flush(app)
        table.setCurrentCell(0, 0)
        table.editItem(table.currentItem())
        editor = app.focusWidget()
        editor.selectAll()
        QTest.keyClicks(editor, "Correct 8675")
        space.pan(QPoint(-800, 0))
        assert not space.rect().intersects(cell(0))
        blocked(Qt.Key_Return, Qt.Key_Enter, Qt.Key_F8)
        assert editor.hasFocus() and editor.toPlainText() == "Correct 8675"
        # 复制与导出也会提交草稿。首次仅带回正在编辑的格，避免静默确认。
        before = state()
        with patch("table.dialog.QFileDialog.getSaveFileName", return_value=("", "")) as save, patch(
                "table.dialog.show_toast"):
            for code, mod in ((Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier), (Qt.Key_S, Qt.ControlModifier)):
                space.pan(QPoint(-800, 0))
                assert not space.rect().intersects(cell(0))
                key(code, mod)
                assert state() == before and editor.hasFocus()
                assert space.rect().contains(cell(0))
                save.assert_not_called()
        # 原生不透明编辑框会从父视口的可见区域扣掉正在修改的格子。
        editor.setAttribute(Qt.WA_OpaquePaintEvent)
        key(Qt.Key_Return)
        flush(app)
        assert table.hasFocus() and review.document.cell(0, 0).text == "Correct 8675"
        table.setCurrentCell(0, 1)
        space.set_scale(1.5, QPoint())
        flush(app)
        assert state()[0] == review.document.cell(0, 0).text == "Correct 8675"
        saved = exported_sheet(app, "offscreen-before")
        assert saved[0]["A1"] == "Correct 8675" and saved[0]["B1"] == "12O"
        assert "请人工核对" in saved[1]["B1"]
        with patch("translation.is_installed", return_value=True), patch(
                "translation.TranslationClient.translate", return_value="核对测试"):
            key(Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
            panel = space.panel
            wait(app, lambda: panel.task is None and not space.link.refresh.isActive()
                 and not space.follow.state().value, "译表未完成联动")
            check_hit(space, space.jump)
            QTest.mouseClick(space.jump, Qt.LeftButton)
            flush(app)
            assert not space.rect().intersects(cell(1))
            for widget in (table, panel.output):
                widget.setFocus()
                assert widget.hasFocus()
                blocked(Qt.Key_Return, Qt.Key_Z, Qt.Key_Y)
                assert space.panel is panel
            button = space.toggles["reference"]
            check_hit(space, button)
            QTest.mouseClick(button, Qt.LeftButton)
            blocked(Qt.Key_Return, Qt.Key_Z)
            wait(app, lambda: not space.fold_motion.state().value, "译表未收起")
            key(Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
            flush(app)
        with patch("table.dialog.show_toast"):
            key(Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
        assert "Correct 8675" in app.clipboard().text()
        assert exported_sheet(app, "offscreen-after") == saved
        # 只露出目标格边沿，或当前格可见但真正要撤销的 A1 不在画面里。
        table.setFocus()
        space.pan(QPoint(8 - cell(1).right(), 0))
        assert space.rect().intersects(cell(1)) and not space.rect().contains(cell(1).center())
        blocked(Qt.Key_Return, Qt.Key_Z)
        space.pan(QPoint(20 - cell(1).left(), 0))
        assert space.rect().contains(cell(1)) and not space.rect().contains(cell(0).center())
        blocked(Qt.Key_Z)
        space.pan(QPoint(20 - cell(0).left(), 0))
        assert space.rect().contains(cell(0))
        key(Qt.Key_Z)
        assert state()[0] == "Page1" and review.can_redo
        space.pan(QPoint(20 - cell(1).left(), 0))
        blocked(Qt.Key_Y)
        space.pan(QPoint(20 - cell(0).left(), 0))
        key(Qt.Key_Y)
        assert state()[0] == "Correct 8675" and not review.can_redo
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
        button = space.toggles["result"]
        check_hit(space, button)
        QTest.mouseClick(button, Qt.LeftButton)

    def settled():
        wait(app, lambda: not space.fold_motion.state().value, "结果卡未完成收展")

    def blocked():
        before = state()
        for code in (Qt.Key_Return, Qt.Key_Z, Qt.Key_Y, Qt.Key_F8):
            key(code, Qt.NoModifier if code == Qt.Key_F8 else Qt.ControlModifier)
            assert state() == before, (code, state(), before)
        key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        assert state() == before and not table.hasFocus()

    try:
        table.setCurrentCell(0, 1)
        table.setFocus()
        assert state() == ("Page1", "Page1", 1, 0, 0)
        toggle()
        blocked()
        settled()
        blocked()
        toggle()
        if space.fold_motion.state().value:
            blocked()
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
            check_hit(space, button)
            QTest.mouseClick(button, Qt.LeftButton)
            assert state()[:2] == (value, value)
        toggle()
        settled()
        table.setFocus()
        key(Qt.Key_Z)
        assert state() == ("Page1", "Page1", 1, 0, 1)
        key(Qt.Key_Y)
        assert state() == ("Correct 8675", "Correct 8675", 1, 1, 0)
    finally:
        close(app, dialog)


def check_folding(app):
    dialog = ready_dialog(app)
    space = dialog.space
    with patch("translation.is_installed", return_value=True), patch(
            "translation.TranslationClient.translate", return_value="译文"):
        dialog._translate.click()
        panel = space.panel
        wait(app, lambda: panel.task is None, "译表未完成")
        flush(app)
        original = {key: QRect(rect) for key, rect in space.cards.items()}

        def positions():
            return [widget.mapTo(space, QPoint()) - space.offset.toPoint()
                    for widget in (dialog._canvas, dialog._table, panel)]

        before = positions()
        check_hit(space, space.jump)
        QTest.mouseClick(space.jump, Qt.LeftButton)
        flush(app)
        check_hit(space, panel.copy)
        for key in ("reference", "result", "source"):
            space.show_card(key)
            button = space.toggles[key]
            check_hit(space, button)
            QTest.mouseClick(button, Qt.LeftButton)
            assert key not in space.cards
        QTest.qWait(200)
        assert not space.cards
        assert dialog.grab().save(str(OUTPUT / "folded.png"))
        QTest.keyClicks(app.focusWidget(), "123")
        assert dialog._table.state() != dialog._table.State.EditingState
        for button in space.toggles.values():
            check_hit(space, button)
            assert button.height() == 32 and button.isChecked()
        for key in ("source", "reference", "result"):
            button = space.toggles[key]
            check_hit(space, button)
            QTest.mouseClick(button, Qt.LeftButton)
            assert key in space.cards
        wait(app, lambda: not space.fold_motion.state().value, "全部展开未结束")
        assert positions() == before and space.panel is panel and panel.copy.isEnabled()
        space.reset()
        flush(app)
        assert original == space.cards and space.panel is panel and panel.copy.isEnabled()
        space.show_card("reference")
        before = QRect(space.cards["reference"])
        start = before.bottomRight() - QPoint(2, 2)
        target = space.childAt(start)
        local = target.mapFrom(space, start)
        QTest.mousePress(target, Qt.LeftButton, pos=local)
        QTest.mouseMove(target, local + QPoint(60, 80))
        QTest.mouseRelease(target, Qt.LeftButton, pos=target.mapFrom(space, start + QPoint(60, 80)))
        assert space.cards["reference"] == before.adjusted(0, 0, 60, 80)
        button = space.toggles["reference"]
        check_hit(space, button)
        QTest.mouseClick(button, Qt.LeftButton)
        finished = QSignalSpy(space.fold_motion.finished)
        QTest.keyClick(app.focusWidget(), Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
        # 关闭会移除译文，不能再以旧布局完成一次收起。
        assert space.panel is None and not space.fold_motion.state().value
        assert finished.count() == 0
        flush(app)
        assert set(space.cards) == {"source", "result"}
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
                space.pan(QPoint(-77, -31) - space.offset.toPoint())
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


def check_extension(app):
    dialog = ready_dialog(app, 2)
    space = dialog.space
    baseline = {key: QRect(rect) for key, rect in space.cards.items()}
    for mode in ("text", "table"):
        dialog.set_mode(mode)
        flush(app)
        assert space.cards == baseline, (mode, baseline, space.cards)
        assert space.cards["result"].height() >= 360
        space.pan(QPoint(-25, -6))
        original = {key: QRect(rect) for key, rect in space.cards.items()}
        with patch("translation.is_installed", return_value=True), patch(
                "translation.TranslationClient.translate", return_value="译文"):
            (dialog._translate if mode == "table" else dialog.text_pane._translate).click()
            wait(app, lambda: space.panel.task is None, "译文未完成")
            QTest.qWait(160)
            for key, rect in original.items():
                assert space.cards[key] == rect, (key, rect, space.cards[key])
            assert space.cards["reference"].left() > original["result"].right()
            assert space.cards["reference"].height() >= original["result"].height()
            if mode == "table":
                output = space.panel.output
                row, column = output.rowHeight(0), output.columnWidth(0)
                space.set_scale(.45)
                flush(app)
                assert abs(output.rowHeight(0) - .45 * row) <= 1
                assert abs(output.columnWidth(0) - .45 * column) <= 1
                assert space.panel.direction.height() == dialog._translate.height()
                space.set_scale(1.)
                space.pan(original["result"].topLeft() - space.cards["result"].topLeft())
            space.panel.close()
            flush(app)
            assert original == space.cards
        space.reset()
    close(app, dialog)


def check_newer_pair(app, settings, mode):
    def shortcut():
        QTest.keyClick(app.focusWidget(), Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)

    def positions():
        widgets = (dialog._canvas, dialog._table) if mode == "table" else (
            dialog.text_pane.preview, dialog.text_pane._text)
        return [QRect(widget.mapTo(space, QPoint()), widget.size()) for widget in widgets]

    def drag(key, dest):
        start = space.heads[key].topLeft() + QPoint(40, 11)
        window = dialog.windowHandle()
        QTest.mousePress(window, Qt.LeftButton, pos=space.mapTo(dialog, start))
        QTest.mouseMove(window, space.mapTo(dialog, dest))
        assert space.overlay.slot
        QTest.mouseRelease(window, Qt.LeftButton, pos=space.mapTo(dialog, dest))
        flush(app)

    for side in ("below", "left", "middle"):
        settings.clear()
        for reopened in (False, True):
            dialog = ready_dialog(app, 2)
            dialog.resize(1250, 720)
            dialog.set_mode(mode)
            flush(app)
            space = dialog.space
            space.set_scale(.45, QPoint())
            flush(app)
            try:
                if not reopened:
                    shortcut()
                    flush(app)
                    dest = (space.cards["result"].bottomLeft() + QPoint(20, -12) if side == "below"
                            else space.cards["source" if side == "left" else "result"].topLeft() + QPoint(10, 15))
                    drag("reference", dest)
                    check_hit(space, space.panel.collapse)
                    QTest.mouseClick(space.panel.collapse, Qt.LeftButton)
                    flush(app)
                    drag("source", space.heads["result"].topRight() + QPoint(-6, 10))
                    settings.sync()
                assert space.order == ["result", "source"]
                assert settings.value("workbench/order_source_result") == "result,source,row"
                before = positions()
                assert before[1].right() < before[0].left()
                for n in (1, 7):
                    for _ in range(n):
                        shortcut()
                    flush(app)
                    assert space.panel.isVisible() and space.order.count("reference") == 1
                    assert positions() == before, (mode, side, before, positions())
                    rect = QRect(space.panel.mapTo(space, QPoint()), space.panel.size())
                    assert not any(rect.intersects(space.cards[k]) for k in ("source", "result"))
                    if side == "below":
                        assert rect.left() == space.cards["result"].left() and rect.top() > space.cards["result"].bottom()
                        space.reference_width = 940
                        space.arrange()
                        assert positions() == before and not space.cards["reference"].intersects(space.cards["source"])
                    elif side == "middle":
                        assert rect.left() > space.cards["source"].right()
                        assert settings.value("workbench/order_source_result_reference") == "source,reference,result,row"
                    else:
                        assert rect.right() < space.cards["result"].left()
                    shortcut()
                    flush(app)
                    assert space.panel is None and positions() == before
                if side == "middle":
                    space.pan(QPoint(650, 0))
                    before = positions()
                    shortcut()
                    flush(app)
                    assert positions() == before and space.cards["reference"].right() < space.cards["result"].left()
                    space.pan(QPoint(-650, 0))
                    space.arrange()
                    assert space.cards["reference"].right() < space.cards["result"].left()
                if reopened and side == "below":
                    drag("source", space.cards["result"].bottomLeft() + QPoint(20, -12))
                    stacked = positions()
                    assert stacked[0].top() > stacked[1].bottom()
                    shortcut()
                    flush(app)
                    assert positions() == stacked, (stacked, positions())
                    assert space.panel.mapTo(space, QPoint()).y() > space.cards["source"].bottom()
            finally:
                close(app, dialog)
    settings.clear()


def check_reference_order(app, settings, mode):
    settings.clear()
    dialog = ready_dialog(app, 2)
    dialog.set_mode(mode)
    flush(app)
    space = dialog.space

    def shortcut():
        QTest.keyClick(app.focusWidget(), Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)

    def panel_rect():
        panel = space.panel
        rect = QRect(panel.mapTo(space, QPoint()), panel.size())
        assert rect == space.cards["reference"] and panel.isVisible()
        assert all(not rect.intersects(space.cards[key]) for key in ("source", "result"))
        return rect

    try:
        with patch("table.reference.WorkbenchReference._start"):
            pair = {k: QRect(r) for k, r in space.cards.items()}
            for n in range(7):
                shortcut()
                assert bool(space.panel) == (n % 2 == 0)
                assert space.order.count("reference") == int(bool(space.panel)), (mode, n, space.order)
            flush(app)
            assert panel_rect().left() == pair["result"].right() + 1 + space.gap
            assert all(space.cards[k] == r for k, r in pair.items())
            check_hit(space, space.jump)
            QTest.mouseClick(space.jump, Qt.LeftButton)
            check_hit(space, space.panel.collapse)
            for side in ("left", "below"):
                target = (space.cards["source"].topLeft() + QPoint(30, 20) if side == "left"
                          else space.cards["result"].bottomLeft() + QPoint(100, -18))
                drag_reference(app, space, target)
                order, bottom = list(space.order), space.bottom
                saved = settings.value("workbench/order_source_result_reference")
                assert saved == ",".join([*order, bottom or "row"])
                check_hit(space, space.panel.collapse)
                QTest.mouseClick(space.panel.collapse, Qt.LeftButton)
                flush(app)
                assert space.panel is None
                pair = {k: QRect(r) for k, r in space.cards.items()}
                shortcut()
                flush(app)
                assert space.order == order and space.bottom == bottom, (mode, side, space.order, space.bottom)
                assert all(space.cards[k] == r for k, r in pair.items()), (mode, side, pair, space.cards)
                rect = panel_rect()
                if side == "left":
                    assert rect.right() < pair["source"].left()
                else:
                    assert rect.top() > pair["result"].bottom() and rect.left() == pair["result"].left()
                assert settings.value("workbench/order_source_result_reference") == saved
                space.show_card("reference")
                check_hit(space, space.panel.collapse)
            shortcut()
            dialog.resize(640, 520)
            flush(app)
            pair = {k: QRect(r) for k, r in space.cards.items()}
            shortcut()
            flush(app)
            assert panel_rect().top() > pair["result"].bottom()
            assert all(space.cards[k] == r for k, r in pair.items())
    finally:
        close(app, dialog)
        settings.clear()


def check_copy_mark(app, mode):
    dialog = ready_dialog(app, 2)
    dialog.set_mode("text")
    flush(app)
    pane = dialog.text_pane
    pane._text.setPlainText("A B 12 34")
    button = pane._no_spaces
    try:
        for scale in (1., .45, .68, 1.5, 2.):
            dialog.space.set_scale(scale, QPoint())
            dialog.space.show_card("result")
            flush(app)
            for checked, expected in ((True, "AB1234"), (False, "A B 12 34")):
                check_hit(dialog.space, button)
                QTest.mouseClick(button, Qt.LeftButton)
                assert button.isChecked() == checked
                with patch("ocr.dialog.show_toast"):
                    QTest.keyClick(pane._text, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
                assert app.clipboard().text() == expected
                image = button.grab().toImage()
                assert image.save(str(OUTPUT / f"{mode}-spaces-{scale}-{checked}.png"))
                # 只看右侧勾选区内的笔画，不能让整块选中底色蒙混过关。
                unit = image.height() / 32
                values = [image.pixelColor(image.width() - x, y).lightness()
                          for x in range(round(4 * unit), round(16 * unit))
                          for y in range(round(10 * unit), round(22 * unit))]
                assert (max(values) - min(values) > 40) == checked, (mode, scale, checked, min(values), max(values))

        dialog.resize(920, 720)
        for scale in (.45, 1.5):
            dialog.set_mode("table")
            dialog.space.set_scale(scale, QPoint())
            dialog.set_mode("text")
            flush(app)
            assert button.toolButtonStyle() == Qt.ToolButtonIconOnly
            image = button.grab().toImage()
            assert image.save(str(OUTPUT / f"{mode}-spaces-icon-{scale}.png"))
            # 窄窗沿用原生图标居中，勾选区不能让橡皮图标偏到左边。
            ink = [x for x in range(image.width()) for y in range(image.height())
                   if image.pixelColor(x, y).alpha() > 60]
            assert abs(min(ink) + max(ink) + 1 - image.width()) <= 3, (scale, min(ink), max(ink), image.width())
    finally:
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
            pane._translate.click()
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
                pane._translate.click()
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
                dialog.text_pane._translate.click()
            panel = space.panel
            output = panel.output
            output.setPlainText(text * 100)
            undo = source.document().availableUndoSteps()
            for width in widths:
                dialog.resize(width, 720)
                flush(app)
                for key, view in (("result", source), ("reference", output)):
                    space.show_card(key)
                    expected = lines(view)
                    cursor = view.textCursor()
                    cursor.setPosition(expected[3][0] + 4)
                    point = view.viewport().mapTo(space, view.cursorRect(cursor).center())
                    for scale in (.45, .51, .68, 1.08, 1.5, 2., 1.):
                        space.set_scale(scale, point)
                        flush(app)
                        # 同尺寸再次排版不能让 Qt 行缓存变空，先看行数再访问光标矩形。
                        space.arrange()
                        actual = lines(view)
                        assert actual == expected, (key, width, scale, actual[:5], expected[:5])
                        local = view.viewport().mapFrom(space, point)
                        assert view.cursorForPosition(local).position() == cursor.position()
                        assert (view.cursorRect(cursor).center() - local).manhattanLength() <= 1
                        assert view.verticalScrollBar().maximum() == 0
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


def check_camera(app):
    dialog = ready_dialog(app)
    dialog.resize(920, 720)
    flush(app)
    space, grid = dialog.space, dialog._table
    base = {key: rect.size() for key, rect in space.cards.items()}
    columns = [grid.columnWidth(i) for i in range(grid.columnCount())]
    for scale in (.45, .68, 1.35, 2, 1):
        space.set_scale(scale)
        flush(app)
        for key, size in base.items():
            actual = space.cards[key].size()
            assert abs(actual.width() - size.width() * scale) <= 2, (scale, key, actual, size)
            assert abs(actual.height() - size.height() * scale) <= 3, (scale, key, actual, size)
        for i, width in enumerate(columns):
            assert abs(grid.columnWidth(i) - width * scale) <= 1
        assert dialog._translate.height() == round(32 * scale)
        for button in (dialog._translate, dialog._copy_button, dialog._export):
            assert space.cards["result"].contains(QRect(button.mapTo(space, QPoint()), button.size()))

    # 实际渲染窄格：同一段文字在缩放前后应占用相同的行数。
    grid.item(0, 0).setText("WWWW " * 12)
    grid.setCurrentCell(1, 1)
    flush(app)
    lines = []
    for scale in (1, .45, .68, 1.5, 2, 1):
        space.set_scale(scale)
        flush(app)
        image = grid.viewport().grab(grid.visualItemRect(grid.item(0, 0))).toImage()
        ink = [any(image.pixelColor(x, y).lightness() < 180 for x in range(image.width()))
               for y in range(image.height())]
        lines.append(sum(on and not prev for prev, on in zip([False] + ink, ink)))
    assert lines[0] > 1 and len(set(lines)) == 1, lines
    close(app, dialog)


def check_zoom(app):
    d = ready_dialog(app)
    space = d.space
    table = d._table
    cell = table.item(1, 0)
    point = table.visualItemRect(cell).center()
    screen = table.viewport().mapToGlobal(point)
    wheel = QWheelEvent(point, screen, QPoint(), QPoint(0, 120), Qt.NoButton,
                        Qt.NoModifier, Qt.NoScrollPhase, False)
    app.sendEvent(table.viewport(), wheel)
    wait(app, lambda: space.scale == 1.08, "滚轮未生效")
    assert (table.viewport().mapToGlobal(table.visualItemRect(cell).center()) - screen).manhattanLength() <= 3
    for scale, expected in ((3, 2), (.1, .45)):
        space.set_scale(scale)
        assert space.scale == expected
        space.grab()
        assert space._dots.texture().width() == round(20 * expected * space.devicePixelRatioF())
    QTest.mouseDClick(space, Qt.LeftButton, pos=QPoint(10, space.height() - 10))
    assert space.scale == 1.
    table.setColumnWidth(0, 178)
    space.set_scale(1.5)
    assert table.columnWidth(0) == 267
    space.reset()
    assert table.columnWidth(0) == 178
    space.zoom.setDuration(0)
    wheel_at(app, space, table.viewport().mapTo(space, point), 120)
    assert space.scale == 1.08
    close(app, d)


def wheel_at(app, space, point, delta):
    expected = space.scale * 1.08 ** (delta / 120)
    widget = space.childAt(point)
    event = QWheelEvent(widget.mapFrom(space, point), space.mapToGlobal(point), QPoint(), QPoint(0, delta),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    app.sendEvent(widget, event)
    wait(app, lambda: not space.zoom.state().value, "缩放未完成")
    flush(app)
    assert abs(space.scale - expected) < .001


def check_reference_grid(app, space):
    view = space.panel.output
    space.show_card("reference")
    space.pan(QPoint(-57, -48))
    item = view.item(7, 2)

    def center():
        return view.viewport().mapTo(space, view.visualItemRect(item).center())

    point = center()
    for delta in (120, 120, 120, -120, -120, -120) * 3:
        wheel_at(app, space, point, delta)
        assert view.itemAt(view.viewport().mapFrom(space, point)) is item
        assert (center() - point).manhattanLength() <= 3, center() - point
    assert abs(space.scale - 1) < .001
    space.reset()


def check_reference_text(app):
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    space = dialog.space
    text = "工作台中的参考译文随画布缩放，核对光标所在位置。" * 18
    with patch("translation.is_installed", return_value=True), patch(
            "translation.TranslationClient.translate", return_value=text):
        dialog.text_pane._text.selectAll()
        dialog.text_pane._text.insertPlainText("Work with the reference.")
        dialog.text_pane._translate.click()
        panel = space.panel
        wait(app, lambda: panel.task is None, "译文尚未生成")
        flush(app)
        view = panel.output
        space.show_card("reference")
        space.pan(QPoint(-32, -90))
        cursor = view.textCursor()
        cursor.setPosition(251)
        point = view.viewport().mapTo(space, view.cursorRect(cursor).center())
        for delta in (120, 120, 120, -120, -120, -120):
            wheel_at(app, space, point, delta)
            local = view.viewport().mapFrom(space, point)
            assert view.cursorForPosition(local).position() == cursor.position()
            assert (view.cursorRect(cursor).center() - local).manhattanLength() <= 2
        space.reset()
        drag_reference(app, space, space.cards["result"].bottomLeft() + QPoint(100, -18))
        assert space.bottom == "reference"
        drag_reference(app, space, space.cards["result"].topRight() + QPoint(-30, 20))
        assert space.bottom is None and space.order[-1] == "reference"
    close(app, dialog)


def check_long_reference(app, animated, position, dy):
    with patch("ui.motion.motion_enabled", return_value=animated):
        dialog = ready_dialog(app)
    dialog.set_mode("text")
    space = dialog.space
    assert bool(space.zoom.duration()) == animated
    text = "工作台中的参考译文随画布缩放，核对光标所在位置。" * 50
    with patch("translation.is_installed", return_value=True), patch(
            "translation.TranslationClient.translate", return_value=text):
        dialog.text_pane._text.selectAll()
        dialog.text_pane._text.insertPlainText("Work with the reference.")
        dialog.text_pane._translate.click()
        panel = space.panel
        wait(app, lambda: panel.task is None, "长译文尚未生成")
        flush(app)
        view = panel.output
        viewport = view.viewport()
        assert view.toPlainText() == text and len(text) == 1200
        space.show_card("reference")
        space.pan(QPoint(-32, dy))
        cursor = view.textCursor()
        cursor.setPosition(position)
        point = viewport.mapTo(space, view.cursorRect(cursor).center())
        frames = []

        def line(c):
            block = c.block()
            return block.blockNumber(), block.layout().lineForTextPosition(c.positionInBlock()).lineNumber()

        def record():
            local = viewport.mapFrom(space, point)
            hit = view.cursorForPosition(local)
            frames.append((space.scale, hit.position(), line(hit), line(cursor), viewport.rect().contains(local),
                           view.cursorRect(cursor).center() - local))

        # 槽内只采样。断言留在 Python 主流程，避免 Qt 回调异常只进 excepthook。
        space.zoom.valueChanged.connect(record)
        record()
        for delta in (120, 120, 120, -120, -120, -120) * 2:
            wheel_at(app, space, point, delta)
            record()
            QTest.qWait(120)
            record()
        space.zoom.valueChanged.disconnect(record)
        if animated:
            assert len(frames) > 25
        for frame in frames:
            _, hit, actual, expected, inside, offset = frame
            assert hit == position and actual == expected and inside and offset.manhattanLength() <= 1, frame
    close(app, dialog)


def drag_reference(app, space, target):
    start = space.heads["reference"].topLeft() + QPoint(60, 24)
    # 第三张卡延展到视口外时，先平移到能同时点中拖柄和目标的位置。
    dx = min(0, space.width() - 16 - start.x())
    dy = min(0, space.height() - 16 - start.y())
    space.pan(QPoint(dx, dy))
    start += QPoint(dx, dy)
    target += QPoint(dx, dy)
    receiver = space.childAt(start)
    before = dict(space.cards)
    QTest.mousePress(receiver, Qt.LeftButton, pos=receiver.mapFrom(space, start))
    QTest.mouseMove(receiver, receiver.mapFrom(space, target))
    preview = space.overlay.slot
    assert preview and before == space.cards
    QTest.mouseRelease(receiver, Qt.LeftButton, pos=receiver.mapFrom(space, target))
    flush(app)
    assert space.cards["reference"] == preview, (preview, space.cards["reference"])
    for key in ("source", "result"):
        assert not preview.intersects(space.cards[key])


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


def render(app, mode, settings):
    settings.clear()
    apply_theme(app, mode)
    image, result = sample_invoice()
    dialog = TableDialog([ImagePage(image, label="办公用品采购明细.pdf") for _ in range(5)])
    for page in range(5):
        dialog.apply_analysis(result.tokens, (result,), page=page)
    dialog.resize(1520, 800)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    space = dialog.space
    output = OUTPUT
    output.mkdir(parents=True, exist_ok=True)

    def capture(name):
        QTest.qWait(180)
        flush(app)
        for key, rect in space.cards.items():
            assert all(not rect.intersects(r) for k, r in space.cards.items() if key != k)
        assert dialog.grab().save(str(output / f"{mode}-{name}.png"))

    check_pills(dialog)
    check_focus(app, mode, dialog)
    dialog._table.clearSelection()
    capture("dual")
    words = {"Mail bags": "邮袋", "Item name": "品名", "Unit price": "单价", "Line total": "金额", "Hardcover book": "笔记本",
             "Copy paper": "打印纸", "File folders": "文件夹", "Gel pens": "签字笔",
             "Ink markers": "记号笔", "Label rolls": "标签", "Grand total": "合计"}
    with patch("translation.is_installed", return_value=True), patch(
            "translation.TranslationClient.translate", side_effect=lambda text, *a, **kw: words.get(text, text)):
        dialog._translate.click()
        panel = space.panel
        wait(app, lambda: panel.task is None, "译文尚未生成")
        assert panel.copy.isEnabled() and panel.output.item(1, 0).text() == "笔记本"
        assert panel.copy.y() < 52
        capture("opened")
        space.set_scale(.62, QPoint())
        space.pan(-space.offset.toPoint())
        capture("triple")
        space.reset()
        if mode == "light":
            check_reference_grid(app, space)
        drag_reference(app, space, space.cards["result"].bottomLeft() + QPoint(100, -18))
        assert space.bottom == "reference"
        drag_reference(app, space, space.cards["source"].topLeft() + QPoint(30, 20))
        assert space.bottom is None and space.order[0] == "reference"
        drag_reference(app, space, space.cards["result"].bottomLeft() + QPoint(100, -18))
        assert space.bottom == "reference"
        dialog.resize(1220, 1080)
        flush(app)
        space.reset()
        capture("below")
        panel.close()
        flush(app)
    dialog.resize(1520, 800)
    dialog._sidebar.click()
    capture("collapsed")
    dialog._sidebar.click()
    space.set_scale(1.5, space.cards["result"].topLeft())
    space.show_card("result")
    assert space.overlay.hud == "画布 150%"
    capture("zoom")
    close(app, dialog)


def run_checks():
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings):
            apply_theme(app, "light")
            check_release(app)
            check_initial_analysis(app, settings)
            check_input(app)
            check_slots(app, settings)
            check_drag(app)
            settings.clear()
            check_long(app)
            for mode in ("table", "text"):
                check_reference_order(app, settings, mode)
                with patch("translation.is_installed", return_value=False):
                    check_newer_pair(app, settings, mode)
                check_short_window(app, mode)
            check_text_tabs(app)
            check_wrap(app)
            check_camera(app)
            check_source_alignment(app)
            check_extension(app)
            check_folded_edits(app)
            check_offscreen_edits(app)
            check_jump_input(app)
            check_native_writes(app)
            check_edge_deletion(app)
            check_text_writes(app)
            check_text_menu(app)
            check_folding(app)
            check_zoom(app)
            check_reference_text(app)
            check_long_reference(app, False, 665, -90)
            check_long_reference(app, True, 808, -130)
            for mode in ("light", "dark"):
                render(app, mode, settings)
                settings.clear()
                check_dropdowns(app, mode)
                check_copy_mark(app, mode)
                check_amount_pixels(app, mode)
                check_amount_pan(app, mode)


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
