"""工作台空间手势、编辑中断和长表贴边回归。"""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QImage, QInputMethodEvent, QPainter, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from styles import apply_theme, tokens as T
from table import TableDialog
from table.analysis import TableResult
from table.grid import Candidate, Suggestion
from table.model import GridSpec, Rect, Token
from table.pages import ImagePage
from tools.check_recognition_workbench import ready_dialog, close, flush, wait
from tools.check_table_clipboard import merged_dialog


def check_drag(app):
    dialog = ready_dialog(app)
    space = dialog.space
    table = dialog._table
    table.editItem(table.currentItem())
    editor = app.focusWidget()
    assert isinstance(editor, QPlainTextEdit)
    editor.setPlainText("尚未提交")
    original = dict(space.cards)
    start = space.heads["source"].topLeft() + QPoint(24, 20)
    end = space.heads["result"].topRight() + QPoint(-10, 20)
    for cancel in (True, False):
        QTest.mousePress(space, Qt.LeftButton, pos=start)
        QTest.mouseMove(space, end)
        assert space.overlay.slot
        if cancel:
            QTest.keyClick(editor, Qt.Key_Escape)
        QTest.mouseRelease(space, Qt.LeftButton, pos=end)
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
    close(app, dialog)
    reopened = ready_dialog(app)
    assert reopened.space.cards["result"].right() < reopened.space.cards["source"].left()
    close(app, reopened)


def check_long(app):
    dialog = merged_dialog(app, [(str(i), "单元格") for i in range(40)], ())
    dialog.resize(1300, 660)
    flush(app)
    table, space = dialog._table, dialog.space
    space.pan(QPoint(0, -520))
    assert space.heads["result"].top() == 0
    assert space.rect().contains(dialog._copy_button.mapTo(space, QPoint(5, 5)))
    assert table.rowAt(1) > 10 and not table.verticalScrollBar().isVisible()
    space.set_scale(.45)
    table.setCurrentCell(20, 1)
    space.reveal_cursor()
    point = table.visualItemRect(table.currentItem()).center()
    QTest.mouseDClick(table.viewport(), Qt.LeftButton, pos=point)
    wait(app, lambda: space.scale >= .85, "双击未完成回放大")
    assert space.scale >= .85 and isinstance(app.focusWidget(), QPlainTextEdit)
    assert table.currentRow() == 20 and table.graphicsProxyWidget() is None
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    QTest.keyClick(table, Qt.Key_0, Qt.ControlModifier)
    assert space.scale == 1 and space.overlay.hud
    QTest.qWait(900)
    assert not space.overlay.hud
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
        assert space.background.rootObject().property("pitch") == 20 * expected
    QTest.mouseDClick(space, Qt.LeftButton, pos=QPoint(10, space.height() - 10))
    assert space.scale == 1.
    table.setColumnWidth(0, 178)
    space.set_scale(1.5)
    assert table.columnWidth(0) == 267
    space.reset()
    assert table.columnWidth(0) == 178
    close(app, d)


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
    output = Path(__file__).resolve().parents[1] / ".scratch" / "workbench2"
    output.mkdir(parents=True, exist_ok=True)

    def capture(name):
        QTest.qWait(180)
        flush(app)
        for key, rect in space.cards.items():
            assert all(not rect.intersects(r) for k, r in space.cards.items() if key != k)
        assert dialog.grab().save(str(output / f"{mode}-{name}.png"))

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
        capture("triple")
        head = space.heads["reference"]
        start = head.topLeft() + QPoint(28, 24)
        target = space.cards["result"].bottomLeft() + QPoint(100, -18)
        receiver = space.childAt(start)
        QTest.mousePress(receiver, Qt.LeftButton, pos=receiver.mapFrom(space, start))
        QTest.mouseMove(receiver, receiver.mapFrom(space, target))
        assert space.overlay.slot
        QTest.mouseRelease(receiver, Qt.LeftButton, pos=receiver.mapFrom(space, target))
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


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
        with patch("settings.get_settings", return_value=settings):
            apply_theme(app, "light")
            check_drag(app)
            settings.clear()
            check_long(app)
            check_zoom(app)
            for mode in ("light", "dark"):
                render(app, mode, settings)
    app.aboutToQuit.emit()
    print("PASS: spatial cards")
