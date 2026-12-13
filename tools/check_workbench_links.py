"""工作台双向对照。只替换本地模型响应，真实点击、复制、编辑和像素取样。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, QSettings, Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableWidgetSelectionRange

from styles import apply_theme, tokens as T
from table import TableDialog
from tools.check_recognition_workbench import close, flush, ready_dialog, sample, wait
from tools.check_spatial_cards import sample_invoice

OUTPUT = Path(__file__).resolve().parents[1] / ".scratch" / "workbench21"


def screenshot(dialog, name):
    QTest.qWait(80)
    flush(app)
    assert dialog.grab().save(str(OUTPUT / f"{dialog._mode}-{name}.png"))


def check_size():
    for bounds in (QRect(2560, 0, 2560, 1400), QRect(0, 0, 800, 600)):
        dialog = TableDialog(sample()[0])
        with patch.object(dialog.screen(), "availableGeometry", return_value=bounds):
            dialog.show()
            flush(app)
        assert dialog.size() == bounds.size() * .8, dialog.size()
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
    for key in ("table_selection", "workbench_selection_text"):
        assert QColor(T.DARK[key]).rgb() in pixels, (view.objectName(), key)


def check_table():
    image, result = sample_invoice()
    dialog = TableDialog(image)
    dialog.apply_analysis(result.tokens, (result,))
    dialog.resize(1520, 800)
    dialog.show()
    dialog.activateWindow()
    flush(app)
    table, space = dialog._table, dialog.space
    table.setCurrentCell(1, 0)
    table.setRangeSelected(QTableWidgetSelectionRange(1, 0, 2, 1), True)
    original = table.selectedIndexes()
    dialog._translate.click()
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
    for view, peer, key in ((output, table, "reference"), (table, output, "result")):
        space.show_card(key)
        rect = peer.visualRect(peer.model().index(1, 0))
        assert not space.rect().contains(peer.viewport().mapTo(space, rect.center()))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(view.model().index(1, 0)).center())
        flush(app)
        QTest.qWait(180)
        assert space.rect().contains(peer.viewport().mapTo(space, rect.center()))
    table.editItem(table.currentItem())
    flush(app)
    assert not space.panel and not table.itemDelegate().linked
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    close(app, dialog)


def marked_text(view):
    selections = view.extraSelections()
    return selections[-1].cursor.selectedText()


def check_text(mode):
    dialog = ready_dialog(app)
    dialog.set_mode("text")
    pane = dialog.text_pane
    editor = pane._text
    text = "Purchase summary\nOffice supplies\n\nPlease review the total."
    editor.selectAll()
    editor.insertPlainText(text)
    editor.moveCursor(QTextCursor.Start)
    editor.moveCursor(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
    undo = editor.document().availableUndoSteps()
    pane._translate.click()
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
    pane._translate.click()
    panel = dialog.space.panel
    wait(app, lambda: panel.task is None, "长文分段未完成")
    assert panel.output.toPlainText() == "超长段落。" * 1000 + "\n办公用品"
    close(app, dialog)


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with (patch("settings.get_settings", return_value=settings),
              patch("translation.is_installed", return_value=True),
              patch("translation.TranslationClient.translate", side_effect=translate)):
            apply_theme(app, "light")
            check_size()
            for mode in ("light", "dark"):
                apply_theme(app, mode)
                check_table()
                check_text(mode)
    app.clipboard().clear()
    app.aboutToQuit.emit()
    print("PASS: 工作区尺寸、全文/全表、双向跨段/多格、复制、撤销与暗色选区实绘")
